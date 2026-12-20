"""
API Route Aggregation Module
"""

from fastapi import APIRouter, Response

from .interviews import router as interview_router
from .jobs import router as jobs_router
from .resumes import router as resumes_router

router = APIRouter()

# Register sub-routes
router.include_router(resumes_router, prefix="/resumes", tags=["Resume"])
router.include_router(interview_router, prefix="/interviews", tags=["Interview"])
router.include_router(jobs_router, prefix="/jobs", tags=["Jobs"])  # RA-82


@router.get("/warmup", status_code=204)
async def warmup() -> Response:
    """Reach Cloud Run through Firebase's /api/** rewrite without creating a job."""
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
