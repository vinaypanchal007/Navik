from uuid import UUID
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status
from pymongo.asynchronous.database import AsyncDatabase

from app.core.database import get_database
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.schemas.message import MessageCreate, MessagePage, MessageResponse
from app.services.conversation_service import require_conversation
from app.core.auth_dependencies import AuthenticatedUser, get_current_user

router = APIRouter(prefix="/conversations/{conversation_id}/messages", tags=["messages"])
DatabaseDependency = Annotated[AsyncDatabase, Depends(get_database)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]


@router.post("", response_model=MessageResponse, status_code=status.HTTP_201_CREATED)
async def create_message(
    conversation_id: str,
    payload: MessageCreate,
    database: DatabaseDependency,
    response: Response,
    idempotency_key: UUID = Header(alias="Idempotency-Key"),
    current: CurrentUserDependency = None,
) -> dict:
    conversations = ConversationRepository(database)
    conversation_object_id, conversation = await require_conversation(
        conversations, conversation_id, current.id
    )
    message, created = await MessageRepository(database).create_idempotent(
        conversation_object_id,
        "user",
        str(idempotency_key),
        payload.model_dump(exclude={"role"}),
        current.id,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    if created:
        await conversations.touch(conversation_object_id, message["created_at"], current.id)

    if conversation["title"] == "New chat" and (
        payload.content.strip() or payload.attachments
    ):
        title = payload.content.strip() or payload.attachments[0]
        if len(title) > 60:
            title = f"{title[:57].rstrip()}..."
        await conversations.update(conversation_object_id, {"title": title}, current.id)
    return message


@router.get("", response_model=MessagePage)
async def list_messages(
    conversation_id: str,
    database: DatabaseDependency,
    current: CurrentUserDependency,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    latest: bool = False,
) -> dict:
    conversation_id_object, _ = await require_conversation(
        ConversationRepository(database), conversation_id, current.id
    )
    repository = MessageRepository(database)
    items, total = (
        await repository.list_recent(conversation_id_object, limit, offset, current.id)
        if latest
        else await repository.list(conversation_id_object, limit, offset, current.id)
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}
