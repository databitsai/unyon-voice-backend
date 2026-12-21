"""Historial: conversaciones del usuario y sus mensajes."""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.api.security import get_session_user_id
from app.infrastructure.database.supabase_db import db

router = APIRouter(tags=["historial"])


class ConversationResponse(BaseModel):
    id: int
    user_id: str  # UUID de auth.users de Supabase
    session_id: Optional[str]
    title: Optional[str]
    created_at: str
    updated_at: str
    last_message: Optional[str] = None
    message_count: Optional[int] = None

class MessageResponse(BaseModel):
    id: int
    conversation_id: int
    role: str
    content: str
    audio_duration_ms: Optional[int]
    created_at: str

class UserConversationsResponse(BaseModel):
    user_id: str  # UUID de auth.users de Supabase
    conversations: List[ConversationResponse]
    total: int

class ConversationDetailResponse(BaseModel):
    conversation: ConversationResponse
    messages: List[MessageResponse]


@router.get("/users/{user_id}/conversations", response_model=UserConversationsResponse)
async def get_user_conversations(
    user_id: str,
    limit: int = Query(default=20, le=100),
    offset: int = Query(default=0, ge=0),
    system_key: Optional[str] = Query(default=None),
    session_user_id: str = Depends(get_session_user_id),
):
    """
    Conversaciones del usuario de la sesión (si viene system_key, solo las de ese coach).
    Devuelve las más recientes primero con preview del último mensaje.
    """
    if user_id != session_user_id:
        raise HTTPException(status_code=403, detail="Solo puedes ver tus conversaciones")
    conversations = await db.get_user_conversations(user_id, limit, offset, system_key)
    
    # Las fechas ya vienen como strings de Supabase
    def get_date(val):
        if not val:
            return None
        return val if isinstance(val, str) else val.isoformat()
    
    return UserConversationsResponse(
        user_id=user_id,
        conversations=[
            ConversationResponse(
                id=c['id'],
                user_id=c['user_id'],
                session_id=c['session_id'],
                title=c['title'],
                created_at=get_date(c.get('created_at')),
                updated_at=get_date(c.get('updated_at')),
                last_message=c.get('last_message'),
                message_count=c.get('message_count', 0)
            )
            for c in conversations
        ],
        total=len(conversations)
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailResponse)
async def get_conversation_detail(
    conversation_id: int,
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
    session_user_id: str = Depends(get_session_user_id),
):
    """
    Obtiene el detalle de una conversación con sus mensajes.
    Los mensajes se devuelven en orden cronológico.
    """
    conv = await db.get_conversation_by_id(conversation_id)
    
    # Mismo 404 si no existe o es de otra persona: no revela qué números existen.
    if not conv or str(conv.get("user_id")) != session_user_id:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")
    
    messages = await db.get_conversation_messages(conversation_id, limit, offset)
    
    # Parsear fechas (vienen como strings de Supabase)
    def parse_date(date_val):
        if not date_val:
            return None
        if isinstance(date_val, str):
            return date_val
        return date_val.isoformat()
    
    return ConversationDetailResponse(
        conversation=ConversationResponse(
            id=conv['id'],
            user_id=conv['user_id'],
            session_id=conv['session_id'],
            title=conv['title'],
            created_at=parse_date(conv.get('created_at')),
            updated_at=parse_date(conv.get('updated_at'))
        ),
        messages=[
            MessageResponse(
                id=m['id'],
                conversation_id=m['conversation_id'],
                role=m['role'],
                content=m['content'],
                audio_duration_ms=m.get('audio_duration_ms'),
                created_at=parse_date(m.get('created_at'))
            )
            for m in messages
        ]
    )
