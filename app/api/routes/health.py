"""Salud del servicio y sesiones activas."""

from fastapi import APIRouter, Depends

from app.api.security import CurrentUser, require_admin
from app.application.sessions.session_manager import session_manager
from app.config.settings import settings
from app.infrastructure.database.supabase_db import db
from app.infrastructure.llm import prompt_manager

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check():
    """Health check. El frontend usa environment/version para la etiqueta del login."""
    config = await db.get_app_config()
    return {
        "status": "ok",
        "active_sessions": session_manager.get_active_session_count(),
        "db_connected": db.is_connected(),
        "environment": config.get("environment") or settings.APP_ENV,
        "version": config.get("version") or settings.APP_VERSION,
        # Los modelos son los que de verdad usa el servicio (configuración del deploy).
        "openai_realtime_model": settings.VC_OPENAI_REALTIME_MODEL,
        "openai_transcription_model": settings.VC_OPENAI_TRANSCRIPTION_MODEL,
        "openai_chat_model": settings.VC_OPENAI_CHAT_MODEL,
        "core_unyon_prompts": prompt_manager.enabled(),
    }


@router.get("/sessions")
async def list_sessions(_: CurrentUser = Depends(require_admin)):
    """Lista las sesiones de voz activas."""
    return {"sessions": session_manager.get_sessions_info()}
