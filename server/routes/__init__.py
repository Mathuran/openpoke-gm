from __future__ import annotations

from fastapi import APIRouter

from .activity import router as activity_router
from .avatar import router as avatar_router
from .chat import router as chat_router
from .gmail import router as gmail_router
from .meta import router as meta_router
from .settings import router as settings_router
from .state import router as state_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(meta_router)
api_router.include_router(chat_router)
api_router.include_router(gmail_router)
api_router.include_router(activity_router)
api_router.include_router(avatar_router)
api_router.include_router(settings_router)
api_router.include_router(state_router)

__all__ = ["api_router"]
