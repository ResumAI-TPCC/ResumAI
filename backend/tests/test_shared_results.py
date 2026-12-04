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
