"""
Google Gemini LLM Provider — LangChain-based implementation.

Replaces the direct google-genai SDK with langchain-google-genai so that:
  - with_structured_output() drives schema enforcement via Function Calling
    for analyze and match, eliminating all manual JSON parsing.
  - with_retry() replaces the hand-written retry loop with exponential backoff;
    only transient errors (rate limit, 5xx, timeout) are retried.
  - Messages assembled by PromptBuilder (List[BaseMessage]) are passed
    directly to ainvoke(), keeping the provider interface clean.

optimize uses plain ainvoke() because its result is free-text Markdown
fed into the PDF renderer — no structured output is needed.
"""

import asyncio
import logging
from typing import List, Optional, Tuple, Type

from google.api_core import exceptions as google_exceptions
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import BaseMessage
from langchain_core.exceptions import OutputParserException

from app.core.config import settings

from .base import BaseLLMProvider, LLMResponse
from .schemas import AnalyzeResult, MatchResult
from .exceptions import (
    LLMException,
    LLMAuthenticationError,
    LLMRateLimitError,
    LLMResponseError,
    LLMServiceUnavailableError,
    LLMTimeoutError,
)

logger = logging.getLogger(__name__)


# Errors worth retrying: rate limits, server-side failures and timeouts.
# Anything else (bad API key, invalid request, ...) fails on the first attempt.
_TRANSIENT_ERRORS: Tuple[Type[BaseException], ...] = (
    google_exceptions.TooManyRequests,
    google_exceptions.ResourceExhausted,
    google_exceptions.InternalServerError,
    google_exceptions.ServiceUnavailable,
    google_exceptions.DeadlineExceeded,
    asyncio.TimeoutError,
    TimeoutError,
)


def _build_chat_model(api_key: str, temperature: float) -> ChatGoogleGenerativeAI:
    """Create a Gemini chat model with a per-request timeout.

    The client's built-in retry (default 6 attempts on any Google API error,
    including auth errors) is disabled with max_retries=1; retries are handled
    once, by the with_retry() policy in GeminiProvider.
    """
    return ChatGoogleGenerativeAI(
        model=settings.GEMINI_MODEL,
        google_api_key=api_key,
        temperature=temperature,
        max_output_tokens=settings.GEMINI_MAX_TOKENS,
        timeout=settings.GEMINI_TIMEOUT,
        max_retries=1,
    )


def _map_exception(exc: Exception) -> LLMException:
    """Map a generic / LangChain exception to the appropriate LLMException."""
    if isinstance(
        exc, (google_exceptions.DeadlineExceeded, asyncio.TimeoutError, TimeoutError)
    ):
        return LLMTimeoutError()
    msg = str(exc).lower()
    if "api key" in msg or "unauthenticated" in msg or "permission" in msg:
        return LLMAuthenticationError()
    if "quota" in msg or "rate" in msg or "resource exhausted" in msg:
        return LLMRateLimitError()
    if "unavailable" in msg or "service" in msg or "timeout" in msg or "deadline" in msg:
        return LLMServiceUnavailableError()
    return LLMException(str(exc))


