from pydantic import BaseModel


class HealthResponse(BaseModel):
    application_name: str
    status: str
    backend_status: str
