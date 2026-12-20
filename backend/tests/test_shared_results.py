from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from google.api_core.exceptions import NotFound

from app.services.jobs.shared_results import SharedResults
from app.services.llm.gemini_provider import _visible_text


def test_visible_chunks():
    assert _visible_text("hello") == "hello"
    assert _visible_text(["hel", {"type": "thinking", "text": "hidden"},
                          {"type": "text", "text": "lo"}]) == "hello"
    with pytest.raises(ValueError):
        _visible_text([{"type": "text", "thought": True, "text": "hidden"}])


@pytest.mark.parametrize("success", [True, False])
def test_shared_snapshots(success):
    bucket = MagicMock()
    blob = bucket.blob.return_value
    blob.download_as_bytes.side_effect = lambda **kw: blob.upload_from_string.call_args.args[0]
    writer, reader = SharedResults(bucket), SharedResults(bucket)
    key = str(uuid4())
    writer.create(key, "optimize")
    assert reader.get(key)["status"] == "pending"
    writer.set_processing(key)
    assert reader.get(key)["status"] == "processing"
    if success:
        writer.set_completed(key, {"pdf": "abc"})
        assert reader.get(key)["result"] == {"pdf": "abc"}
    else:
        writer.set_failed(key, "error")
        assert reader.get(key)["error"] == "error"
    assert writer.size() == 0
    assert SharedResults(bucket, -1).get(key) is None
    assert reader.get("../bad") is None
    blob.download_as_bytes.side_effect = NotFound("missing")
    assert reader.get(key) is None
    blob.download_as_bytes.side_effect = OSError()
    with pytest.raises(OSError):
        reader.get(key)


def test_deadline_fences_writer():
    from google.api_core.exceptions import PreconditionFailed

    bucket = MagicMock()
    blob = bucket.blob.return_value
    blob.generation = 0

    def upload(data, if_generation_match, **kwargs):
        if if_generation_match != blob.generation:
            raise PreconditionFailed("stale")
        blob.generation += 1
        blob.download_as_bytes.return_value = data

    blob.upload_from_string.side_effect = upload
    writer = SharedResults(bucket)
    key = str(uuid4())
    writer.create(key, "analyze", "digest")
    writer._save(key, deadline=1)
    reader = SharedResults(bucket)
    assert reader.get(key)["error_code"] == "JOB_INTERRUPTED"
    with pytest.raises(PreconditionFailed):
        writer.set_completed(key, {})
    assert reader.get(key)["status"] == "failed"


def test_cancel_retry_once(monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from app.core.config import settings
    from app.services.jobs.job_manager import JobManager
    from app.schemas.resume_schema import ResumeAnalyzeRequest

    bucket = MagicMock()
    blobs = {}

    def blob(name):
        if name not in blobs:
            obj = blobs[name] = MagicMock()

            def read(**kwargs):
                if not obj.upload_from_string.called:
                    raise NotFound("missing")
                return obj.upload_from_string.call_args.args[0]

            obj.download_as_bytes.side_effect = read
        return blobs[name]

    bucket.blob.side_effect = blob
    manager = JobManager()
    manager._result_manager = SharedResults(bucket)
    monkeypatch.setattr(settings, "JOB_RESULTS_BUCKET", "test")

    async def exercise():
        started = asyncio.Event()

        async def blocked(*args):
            started.set()
            await asyncio.sleep(60)

        manager._execute_job = blocked
        await manager.start()
        payload = ResumeAnalyzeRequest(session_id=str(uuid4()))
        parent = await manager.submit_shared("analyze", payload)
        await asyncio.wait_for(started.wait(), 5)
        payload.retry_of = parent
        with pytest.raises(HTTPException):
            await manager.submit_shared("analyze", payload)
        await manager.stop()
        child = await manager.submit_shared("analyze", payload)
        assert await manager.submit_shared("analyze", payload) == child
        assert manager.queue_depth == 1
        payload.session_id = str(uuid4())
        with pytest.raises(HTTPException):
            await manager.submit_shared("analyze", payload)

    asyncio.run(exercise())


async def test_shutdown_survives_interruption_write_failure(monkeypatch, caplog):
    import asyncio
    from app.core.config import settings
    from app.schemas.resume_schema import ResumeAnalyzeRequest
    from app.services.jobs.job_manager import JobManager

    manager = JobManager()
    store = manager._result_manager = MagicMock()
    store.remaining.return_value = 600
    store.interrupt.side_effect = OSError("storage unavailable")
    monkeypatch.setattr(settings, "JOB_RESULTS_BUCKET", "test")
    started = asyncio.Event()

    async def blocked(*args):
        started.set()
        await asyncio.Event().wait()

    manager._execute_job = blocked
    payload = ResumeAnalyzeRequest(session_id=str(uuid4()))
    job_id = await manager.submit_shared("analyze", payload)
    await manager.start()
    await asyncio.wait_for(started.wait(), 5)
    # A second cancellation from wait_for would hide a swallowed shutdown signal.
    await asyncio.wait_for(asyncio.shield(manager.stop()), 2)
    store.interrupt.assert_called_once_with(job_id)
    assert manager._worker_task.done()
    assert "Failed to record interruption" in caplog.text
