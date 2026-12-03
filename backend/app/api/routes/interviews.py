"""Mock interview endpoints executed within the active HTTP request."""

from fastapi import APIRouter, Request

from app.schemas.interview_schema import (
    EvaluateAnswerRequest,
    EvaluateAnswerResponse,
    StartInterviewRequest,
    StartInterviewResponse,
)
from app.services.request_executor import get_request_executor

router = APIRouter()


@router.post("/start", response_model=StartInterviewResponse)
async def start_mock_interview(payload: StartInterviewRequest, request: Request):
    result = await get_request_executor().execute("interview_start", payload, request)
    return StartInterviewResponse(data=result)


@router.post("/answer", response_model=EvaluateAnswerResponse)
async def evaluate_mock_interview_answer(
    payload: EvaluateAnswerRequest, request: Request
):
    result = await get_request_executor().execute("interview_answer", payload, request)
    return EvaluateAnswerResponse(data=result)
