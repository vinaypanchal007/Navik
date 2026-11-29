from typing import Annotated

from fastapi import APIRouter, Depends

from app.llm.base import LLMProvider
from app.llm.provider_factory import get_provider
from app.schemas.model import ModelResponse, ModelsResponse
from app.services.chat_service import default_model, validate_provider_models
from app.core.auth_dependencies import AuthenticatedUser, get_current_user

router = APIRouter(prefix="/models", tags=["models"])
ProviderDependency = Annotated[LLMProvider, Depends(get_provider)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]


@router.get("", response_model=ModelsResponse)
async def list_models(provider: ProviderDependency, _: CurrentUserDependency) -> dict:
    models = await validate_provider_models(provider)
    default_model_id = default_model(models).id
    return {
        "models": [
            ModelResponse(
                id=model.id,
                context_window=model.context_window,
                max_completion_tokens=model.max_completion_tokens,
            )
            for model in models
        ],
        "default_model": default_model_id,
    }
