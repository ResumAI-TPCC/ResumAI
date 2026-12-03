"""Resume endpoints: await processing and return the completed business result."""

from fastapi import APIRouter, File, Request, UploadFile, status

from app.schemas.resume_schema import (
    ResumeAnalyzeRequest,
    ResumeAnalyzeResponse,
    ResumeMatchRequest,
    ResumeMatchResponse,
    ResumeOptimizeRequest,
    ResumeOptimizeResponse,
    ResumeUploadResponse,
)
from app.services.request_executor import get_request_executor
from app.services.resume_service import upload_resume_to_gcs

router = APIRouter()


@router.post(
    "/", response_model=ResumeUploadResponse, status_code=status.HTTP_201_CREATED
)
async def upload_resume(file: UploadFile = File(...)):
    """Upload a resume file to GCS and return session information."""
    return await upload_resume_to_gcs(file)


@router.post("/analyze", response_model=ResumeAnalyzeResponse)
async def analyze_resume(payload: ResumeAnalyzeRequest, request: Request):
    result = await get_request_executor().execute("analyze", payload, request)
    return ResumeAnalyzeResponse(data=result)


@router.post("/match", response_model=ResumeMatchResponse)
async def match_resume(payload: ResumeMatchRequest, request: Request):
    result = await get_request_executor().execute("match", payload, request)
    return ResumeMatchResponse(data=result)


@router.post("/optimize", response_model=ResumeOptimizeResponse)
async def optimize_resume(payload: ResumeOptimizeRequest, request: Request):
    result = await get_request_executor().execute("optimize", payload, request)
    return ResumeOptimizeResponse(data=result)
