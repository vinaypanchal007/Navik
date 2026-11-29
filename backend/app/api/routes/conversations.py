from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from pymongo.asynchronous.database import AsyncDatabase

from app.core.database import get_database
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.mongo_utils import parse_object_id
from app.schemas.conversation import (
    ConversationCreate,
    ConversationPage,
    ConversationPatch,
    ConversationResponse,
)
from app.services.conversation_service import delete_conversation, validate_project
from app.core.auth_dependencies import AuthenticatedUser, get_current_user

router = APIRouter(prefix="/conversations", tags=["conversations"])
DatabaseDependency = Annotated[AsyncDatabase, Depends(get_database)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]


@router.post("", response_model=ConversationResponse, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    payload: ConversationCreate, database: DatabaseDependency, current: CurrentUserDependency
) -> dict:
    values = payload.model_dump()
    values["project_id"] = await validate_project(database, payload.project_id, current.id)
    values["user_id"] = current.id
    return await ConversationRepository(database).create(values)


@router.get("", response_model=ConversationPage)
async def list_conversations(
    database: DatabaseDependency,
    current: CurrentUserDependency,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    items, total = await ConversationRepository(database).list(limit, offset, current.id)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/{conversation_id}", response_model=ConversationResponse)
async def get_conversation(conversation_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    object_id = parse_object_id(conversation_id, "conversation_id")
    conversation = await ConversationRepository(database).get(object_id, current.id)
    if conversation is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conversation


@router.patch("/{conversation_id}", response_model=ConversationResponse)
async def update_conversation(
    conversation_id: str, payload: ConversationPatch, database: DatabaseDependency, current: CurrentUserDependency
) -> dict:
    object_id = parse_object_id(conversation_id, "conversation_id")
    values = payload.model_dump(exclude_unset=True)
    if "project_id" in values:
        values["project_id"] = await validate_project(database, values["project_id"], current.id)
    conversation = await ConversationRepository(database).update(object_id, values, current.id)
    if conversation is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conversation


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_conversation(conversation_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> Response:
    await delete_conversation(database, conversation_id, current.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
