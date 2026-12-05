from pydantic import BaseModel


class Health(BaseModel):
    """Service health status."""

    status: str = "healthy"