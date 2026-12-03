"""Run bounded LLM operations inside their HTTP request.

There is no background worker, process-local result store, or pending queue.
Validation, storage reads, RAG, LLM retries and PDF generation share one deadline.
Cloud Run can therefore use request-based CPU allocation and scale to zero.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any

from fastapi import HTTPException, Request

from app.core.config import settings
from app.core.error_templates import (
    CONTENT_MODERATION_INPUT_BLOCKED,
    CONTENT_MODERATION_OUTPUT_BLOCKED,
    INTERNAL_SERVER_ERROR,
    LLM_AUTHENTICATION_ERROR,
    LLM_GENERIC_ERROR,
    LLM_INVALID_RESPONSE,
    LLM_RATE_LIMIT,
    LLM_SERVICE_UNAVAILABLE,
    LLM_TIMEOUT,
    RESUME_EMPTY_CONTENT,
)
from app.services.llm.exceptions import (
    LLMAuthenticationError,
    LLMException,
    LLMRateLimitError,
    LLMResponseError,
    LLMServiceUnavailableError,
    LLMTimeoutError,
)
from app.services.llm.llm_service import get_llm_service
from app.services.pdf_service import markdown_to_pdf
from app.services.prompt.builder import get_prompt_builder
from app.services.resume_service import get_resume_content
from app.services.validators.content_moderator import (
    ContentModerationError,
    get_content_moderator,
)

logger = logging.getLogger(__name__)
OPERATIONS = frozenset(
    {"analyze", "match", "optimize", "interview_start", "interview_answer"}
)

# Python cannot stop a running PDF thread when its awaiting request is cancelled.
# Keep admission occupied until the actual Future ends, not just until its await
# times out, so repeated failed requests cannot accumulate abandoned PDF work.
_pdf_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="resume-pdf")
_pdf_slot = threading.BoundedSemaphore(1)


class RequestExecutor:
    """Per-process admission control; busy requests fail fast instead of queuing.

    The active counter is only touched on the ASGI event loop, with no await
    between admission and increment. The limit applies per Uvicorn worker.
    """

    def __init__(
        self, *, max_concurrent: int | None = None, timeout_seconds: float | None = None
    ):
        self.max_concurrent = (
            max_concurrent
            if max_concurrent is not None
            else settings.LLM_MAX_CONCURRENT_REQUESTS
        )
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.LLM_REQUEST_TIMEOUT_SECONDS
        )
        if self.max_concurrent < 1 or self.timeout_seconds <= 0:
            raise ValueError("Concurrency and request timeout must be positive.")
        self._active = 0

    async def execute(
        self, operation: str, payload: Any, request: Request | None = None
    ) -> dict:
        if operation not in OPERATIONS:
            raise ValueError(f"Unknown operation: {operation}")
        if self._active >= self.max_concurrent:
            raise HTTPException(
                status_code=429,
                detail="The AI service is busy. Please wait a moment and try again.",
                headers={"Retry-After": "5"},
            )

        # A PDF left running by a timed-out request must not cause another
        # paid optimization call that cannot currently be rendered.
        if operation == "optimize":
            if not _pdf_slot.acquire(blocking=False):
                raise _pdf_busy_error()
            _pdf_slot.release()

        self._active += 1
        try:
            async with asyncio.timeout(self.timeout_seconds):
                if request is None:
                    return await _execute_operation(operation, payload)
                return await _execute_with_disconnect(operation, payload, request)
        except HTTPException:
            raise
        except Exception as exc:
            # CancelledError deliberately propagates. Do not detach a task or
            # retry a timed-out POST: the provider may already have received it.
            logger.warning(
                "Request operation %s failed (%s)", operation, type(exc).__name__
            )
            raise _public_http_error(exc) from exc
        finally:
            self._active -= 1


async def _execute_with_disconnect(
    operation: str, payload: Any, request: Request
) -> dict:
    """Cancel processing when ASGI reports a disconnect after body parsing.

    A proxy may delay or hide disconnects; the independent overall deadline
    still bounds async work. Neither task may outlive this function.
    """

    async def disconnected() -> None:
        while True:
            message = await request.receive()
            if message["type"] == "http.disconnect":
                return

    work = asyncio.create_task(
        _execute_operation(operation, payload), name=f"llm-request:{operation}"
    )
    watcher = asyncio.create_task(disconnected(), name=f"llm-disconnect:{operation}")
    try:
        done, _ = await asyncio.wait(
            {work, watcher}, return_when=asyncio.FIRST_COMPLETED
        )
        if work in done:
            return await work
        await watcher
        # The client has gone away; finally cancels and awaits its business work.
        raise HTTPException(status_code=499, detail="Client disconnected.")
    finally:
        for task in (work, watcher):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, watcher, return_exceptions=True)


async def _render_pdf(markdown_content: str) -> bytes:
    """Offload one PDF at a time; reject excess work without a thread queue."""
    slot = _pdf_slot
    if not slot.acquire(blocking=False):
        raise _pdf_busy_error()
    try:
        future = _pdf_executor.submit(markdown_to_pdf, markdown_content)
    except BaseException:
        slot.release()
        raise
    # A running Future cannot be cancelled. Its completion releases admission,
    # even if wrap_future's asyncio waiter was cancelled by timeout/disconnect.
    future.add_done_callback(lambda _future: slot.release())
    return await asyncio.wrap_future(future)


def _pdf_busy_error() -> HTTPException:
    return HTTPException(
        status_code=429,
        detail="PDF generation is busy. Please wait a moment and try again.",
        headers={"Retry-After": "5"},
    )


def _public_http_error(exc: Exception) -> HTTPException:
    """Map provider failures to stable HTTP statuses without leaking raw errors."""
    mappings = (
        (ContentModerationError, CONTENT_MODERATION_OUTPUT_BLOCKED),
        (LLMAuthenticationError, LLM_AUTHENTICATION_ERROR),
        (LLMRateLimitError, LLM_RATE_LIMIT),
        ((LLMTimeoutError, TimeoutError), LLM_TIMEOUT),
        (LLMServiceUnavailableError, LLM_SERVICE_UNAVAILABLE),
        (LLMResponseError, LLM_INVALID_RESPONSE),
        (LLMException, LLM_GENERIC_ERROR),
    )
    template = next(
        (template for kind, template in mappings if isinstance(exc, kind)),
        INTERNAL_SERVER_ERROR,
    )
    headers = {"Retry-After": "5"} if template.code == 429 else None
    return HTTPException(
        status_code=template.code, detail=template.detail, headers=headers
    )


@lru_cache
def get_request_executor() -> RequestExecutor:
    return RequestExecutor()


async def _execute_operation(operation: str, payload: Any) -> dict:
    """Execute once and return the original endpoint's business data."""
    if operation == "interview_start":
        from app.services.interview_service import start_interview

        response = await start_interview(payload)
        return response.data.model_dump()

    if operation == "interview_answer":
        from app.services.interview_service import evaluate_interview_answer

        response = await evaluate_interview_answer(payload)
        return response.data.model_dump()

    # ---- Retrieve resume content (common to all job types) ----
    resume_content = await get_resume_content(payload.session_id)

    if not resume_content or not resume_content.strip():
        raise HTTPException(
            status_code=RESUME_EMPTY_CONTENT.code, detail=RESUME_EMPTY_CONTENT.detail
        )

    moderator = get_content_moderator()
    builder = get_prompt_builder()

    if operation == "analyze":
        is_safe, reason = moderator.check_input(resume_content)
        if not is_safe:
            raise HTTPException(
                status_code=CONTENT_MODERATION_INPUT_BLOCKED.code, detail=reason
            )

        # Build RAG lazily while the HTTP request is active. Retrieval
        # failures degrade to the existing prompt.
        from app.services.rag import retrieve as retrieve_rag_context

        retrieved_context = await retrieve_rag_context(resume_content)
        prompt = builder.build_analyze_prompt(
            resume_content,
            retrieved_context=retrieved_context,
        )
        result = await get_llm_service().analyze_resume(prompt)

        return {
            "suggestions": [
                {
                    "category": s.category,
                    "priority": s.priority,
                    "title": s.title,
                    "description": s.description,
                    "example": s.example or "N/A",
                }
                for s in result.suggestions
            ]
        }

    elif operation == "match":
        has_jd = bool(payload.job_description and payload.job_description.strip())
        has_title = bool(payload.job_title and payload.job_title.strip())
        has_company = bool(payload.company_name and payload.company_name.strip())

        if has_jd:
            match_context = payload.job_description.strip()
        elif has_title or has_company:
            match_context = (
                "Target role context:\n"
                f"Company: {(payload.company_name or '').strip() or 'N/A'}\n"
                f"Job Title: {(payload.job_title or '').strip() or 'N/A'}\n"
                "Use this context to evaluate resume-job fit."
            )
        else:
            raise HTTPException(
                status_code=400,
                detail="Please provide at least one of Job Description, Job Title, or Company Name for matching.",
            )

        for text in (resume_content, match_context):
            is_safe, reason = moderator.check_input(text)
            if not is_safe:
                raise HTTPException(
                    status_code=CONTENT_MODERATION_INPUT_BLOCKED.code, detail=reason
                )

        try:
            prompt = builder.build_match_prompt(resume_content, match_context)
        except ValueError as exc:
            # PromptBuilder's JD checks are input validation, not provider errors.
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = await get_llm_service().match_resume(prompt)

        return {
            "match_score": result.match_score,
            "match_breakdown": {
                "skills_match": result.match_breakdown.skills_match,
                "experience_match": result.match_breakdown.experience_match,
                "education_match": result.match_breakdown.education_match,
                "keywords_match": result.match_breakdown.keywords_match,
            },
            "suggestions": [
                {
                    "category": s.category,
                    "priority": s.priority,
                    "title": s.title,
                    "description": s.description,
                    "action": s.action or "N/A",
                }
                for s in result.suggestions
            ],
        }

    elif operation == "optimize":
        is_safe, reason = moderator.check_input(resume_content)
        if not is_safe:
            raise HTTPException(
                status_code=CONTENT_MODERATION_INPUT_BLOCKED.code, detail=reason
            )

        if payload.job_description:
            is_safe, reason = moderator.check_input(payload.job_description)
            if not is_safe:
                raise HTTPException(
                    status_code=CONTENT_MODERATION_INPUT_BLOCKED.code, detail=reason
                )

        prompt = builder.build_optimize_prompt(
            resume_content,
            payload.job_description,
            payload.template,
        )
        result = await get_llm_service().optimize_resume(prompt)

        pdf_bytes = await _render_pdf(result.optimized_content)
        encoded_content = base64.b64encode(pdf_bytes).decode()

        return {"encoded_file": encoded_content}

    else:
        raise ValueError(f"Unknown job type: {operation}")
