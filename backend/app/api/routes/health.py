from fastapi import APIRouter, HTTPException
from pymongo.errors import PyMongoError

from app.core.config import get_settings
from app.core.database import mongo_database
from app.schemas.health import HealthResponse

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    return HealthResponse(
        application_name=get_settings().app_name,
        status="running",
        backend_status="healthy",
    )


@router.get("/health/database")
async def get_database_health() -> dict[str, str]:
    try:
        await mongo_database.ping()
    except (HTTPException, PyMongoError) as error:
        raise HTTPException(
            status_code=503,
            detail={
                "backend_status": "healthy",
                "database_status": "disconnected",
            },
        ) from error
    return {
        "backend_status": "healthy",
        "database_status": "connected",
    }
