from fastapi import APIRouter

from backend.models.health import Health


router = APIRouter(tags=["Health"])


@router.get("/health")
async def health_check() -> Health:
    """Report that the service is up."""
    return Health()