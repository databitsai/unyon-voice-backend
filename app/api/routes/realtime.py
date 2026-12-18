"""WebSockets de voz (/ws) y chat de texto (/ws/chat). Mismo protocolo que la app anterior.

Query params:
  system_key  coach a usar (normas_policiales = Central, soft_skills = Althea).
  user_id     UUID de auth.users; asocia la sesión al usuario y guarda historial.
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.application.coach_config import (
    CoachDisabled,
    CoachNotFound,
    PromptsUnavailable,
    load_coach_config,
)
from app.application.sessions.chat_session import ChatSession
from app.application.sessions.session_manager import prepare_user_session, session_manager

router = APIRouter(tags=["realtime"])


async def _reject(websocket: WebSocket, code: str, message: str) -> None:
    await websocket.send_json({"type": "error", "code": code, "message": message})
    await websocket.close(code=1008)


async def _coach_or_reject(websocket: WebSocket, system_key: Optional[str], channel: str):
    if not system_key:
        await _reject(websocket, "coach_not_found", "Falta system_key (el coach a usar).")
        return None
    try:
        config = await load_coach_config(system_key, channel)  # type: ignore[arg-type]
    except CoachNotFound as e:
        await _reject(websocket, "coach_not_found", str(e))
        return None
    except CoachDisabled as e:
        await _reject(websocket, "coach_disabled", str(e))
        return None
    except PromptsUnavailable as e:
        print(f"[Server] Prompt no disponible para {system_key}: {e}")
        await _reject(websocket, "coach_not_configured", "El coach no tiene prompt disponible en este momento.")
        return None
    print(f"[Server] Coach {system_key} listo ({config['prompt_version']}, canal {channel})")
    return config


@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    system_key: Optional[str] = Query(default=None),
    user_id: Optional[str] = Query(default=None),
):
    """WebSocket de voz (audio PCM16 24 kHz en base64, ida y vuelta)."""
    await websocket.accept()
    coach_config = await _coach_or_reject(websocket, system_key, "voz")
    if coach_config is None:
        return

    try:
        session = await session_manager.create_session(websocket, user_id, coach_config)
    except ValueError as e:
        print(f"[Server] ERROR creando sesión para system_key='{system_key}': {e}")
        await _reject(websocket, "coach_not_configured", str(e))
        return
    print(f"[Server] Nueva sesión de voz: {session.id} (user_id: {user_id}, system_key: {system_key})")

    await websocket.send_json({
        "type": "session.created",
        "session_id": session.id,
        "user_id": user_id,
        "conversation_id": session.conversation_id,
    })

    try:
        while True:
            data = await websocket.receive_json()
            await session.handle_client_message(data)
    except WebSocketDisconnect:
        print(f"[Server] Cliente desconectado: {session.id}")
    except Exception as e:  # noqa: BLE001
        print(f"[Server] Error en sesión {session.id}: {e}")
    finally:
        await session_manager.remove_session(session.id)


@router.websocket("/ws/chat")
async def chat_websocket_endpoint(
    websocket: WebSocket,
    system_key: Optional[str] = Query(default=None),
    user_id: Optional[str] = Query(default=None),
):
    """
    WebSocket de chat de texto (sin voz).

    Cliente → servidor:
      {"type": "chat.message", "content": "texto del usuario"}
      {"type": "session.close"}

    Servidor → cliente:
      {"type": "session.created", "session_id": "...", "conversation_id": N}
      {"type": "chat.start"} / {"type": "chat.delta", "delta": "..."} / {"type": "chat.done", "content": "..."}
      {"type": "rag.context.injected", "query": "...", "context_length": N}
      {"type": "session.state_change", ...} / {"type": "function.executed", ...}   (Althea)
      {"type": "error", "error": "..."}
    """
    await websocket.accept()
    coach_config = await _coach_or_reject(websocket, system_key, "chat")
    if coach_config is None:
        return

    session_id = str(uuid.uuid4())
    conversation_id, user_context, user_email = await prepare_user_session(user_id, session_id, coach_config)

    try:
        session = ChatSession(
            session_id=session_id,
            client_ws=websocket,
            user_id=user_id,
            conversation_id=conversation_id,
            user_context=user_context,
            coach_config=coach_config,
            user_email=user_email,
        )
    except ValueError as e:
        print(f"[Chat] ERROR creando sesión para system_key='{system_key}': {e}")
        await _reject(websocket, "coach_not_configured", str(e))
        return

    print(f"[Chat] Nueva sesión: {session_id} (user_id: {user_id}, system_key: {system_key})")
    await websocket.send_json({
        "type": "session.created",
        "session_id": session_id,
        "user_id": user_id,
        "conversation_id": conversation_id,
    })
    await websocket.send_json({"type": "session.ready", "state": "ready"})

    try:
        while True:
            data = await websocket.receive_json()
            await session.handle_client_message(data)
    except WebSocketDisconnect:
        print(f"[Chat] Cliente desconectado: {session_id}")
    except Exception as e:  # noqa: BLE001
        print(f"[Chat] Error en sesión {session_id}: {e}")
    finally:
        await session.close()
