from typing import Any

from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.mongo_utils import parse_object_id
from app.repositories.project_repository import ProjectRepository
from app.repositories.agent_repository import AgentRepository


async def validate_project(
    database: AsyncDatabase, project_id: str | None, user_id: ObjectId | None = None
) -> ObjectId | None:
    if project_id is None:
        return None
    object_id = parse_object_id(project_id, "project_id")
    if await ProjectRepository(database).get(object_id, user_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return object_id


async def require_conversation(
    repository: ConversationRepository, conversation_id: str, user_id: ObjectId | None = None
) -> tuple[ObjectId, dict[str, Any]]:
    object_id = parse_object_id(conversation_id, "conversation_id")
    conversation = await repository.get(object_id, user_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return object_id, conversation


async def delete_conversation(database: AsyncDatabase, conversation_id: str, user_id: ObjectId | None = None) -> None:
    conversations = ConversationRepository(database)
    object_id, _ = await require_conversation(conversations, conversation_id, user_id)
    messages = MessageRepository(database)
    await messages.delete_for_conversation(object_id, user_id)
    await AgentRepository(database).delete_for_conversation(object_id, user_id)
    if not await conversations.delete(object_id, user_id):
        raise HTTPException(status_code=404, detail="Conversation not found.")

