from pydantic import BaseModel, ConfigDict


class ModelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    context_window: int | None
    max_completion_tokens: int | None


class ModelsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: list[ModelResponse]
    default_model: str