class GeminiProvider(BaseLLMProvider):
    """
    LangChain-backed Gemini provider.

    Chain construction (in __init__):
      _analyze_chain  = ChatGoogleGenerativeAI.with_structured_output(AnalyzeResult)
                          .with_retry(...)
      _match_chain    = ChatGoogleGenerativeAI(temp=0.2)
                          .with_structured_output(MatchResult)
                          .with_retry(...)
      _text_llm       = ChatGoogleGenerativeAI.with_retry(...)

    All provider operations accept List[BaseMessage] via .ainvoke(messages).
    """

    def __init__(self, api_key: Optional[str] = None):
        resolved_key = api_key or settings.GEMINI_API_KEY

        if not resolved_key:
            logger.warning("GEMINI_API_KEY is not set. LLM features will not work.")
            self._analyze_chain = None
            self._match_chain = None
            self._text_llm = None
            return

        base_llm = _build_chat_model(resolved_key, settings.GEMINI_TEMPERATURE)

        # match scoring uses low temperature for consistent, reproducible scores
        match_llm = _build_chat_model(resolved_key, 0.2)

        # with_structured_output must be called on the bare LLM before with_retry
        # because RunnableRetry does not expose with_structured_output.
        # Structured chains also retry parse failures: a malformed tool call is
        # usually fixed by asking again.
        structured_retry = {
            "retry_if_exception_type": _TRANSIENT_ERRORS + (OutputParserException,),
            "wait_exponential_jitter": True,
            "stop_after_attempt": settings.GEMINI_MAX_RETRIES,
        }
        self._analyze_chain = base_llm.with_structured_output(AnalyzeResult).with_retry(
            **structured_retry
        )
        self._match_chain = match_llm.with_structured_output(MatchResult).with_retry(
            **structured_retry
        )
        self._text_llm = base_llm.with_retry(
            retry_if_exception_type=_TRANSIENT_ERRORS,
            wait_exponential_jitter=True,
            stop_after_attempt=settings.GEMINI_MAX_RETRIES,
        )

    @property
    def provider_name(self) -> str:
        return "gemini"

    async def analyze(self, messages: List[BaseMessage]) -> AnalyzeResult:
        """
        Analyze resume via Function Calling and return structured suggestions.

        Args:
            messages: [SystemMessage, HumanMessage] from PromptBuilder.

        Returns:
            AnalyzeResult: Pydantic model populated by LangChain structured output.
        """
        if not self._analyze_chain:
            raise LLMAuthenticationError("Gemini API key not configured")
        try:
            result: AnalyzeResult = await self._analyze_chain.ainvoke(messages)
            logger.debug(
                f"analyze: received {len(result.suggestions)} suggestion(s)"
            )
            return result
        except OutputParserException as exc:
            logger.error(f"Structured output parsing failed (analyze): {exc}")
            raise LLMResponseError(str(exc))
        except Exception as exc:
            logger.error(f"Gemini analyze error: {exc}")
            raise _map_exception(exc)

    async def match(self, messages: List[BaseMessage]) -> MatchResult:
        """
        Match resume against JD via Function Calling and return structured score.

        Args:
            messages: [SystemMessage, HumanMessage] from PromptBuilder.

        Returns:
            MatchResult: Pydantic model with score, breakdown, suggestions.
        """
        if not self._match_chain:
            raise LLMAuthenticationError("Gemini API key not configured")
        try:
            result: MatchResult = await self._match_chain.ainvoke(messages)
            logger.debug(
                f"match: score={result.match_score}, "
                f"suggestions={len(result.suggestions)}"
            )
            return result
        except OutputParserException as exc:
            logger.error(f"Structured output parsing failed (match): {exc}")
            raise LLMResponseError(str(exc))
        except Exception as exc:
            logger.error(f"Gemini match error: {exc}")
            raise _map_exception(exc)

    async def generate(self, messages: List[BaseMessage]) -> LLMResponse:
        """Generate raw text for a feature-specific prompt."""
        return await self._generate_text(messages, operation="generate")

    async def optimize(self, messages: List[BaseMessage]) -> LLMResponse:
        """
        Optimize resume and return free-text Markdown content.

        Args:
            messages: [SystemMessage, HumanMessage] from PromptBuilder.

        Returns:
            LLMResponse: Raw Markdown string for downstream cleaning and PDF render.
        """
        return await self._generate_text(messages, operation="optimize")

    async def _generate_text(
        self,
        messages: List[BaseMessage],
        operation: str,
    ) -> LLMResponse:
        """Invoke the shared raw-text Gemini chain."""
        if not self._text_llm:
            raise LLMAuthenticationError("Gemini API key not configured")
        try:
            response = await self._text_llm.ainvoke(messages)
            content = _visible_text(response.content)
            logger.debug("%s: received %s chars", operation, len(content))
            return LLMResponse(content=content, model=settings.GEMINI_MODEL)
        except Exception as exc:
            logger.error("Gemini %s error: %s", operation, exc)
            raise _map_exception(exc)


def _visible_text(content) -> str:
    """Join visible Gemini chunks before moderation and JSON/Markdown parsing."""
    parts = []
    for block in content if isinstance(content, list) else [content]:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text" and not block.get("thought"):
            if not isinstance(block.get("text"), str):
                raise ValueError("Malformed Gemini text block")
            parts.append(block["text"])
    text = "".join(parts)
    if not text.strip():
        raise ValueError("Gemini returned no visible text")
    return text
