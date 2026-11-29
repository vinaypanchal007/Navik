from fastapi import APIRouter
from app.api.routes import debug, previews

from app.api.routes import agent, auth, chat, conversations, dependencies, health, messages, models, projects, sandboxes, settings, workspace, terminal, terminal_executions

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router, tags=["health"])
api_router.include_router(auth.router)
api_router.include_router(conversations.router)
api_router.include_router(messages.router)
api_router.include_router(chat.router)
api_router.include_router(models.router)
api_router.include_router(projects.router)
api_router.include_router(settings.router)
api_router.include_router(workspace.router)
api_router.include_router(agent.router)

api_router.include_router(terminal.router)
api_router.include_router(terminal_executions.router)
api_router.include_router(dependencies.router)
api_router.include_router(sandboxes.router)
api_router.include_router(previews.router)
api_router.include_router(debug.router)

