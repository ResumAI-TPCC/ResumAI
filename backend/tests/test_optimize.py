"""Optimize returns a completed, downloadable PDF in the active request."""

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings

MOCK_RESUME_TEXT = """# John Doe
Email: john@example.com

## Experience
Software Engineer at Tech Corp (2020-2024)
- Built web applications
"""


@pytest.mark.parametrize("job_description", [None, "Senior Software Engineer position"])
@patch("app.services.request_executor.get_llm_service")
@patch("app.services.request_executor.get_resume_content", new_callable=AsyncMock)
def test_optimize_returns_pdf(mock_content, mock_llm, client, job_description):
    mock_content.return_value = MOCK_RESUME_TEXT
    mock_llm.return_value.optimize_resume = AsyncMock(
        return_value=SimpleNamespace(optimized_content=MOCK_RESUME_TEXT)
    )
    response = client.post(
        f"{settings.API_PREFIX}/resumes/optimize",
        json={"session_id": "test-session-123", "job_description": job_description},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["code"] == 200
    assert data["status"] == "ok"
    assert base64.b64decode(data["data"]["encoded_file"]).startswith(b"%PDF-")
    assert "job_id" not in data["data"]
    mock_content.assert_awaited_once_with("test-session-123")
    mock_llm.return_value.optimize_resume.assert_awaited_once()


def test_optimize_resume_missing_session_id(client):
    """Test optimize endpoint requires session_id"""
    response = client.post(
        f"{settings.API_PREFIX}/resumes/optimize",
        json={},
    )

    assert response.status_code == 422


def test_prompt_builder_optimize_without_jd():
    """RA-45: Test prompt builder generates optimize prompt without JD"""
    from app.services.prompt.builder import get_prompt_builder

    builder = get_prompt_builder()
    messages = builder.build_optimize_prompt("Some resume content")
    human_content = messages[1].content

    assert "Some resume content" in human_content
    assert "Target Job Description" not in human_content


def test_prompt_builder_optimize_with_jd():
    """RA-46: Test prompt builder generates optimize prompt with JD"""
    from app.services.prompt.builder import get_prompt_builder

    builder = get_prompt_builder()
    messages = builder.build_optimize_prompt(
        "Some resume content", "Senior Engineer at Google"
    )
    human_content = messages[1].content

    assert "Some resume content" in human_content
    assert "Senior Engineer at Google" in human_content
    assert "Target Job Description" in human_content


def test_prompt_builder_optimize_empty_content():
    """Test prompt builder rejects empty resume content"""
    import pytest
    from app.services.prompt.builder import get_prompt_builder

    builder = get_prompt_builder()
    with pytest.raises(ValueError, match="resume_content cannot be empty"):
        builder.build_optimize_prompt("")
