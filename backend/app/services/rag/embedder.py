"""
Gemini embedding adapter used by the RAG retriever.

Backed by langchain-google-genai's GoogleGenerativeAIEmbeddings so the RAG
path shares the same provider stack as the rest of the LLM layer instead of
depending on the standalone google-genai SDK directly.
"""

from typing import Optional

from langchain_google_genai import GoogleGenerativeAIEmbeddings

from app.core.config import settings

# Explicit task types keep query/document vectors in the correct embedding space.
# Some SDK defaults treat embed_query as RETRIEVAL_DOCUMENT; never rely on that.
QUERY_TASK_TYPE = "RETRIEVAL_QUERY"
DOCUMENT_TASK_TYPE = "RETRIEVAL_DOCUMENT"
EMBEDDING_RPC_TIMEOUT_SECONDS = 5.0


class _BoundedEmbeddingRPC:
    """Apply deadlines to the two RPCs used by the locked LangChain adapter.

    langchain-google-genai 3.2.0 exposes request_options, but its sync embedding
    methods do not forward those options to the underlying client. Wrap this
    embedder's private client instead of changing shared SDK state. RAG is an
    optional enhancement, so a failed RPC should degrade without retries.
    """

    def __init__(self, client):
        self._client = client

    def embed_content(self, request):
        return self._client.embed_content(
            request, timeout=EMBEDDING_RPC_TIMEOUT_SECONDS, retry=None
        )

    def batch_embed_contents(self, request):
        return self._client.batch_embed_contents(
            request, timeout=EMBEDDING_RPC_TIMEOUT_SECONDS, retry=None
        )


class GeminiEmbedder:
    """Small wrapper around the Gemini embedding API."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or settings.GEMINI_API_KEY
        self.model = model or settings.GEMINI_EMBEDDING_MODEL
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is required for RAG embeddings")

        self.client = GoogleGenerativeAIEmbeddings(
            model=self.model,
            google_api_key=self.api_key,
        )
        self.client.client = _BoundedEmbeddingRPC(self.client.client)

    def embed(self, text: str) -> list[float]:
        """Embed a single non-empty query string."""
        if not text or not text.strip():
            raise ValueError("Cannot embed empty text")

        return self.client.embed_query(
            text.strip(),
            task_type=QUERY_TASK_TYPE,
        )

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Embed multiple document strings in one batch call."""
        return self.client.embed_documents(
            [text.strip() for text in texts],
            task_type=DOCUMENT_TASK_TYPE,
        )
