"""
Semantic retrieval over the resume knowledge base.
"""

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from app.core.config import settings

from .embedder import GeminiEmbedder
from .knowledge_base import build_knowledge_base, get_store

logger = logging.getLogger(__name__)

DEFAULT_TOP_K = 3

# Only one optional retrieval may run per process. A timed-out request cannot
# stop a running Python thread, so retain admission until the actual Future is
# done. New requests then skip RAG instead of accumulating abandoned workers.
_retrieval_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rag")
_retrieval_slot = threading.BoundedSemaphore(1)

# gemini-embedding-001 caps the number of input tokens per request. Bound the
# query well under that limit (~4 chars/token) so a long, multi-page resume
# never overflows the embedding input and silently loses retrieval.
MAX_QUERY_CHARS = 8000


def _sync_retrieve(
    query: str,
    top_k: int = DEFAULT_TOP_K,
    embedder: Optional[GeminiEmbedder] = None,
) -> list[str]:
    """Run the blocking retrieval path (numpy cosine similarity)."""
    if not query or not query.strip():
        return []

    store = get_store()
    if store is None:
        store = build_knowledge_base(embedder=embedder)

    if store.count() == 0:
        return []

    embed_query = query.strip()
    if len(embed_query) > MAX_QUERY_CHARS:
        logger.info(
            "RAG query truncated from %d to %d chars before embedding",
            len(embed_query),
            MAX_QUERY_CHARS,
        )
        embed_query = embed_query[:MAX_QUERY_CHARS]

    embedder = embedder or GeminiEmbedder()
    documents, metadatas, distances = store.query(
        query_embedding=embedder.embed(embed_query),
        top_k=min(top_k, store.count()),
    )

    for metadata, distance in zip(metadatas, distances):
        logger.debug(
            "RAG hit category=%s title=%s distance=%s",
            metadata.get("category"),
            metadata.get("title"),
            distance,
        )

    return [doc for doc in documents if doc]


async def retrieve(
    query: str,
    top_k: int = DEFAULT_TOP_K,
    embedder: Optional[GeminiEmbedder] = None,
    timeout_seconds: Optional[float] = None,
) -> list[str]:
    """Retrieve relevant resume guidance without blocking the event loop.

    Initialize the cached knowledge base on demand inside this request. Skip
    retrieval when its sole worker is busy and degrade to no context on failure.
    """
    if not query or not query.strip():
        return []

    timeout = (
        settings.RAG_RETRIEVAL_TIMEOUT_SECONDS
        if timeout_seconds is None
        else timeout_seconds
    )

    if timeout <= 0:
        return []
    slot = _retrieval_slot
    if not slot.acquire(blocking=False):
        logger.info("RAG retrieval busy; continuing without context")
        return []

    try:
        try:
            future = _retrieval_executor.submit(_sync_retrieve, query, top_k, embedder)
        except BaseException:
            slot.release()
            raise
        # This callback also runs if queued work is cancelled before starting.
        # If work already started, it releases the slot only when the thread ends.
        future.add_done_callback(lambda _future: slot.release())
        results = await asyncio.wait_for(
            asyncio.wrap_future(future),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "RAG retrieval timed out after %.1fs; continuing without context",
            timeout,
        )
        return []
    except Exception:
        logger.warning("RAG retrieval failed; continuing without context", exc_info=True)
        return []

    if results:
        logger.info("RAG retrieved %d snippet(s) for analysis", len(results))
    else:
        logger.warning(
            "RAG returned no context; analysis will run without retrieved guidance"
        )

    return results
