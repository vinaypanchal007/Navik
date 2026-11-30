from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase

from app.core.config import Settings, get_settings
from app.llm.base import LLMModel, LLMProvider, LLMProviderError
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.mongo_utils import parse_object_id
from app.schemas.chat import ChatRequest
from app.services.context_service import build_context
from app.services.workspace_grounding import WorkspaceGrounding


def default_model(models: list[LLMModel]) -> LLMModel:
    return next((model for model in models if model.id == get_settings().groq_model), models[0])


def select_model(models: list[LLMModel], model_id: str) -> LLMModel:
    if model_id in {"", "auto"}:
        return default_model(models)
    for model in models:
        if model.id == model_id:
            return model
    raise HTTPException(
        status_code=422,
        detail="The selected model is not currently available. Refresh the model list and choose another.",
    )


async def save_chat_user_message(
    database: AsyncDatabase, payload: ChatRequest, user_id: ObjectId | None = None
) -> tuple[ObjectId, dict, dict, bool]:
    conversations = ConversationRepository(database)
    conversation_id, conversation = await _require_conversation(
        conversations, payload.conversation_id, user_id
    )
    message, created = await MessageRepository(database).create_idempotent(
        conversation_id,
        "user",
        str(payload.request_id),
        {"content": payload.message, "attachments": payload.attachments},
    )
    changes: dict = {"selected_model": payload.selected_model}
    if conversation["title"] == "New chat" and (payload.message or payload.attachments):
        title = payload.message.strip() or payload.attachments[0]
        if len(title) > 60:
            title = f"{title[:57].rstrip()}..."
        changes["title"] = title
    await conversations.update(conversation_id, changes, user_id)
    return conversation_id, conversation, message, created


async def prepare_context(
    database: AsyncDatabase,
    conversation_id: ObjectId,
    user_message: dict,
    model: LLMModel,
    settings: Settings,
    *,
    agent_mode: bool = False,
    user_id: ObjectId | None = None,
    grounding: WorkspaceGrounding | None = None,
    project_memory: list[str] | None = None,
    project_instructions: str | None = None,
) -> tuple[list[dict[str, str]], int]:
    return await build_context(
        database=database,
        conversation_id=conversation_id,
        current_message_id=user_message["id"],
        current_message=user_message["content"]
        or (
            "The user selected one or more files, but their contents are not available "
            "in this phase. Ask them to paste the relevant content."
        ),
        model=model,
        settings=settings,
        agent_mode=agent_mode,
        user_id=user_id,
        grounding=grounding,
        project_memory=project_memory,
        project_instructions=project_instructions,
    )


async def validate_provider_models(provider: LLMProvider) -> list[LLMModel]:
    try:
        models = await provider.list_models()
    except LLMProviderError as error:
        status_code = {
            "configuration_error": 503,
            "authentication_error": 503,
            "rate_limit": 429,
            "timeout": 504,
            "network_error": 502,
        }.get(error.code, 502)
        raise HTTPException(status_code=status_code, detail=error.message) from error
    if not models:
        raise HTTPException(
            status_code=503,
            detail="Groq did not report any active chat-capable models.",
        )
    return models


async def _require_conversation(
    repository: ConversationRepository, conversation_id: str, user_id: ObjectId | None = None
) -> tuple[ObjectId, dict]:
    object_id = parse_object_id(conversation_id, "conversation_id")
    conversation = await repository.get(object_id, user_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return object_id, conversation
