import asyncio
import uuid
from typing import Any, Dict, List, Optional

from fastapi import WebSocket

from app.application.sessions.voice_session import VoiceSession
from app.infrastructure.database.supabase_db import db


async def prepare_user_session(
    user_id: Optional[str],
    session_id: str,
    coach_config: Dict[str, Any],
) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Crea la conversación y junta el contexto del usuario (en paralelo, para no frenar el arranque).

    Devuelve (conversation_id, user_context, user_email).
    """
    if not user_id or not db.is_connected():
        return None, None, None
    system_key = coach_config.get("system_key")
    try:
        conversation, user_context, user_email, last_althea = await asyncio.gather(
            db.create_conversation(user_id=user_id, session_id=session_id, title=None, coach_key=system_key),
            db.get_user_context_summary(user_id, system_key=system_key),
            db.get_user_email(user_id),
            db.get_last_althea_session(user_id) if coach_config.get("mode") == "guided" else _none(),
        )
    except Exception as e:  # noqa: BLE001
        print(f"[SessionManager] Error preparando sesión de {user_id}: {e}")
        return None, None, None

    if last_althea:
        user_context = (user_context or "") + (
            "\n\nÚltima sesión con Althea:"
            f"\n- Competencia: {last_althea.get('competencia') or 'N/D'}"
            f"\n- Subtema: {last_althea.get('subtema') or 'N/D'}"
            f"\n- Nivel: {last_althea.get('diagnostico_nivel') or 'N/D'}"
            f"\n- Examen: {last_althea.get('porcentaje_examen') or 0}%"
            f"\n- Estado: {last_althea.get('estado') or 'N/D'}"
        )
    print(f"[SessionManager] Contexto de {user_id}: {len(user_context or '')} chars")
    return (conversation or {}).get("id"), user_context, user_email


async def _none() -> None:
    return None


class SessionManager:
    """Gestiona múltiples sesiones de voz concurrentes"""

    def __init__(self):
        self.sessions: Dict[str, VoiceSession] = {}

    async def create_session(
        self,
        client_ws: WebSocket,
        user_id: Optional[str],
        coach_config: Dict[str, Any],
    ) -> VoiceSession:
        """Crea una nueva sesión de voz asociada (opcionalmente) a un usuario."""
        session_id = str(uuid.uuid4())
        conversation_id, user_context, user_email = await prepare_user_session(user_id, session_id, coach_config)
        session = VoiceSession(
            session_id=session_id,
            client_ws=client_ws,
            user_id=user_id,
            conversation_id=conversation_id,
            user_context=user_context,
            coach_config=coach_config,
            user_email=user_email,
        )
        self.sessions[session_id] = session
        return session

    def get_session(self, session_id: str) -> Optional[VoiceSession]:
        return self.sessions.get(session_id)

    async def remove_session(self, session_id: str):
        session = self.sessions.pop(session_id, None)
        if session:
            await session.close()

    def get_active_session_count(self) -> int:
        return len(self.sessions)

    def get_sessions_info(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": s.id,
                "state": s.state.value,
                "created_at": s.created_at,
                "system_key": s.coach_config.get("system_key"),
                "is_connected_to_openai": s.is_connected_to_openai(),
            }
            for s in self.sessions.values()
        ]

    async def close_all_sessions(self):
        for session in list(self.sessions.values()):
            await session.close()
        self.sessions.clear()
        print("[SessionManager] Todas las sesiones cerradas")


# Instancia única (la usan los WebSockets y /health)
session_manager = SessionManager()
