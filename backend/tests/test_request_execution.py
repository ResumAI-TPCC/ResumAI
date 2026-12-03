"""Contract, backpressure and deadline regression tests for request execution."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from app.core import error_templates
from app.main import create_app
from app.schemas.resume_schema import ResumeAnalyzeRequest, ResumeOptimizeRequest
from app.services.llm.exceptions import (
    LLMAuthenticationError,
    LLMException,
    LLMRateLimitError,
    LLMResponseError,
    LLMServiceUnavailableError,
    LLMTimeoutError,
)
from app.services.request_executor import RequestExecutor
from app.services.validators.content_moderator import ContentModerationError


CASES = [
    ("/resumes/analyze", "analyze", {"session_id": "s"}, {"suggestions": []}),
    (
        "/resumes/match",
        "match",
        {"session_id": "s", "job_description": "Python engineer"},
        {
            "match_score": 80,
            "match_breakdown": {
                "skills_match": 80,
                "experience_match": 80,
                "education_match": 80,
                "keywords_match": 80,
            },
            "suggestions": [],
        },
    ),
    ("/resumes/optimize", "optimize", {"session_id": "s"}, {"encoded_file": "cGRm"}),
    (
        "/interviews/start",
        "interview_start",
        {"session_id": "s", "job_description": "Python engineer"},
        {"interview_id": "mock-1", "questions": []},
    ),
    (
        "/interviews/answer",
        "interview_answer",
        {
            "interview_id": "mock-1",
            "session_id": "s",
            "question_id": "q1",
            "question_type": "resume_based",
            "question": "Tell us about your experience.",
            "answer": "I built Python APIs.",
            "job_description": "Python engineer",
        },
        {
            "question_id": "q1",
            "score": 70,
            "strengths": ["Relevant"],
            "weaknesses": ["Needs detail"],
            "suggestions": ["Add metrics"],
            "improved_answer": "I built APIs with measured results.",
            "jd_alignment": "Relevant Python experience",
            "scoring_breakdown": {
                "relevance": 20,
                "specificity": 15,
                "structure": 15,
                "impact": 10,
                "communication": 10,
            },
        },
    ),
]


@pytest.mark.parametrize("path,operation,payload,result", CASES)
async def test_all_routes_wait_for_result_and_reject_excess_work(
    path, operation, payload, result
):
    executor = RequestExecutor(max_concurrent=1, timeout_seconds=1)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def work(actual_operation, request):
        assert actual_operation == operation
        entered.set()
        await finish.wait()
        return result

    with (
        patch("app.api.routes.resumes.get_request_executor", return_value=executor),
        patch("app.api.routes.interviews.get_request_executor", return_value=executor),
        patch(
            "app.services.request_executor._execute_operation", side_effect=work
        ) as execute,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
        ) as client:
            first = asyncio.create_task(client.post("/api" + path, json=payload))
            await asyncio.wait_for(entered.wait(), timeout=1)
            try:
                assert not first.done(), (
                    "The endpoint must not acknowledge unfinished work."
                )
                busy = await client.post("/api" + path, json=payload)
                assert busy.status_code == 429
                assert busy.headers["retry-after"] == "5"
                assert execute.await_count == 1
            finally:
                finish.set()
            response = await first
            assert response.status_code == 200
            assert response.json() == {"code": 200, "status": "ok", "data": result}
            assert "job_id" not in response.json()["data"]
            # Finished work releases capacity; there is no pending queue to drain.
            assert (await client.post("/api" + path, json=payload)).status_code == 200


async def test_deadline_includes_storage_validation_and_cancels_async_work():
    executor = RequestExecutor(timeout_seconds=0.03)
    cancelled = asyncio.Event()

    async def slow_read(session_id):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    with (
        patch(
            "app.services.request_executor.get_resume_content", side_effect=slow_read
        ),
        patch("app.services.request_executor.get_llm_service") as get_llm,
    ):
        with pytest.raises(HTTPException) as caught:
            await executor.execute("analyze", ResumeAnalyzeRequest(session_id="s"))
        assert caught.value.status_code == 504
        assert caught.value.detail == error_templates.LLM_TIMEOUT.detail
        assert cancelled.is_set()
        get_llm.assert_not_called()

    with patch(
        "app.services.request_executor._execute_operation",
        new=AsyncMock(return_value={"suggestions": []}),
    ):
        assert await executor.execute("analyze", None) == {"suggestions": []}


async def test_request_cancellation_propagates_and_releases_capacity():
    executor = RequestExecutor()
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def work(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    with patch("app.services.request_executor._execute_operation", side_effect=work):
        task = asyncio.create_task(executor.execute("analyze", None))
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()

    with patch(
        "app.services.request_executor._execute_operation",
        new=AsyncMock(return_value={}),
    ):
        assert await executor.execute("analyze", None) == {}


@pytest.mark.parametrize(
    "exception,template",
    [
        (LLMAuthenticationError, error_templates.LLM_AUTHENTICATION_ERROR),
        (LLMRateLimitError, error_templates.LLM_RATE_LIMIT),
        (LLMTimeoutError, error_templates.LLM_TIMEOUT),
        (LLMServiceUnavailableError, error_templates.LLM_SERVICE_UNAVAILABLE),
        (LLMResponseError, error_templates.LLM_INVALID_RESPONSE),
        (LLMException, error_templates.LLM_GENERIC_ERROR),
        (ContentModerationError, error_templates.CONTENT_MODERATION_OUTPUT_BLOCKED),
        (RuntimeError, error_templates.INTERNAL_SERVER_ERROR),
    ],
)
async def test_errors_keep_public_status_and_never_expose_provider_details(
    exception, template
):
    executor = RequestExecutor()
    with patch(
        "app.services.request_executor._execute_operation",
        side_effect=exception("private provider credential"),
    ):
        with pytest.raises(HTTPException) as caught:
            await executor.execute("analyze", None)
        assert caught.value.status_code == template.code
        assert caught.value.detail == template.detail
        assert "private provider credential" not in caught.value.detail
    with patch(
        "app.services.request_executor._execute_operation",
        new=AsyncMock(return_value={}),
    ):
        assert await executor.execute("analyze", None) == {}


@pytest.mark.parametrize("content,status", [("", 400), ("   ", 400)])
def test_empty_resume_still_rejected_before_llm(client, content, status):
    with (
        patch(
            "app.services.request_executor.get_resume_content",
            new=AsyncMock(return_value=content),
        ),
        patch("app.services.request_executor.get_llm_service") as llm,
    ):
        response = client.post("/api/resumes/analyze", json={"session_id": "s"})
    assert response.status_code == status
    assert response.json()["detail"] == error_templates.RESUME_EMPTY_CONTENT.detail
    llm.assert_not_called()


def test_input_moderation_still_returns_400(client):
    with (
        patch(
            "app.services.request_executor.get_resume_content",
            new=AsyncMock(return_value="Resume"),
        ),
        patch("app.services.request_executor.get_content_moderator") as moderator,
        patch("app.services.request_executor.get_llm_service") as llm,
    ):
        moderator.return_value.check_input.return_value = (False, "Unsafe input")
        response = client.post("/api/resumes/analyze", json={"session_id": "s"})
    assert response.status_code == 400
    llm.assert_not_called()


@pytest.mark.parametrize(
    "job_description,job_title,company_name",
    [
        ("Python engineer with API development experience", None, None),
        ("", "Engineer", "Example Co"),
    ],
)
def test_match_returns_result_and_preserves_role_context(
    client, job_description, job_title, company_name
):
    result = SimpleNamespace(
        match_score=80,
        match_breakdown=SimpleNamespace(
            skills_match=80, experience_match=80, education_match=80, keywords_match=80
        ),
        suggestions=[
            SimpleNamespace(
                category="skills",
                priority="high",
                title="Add evidence",
                description="Use examples",
                action=None,
            )
        ],
    )
    llm = MagicMock()
    llm.match_resume = AsyncMock(return_value=result)
    with (
        patch(
            "app.services.request_executor.get_resume_content",
            new=AsyncMock(return_value="Python resume"),
        ) as content,
        patch("app.services.request_executor.get_llm_service", return_value=llm),
    ):
        response = client.post(
            "/api/resumes/match",
            json={
                "session_id": "s",
                "job_description": job_description,
                "job_title": job_title,
                "company_name": company_name,
            },
        )
    assert response.status_code == 200
    assert response.json()["data"]["match_score"] == 80
    assert response.json()["data"]["suggestions"][0]["action"] == "N/A"
    content.assert_awaited_once()
    messages = llm.match_resume.await_args.args[0]
    assert (job_description or company_name) in "\n".join(
        message.content for message in messages
    )


def test_match_rejects_missing_role_context(client):
    with patch(
        "app.services.request_executor.get_resume_content",
        new=AsyncMock(return_value="Python resume"),
    ):
        response = client.post(
            "/api/resumes/match", json={"session_id": "s", "job_description": " "}
        )
    assert response.status_code == 400
    assert "at least one" in response.json()["detail"]


def test_match_rejects_invalid_jd_before_calling_provider(client):
    with (
        patch(
            "app.services.request_executor.get_resume_content",
            new=AsyncMock(return_value="Python resume"),
        ),
        patch("app.services.request_executor.get_llm_service") as llm,
    ):
        response = client.post(
            "/api/resumes/match", json={"session_id": "s", "job_description": "tiny"}
        )
    assert response.status_code == 400
    assert "too short" in response.json()["detail"]
    llm.assert_not_called()


def test_no_startup_rag_work_or_job_polling_api():
    with patch("app.services.rag.build_knowledge_base") as build:
        with TestClient(create_app()) as client:
            assert client.get("/api/jobs/previous-job").status_code == 404
            schema = client.get("/api/openapi.json").json()
            for path, _, _, _ in CASES:
                assert "200" in schema["paths"]["/api" + path]["post"]["responses"]
                assert "202" not in schema["paths"]["/api" + path]["post"]["responses"]
        build.assert_not_called()


@pytest.mark.parametrize("path,operation,payload,result", CASES)
async def test_real_asgi_disconnect_cancels_processing_and_releases_capacity(
    path, operation, payload, result
):
    """Cancelling a client connection is distinct from cancelling a Python task."""
    executor = RequestExecutor(timeout_seconds=1)
    entered, cancelled = asyncio.Event(), asyncio.Event()
    incoming = asyncio.Queue()
    await incoming.put(
        {
            "type": "http.request",
            "body": json.dumps(payload).encode(),
            "more_body": False,
        }
    )
    sent = []

    async def receive():
        return await incoming.get()

    async def send(message):
        sent.append(message)

    async def work(actual_operation, request):
        assert actual_operation == operation
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api" + path,
        "raw_path": ("/api" + path).encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345),
        "server": ("test", 80),
    }
    with (
        patch("app.api.routes.resumes.get_request_executor", return_value=executor),
        patch("app.api.routes.interviews.get_request_executor", return_value=executor),
        patch(
            "app.services.request_executor._execute_operation", side_effect=work
        ) as execute,
    ):
        task = asyncio.create_task(create_app()(scope, receive, send))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            await incoming.put({"type": "http.disconnect"})
            await asyncio.wait_for(task, 1)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        assert cancelled.is_set()
        assert (
            next(m for m in sent if m["type"] == "http.response.start")["status"] == 499
        )
        assert not any(
            task.get_name().startswith(("llm-request:", "llm-disconnect:"))
            for task in asyncio.all_tasks()
        )
        execute.side_effect = None
        execute.return_value = result
        assert await executor.execute(operation, None) == result


@pytest.mark.parametrize("ending", ["cancel", "timeout", "success"])
async def test_request_watcher_and_business_task_are_cleaned_up(ending):
    executor = RequestExecutor(timeout_seconds=0.05 if ending == "timeout" else 1)
    work_started, watch_started, finish = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    work_finished, watch_finished = asyncio.Event(), asyncio.Event()

    async def receive():
        watch_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            watch_finished.set()

    async def work(*args):
        work_started.set()
        try:
            await finish.wait()
            return {"suggestions": []}
        finally:
            work_finished.set()

    request = Request({"type": "http"}, receive=receive)
    with patch("app.services.request_executor._execute_operation", side_effect=work):
        task = asyncio.create_task(executor.execute("analyze", None, request))
        await asyncio.wait_for(work_started.wait(), 1)
        await asyncio.wait_for(watch_started.wait(), 1)
        if ending == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif ending == "timeout":
            with pytest.raises(HTTPException) as caught:
                await task
            assert caught.value.status_code == 504
        else:
            finish.set()
            assert await task == {"suggestions": []}
        assert work_finished.is_set()
        assert watch_finished.is_set()
        assert not any(
            task.get_name().startswith(("llm-request:", "llm-disconnect:"))
            for task in asyncio.all_tasks()
        )


async def test_pdf_timeout_does_not_admit_a_second_running_pdf_thread():
    executor = RequestExecutor(timeout_seconds=0.05)
    pdf_executor = ThreadPoolExecutor(max_workers=1)
    pdf_slot = threading.BoundedSemaphore(1)
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def slow_pdf(content):
        started.set()
        release.wait(2)
        finished.set()
        return b"pdf"

    moderator = MagicMock()
    moderator.check_input.return_value = (True, "")
    llm = MagicMock()
    llm.optimize_resume = AsyncMock(
        return_value=SimpleNamespace(optimized_content="Resume")
    )
    payload = ResumeOptimizeRequest(session_id="s")
    try:
        with (
            patch("app.services.request_executor._pdf_executor", pdf_executor),
            patch("app.services.request_executor._pdf_slot", pdf_slot),
            patch(
                "app.services.request_executor.markdown_to_pdf", side_effect=slow_pdf
            ) as render,
            patch(
                "app.services.request_executor.get_resume_content",
                new=AsyncMock(return_value="Resume"),
            ),
            patch(
                "app.services.request_executor.get_content_moderator",
                return_value=moderator,
            ),
            patch(
                "app.services.request_executor.get_prompt_builder",
                return_value=MagicMock(),
            ),
            patch("app.services.request_executor.get_llm_service", return_value=llm),
        ):
            first = asyncio.create_task(executor.execute("optimize", payload))
            assert await asyncio.to_thread(started.wait, 1)
            with pytest.raises(HTTPException) as caught:
                await first
            assert caught.value.status_code == 504
            assert not finished.is_set()

            with pytest.raises(HTTPException) as busy:
                await executor.execute("optimize", payload)
            assert busy.value.status_code == 429
            assert busy.value.headers["Retry-After"] == "5"
            render.assert_called_once()
            llm.optimize_resume.assert_awaited_once()

            release.set()
            # Wait for the actual Future's callback, not merely the thread body.
            await asyncio.wrap_future(pdf_executor.submit(lambda: None))
            assert await executor.execute("optimize", payload) == {
                "encoded_file": "cGRm"
            }
            assert render.call_count == 2
    finally:
        release.set()
        pdf_executor.shutdown(wait=True)
