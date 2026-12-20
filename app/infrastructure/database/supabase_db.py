"""Base única (el Supabase de los usuarios) por URL + llave, igual que SIGMA.

Usa la API de Supabase (PostgREST + Auth admin) con la llave de servicio
(VC_SUPABASE_KEY, en Secret Manager): no hay usuario ni contraseña de Postgres.
Las tablas tienen RLS sin políticas; la llave de servicio es la única que entra.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from supabase import AsyncClient, acreate_client

from app.config.settings import settings


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class Database:
    """Mismas operaciones que usaba la app anterior (asyncpg), ahora vía Supabase."""

    def __init__(self) -> None:
        self.client: Optional[AsyncClient] = None

    async def connect(self) -> None:
        if self.client:
            return
        if not (settings.VC_SUPABASE_URL and settings.VC_SUPABASE_KEY):
            raise Exception("[Database] Faltan VC_SUPABASE_URL / VC_SUPABASE_KEY")
        client = await acreate_client(settings.VC_SUPABASE_URL, settings.VC_SUPABASE_KEY)
        # Prueba rápida: si la llave o las tablas fallan, se ve en el arranque.
        await client.table("conversations").select("id").limit(1).execute()
        self.client = client
        print("[Database] Conectado a Supabase")

    async def close(self) -> None:
        self.client = None

    def is_connected(self) -> bool:
        return self.client is not None

    # ==================== CONVERSACIONES ====================

    async def create_conversation(
        self,
        user_id: str,
        session_id: str,
        title: Optional[str] = None,
        coach_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not self.client:
            return {}
        res = await self.client.table("conversations").insert(
            {"user_id": user_id, "session_id": session_id, "title": title, "coach_key": coach_key}
        ).execute()
        return res.data[0] if res.data else {}

    async def get_conversation_by_id(self, conversation_id: int) -> Optional[Dict[str, Any]]:
        if not self.client:
            return None
        res = await self.client.table("conversations").select("*").eq("id", conversation_id).limit(1).execute()
        return res.data[0] if res.data else None

    async def get_user_conversations(
        self,
        user_id: str,
        limit: int = 20,
        offset: int = 0,
        system_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Conversaciones del usuario (opcionalmente de un coach) con el último mensaje y el total."""
        if not self.client:
            return []
        q = (
            self.client.table("conversations")
            .select("id,user_id,session_id,title,coach_key,created_at,updated_at,"
                    "last:messages(content,created_at),total:messages(count)")
            .eq("user_id", user_id)
            .order("updated_at", desc=True)
            .order("created_at", desc=True, foreign_table="last")
            .limit(1, foreign_table="last")
            .range(offset, offset + limit - 1)
        )
        if system_key:
            q = q.eq("coach_key", system_key)
        res = await q.execute()
        out = []
        for row in res.data or []:
            last = row.pop("last", None) or []
            total = row.pop("total", None) or []
            row["last_message"] = last[0]["content"] if last else None
            row["message_count"] = total[0]["count"] if total else 0
            out.append(row)
        return out

    # ==================== MENSAJES ====================

    async def add_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        audio_duration_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not self.client:
            return {}
        res = await self.client.table("messages").insert({
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "audio_duration_ms": audio_duration_ms,
        }).execute()
        await self.client.table("conversations").update({"updated_at": _now()}).eq("id", conversation_id).execute()
        return res.data[0] if res.data else {}

    async def get_conversation_messages(
        self, conversation_id: int, limit: int = 50, offset: int = 0
    ) -> List[Dict[str, Any]]:
        if not self.client:
            return []
        res = await (
            self.client.table("messages")
            .select("id,conversation_id,role,content,audio_duration_ms,created_at")
            .eq("conversation_id", conversation_id)
            .order("created_at")
            .range(offset, offset + limit - 1)
            .execute()
        )
        return res.data or []

    # ==================== USUARIO ====================

    async def _auth_user(self, user_id: str):
        if not self.client:
            return None
        try:
            res = await self.client.auth.admin.get_user_by_id(user_id)
            return res.user
        except Exception as e:  # noqa: BLE001
            print(f"[Database] No se pudo leer el usuario {user_id}: {e}")
            return None

    async def get_user_email(self, user_id: str) -> Optional[str]:
        user = await self._auth_user(user_id)
        return user.email if user else None

    async def get_user_context_summary(
        self,
        user_id: str,
        max_conversations: int = 3,
        messages_per_conversation: int = 5,
        system_key: Optional[str] = None,
    ) -> str:
        """Nombre, correo y las últimas conversaciones del usuario con ese coach."""
        if not self.client:
            return ""
        parts: List[str] = []

        user = await self._auth_user(user_id)
        if user:
            meta = user.user_metadata or {}
            name = meta.get("full_name") or meta.get("name")
            info = ["Información del usuario:"]
            if name:
                info.append(f"- Nombre: {name}")
            if user.email:
                info.append(f"- Correo: {user.email}")
            if len(info) > 1:
                parts.append("\n".join(info))

        q = (
            self.client.table("conversations")
            .select("id,title,created_at,recent:messages(role,content,created_at)")
            .eq("user_id", user_id)
            .order("updated_at", desc=True)
            .order("created_at", desc=True, foreign_table="recent")
            .limit(messages_per_conversation, foreign_table="recent")
            .limit(max_conversations * 4)
        )
        if system_key:
            q = q.eq("coach_key", system_key)
        try:
            res = await q.execute()
        except Exception as e:  # noqa: BLE001
            print(f"[Database] No se pudo leer el historial: {e}")
            return "\n".join(parts)

        convs = [c for c in (res.data or []) if c.get("recent")][:max_conversations]
        if convs:
            parts.append("\nHistorial de conversaciones anteriores del usuario:")
            for conv in convs:
                title = conv.get("title") or f"Conversación del {str(conv.get('created_at', ''))[:10]}"
                parts.append(f"\n--- {title} ---")
                for msg in reversed(conv["recent"]):
                    who = "Usuario" if msg["role"] == "user" else "Asistente"
                    parts.append(f"{who}: {msg['content'][:200]}")
        return "\n".join(parts)

    # ==================== ALTHEA (modo guided) ====================

    async def save_althea_session(
        self,
        user_id: Optional[str],
        session_id: Optional[str],
        sesion_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Guarda el reporte final de una sesión de Althea (herramienta guardar_sesion_json)."""
        if not self.client:
            return {"saved": False, "reason": "no_connection"}
        sesion = sesion_data.get("sesion") or {}
        resultados = sesion_data.get("resultados") or {}
        diagnostico = sesion.get("diagnostico") or {}
        res = await self.client.table("althea_sessions").insert({
            "user_id": user_id,
            "session_id": session_id,
            "competencia": str(sesion.get("competencia") or "")[:255],
            "subtema": str(sesion.get("subtema") or "")[:255],
            "diagnostico_nivel": str(diagnostico.get("nivel") or "")[:50],
            "diagnostico_promedio": _to_float(diagnostico.get("promedio")),
            "estado": str(resultados.get("estado") or "Finalizado")[:100],
            "porcentaje_examen": int(_to_float(resultados.get("porcentaje_examen"))),
            "correo_enviado": bool(resultados.get("correo_enviado", False)),
            "consentimiento": bool(sesion_data.get("consentimiento", False)),
            "sesion_data": sesion_data,
        }).execute()
        row = res.data[0] if res.data else {}
        return {"saved": bool(row), "id": row.get("id"), "created_at": row.get("created_at")}

    async def get_last_althea_session(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Último reporte de Althea del usuario (para que retome donde se quedó)."""
        if not self.client:
            return None
        try:
            res = await (
                self.client.table("althea_sessions")
                .select("competencia,subtema,diagnostico_nivel,porcentaje_examen,estado,created_at")
                .eq("user_id", user_id)
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            return res.data[0] if res.data else None
        except Exception as e:  # noqa: BLE001
            print(f"[Database] No se pudo leer althea_sessions: {e}")
            return None

    # ==================== APP CONFIG ====================

    async def get_app_config(self) -> Dict[str, str]:
        """Tabla opcional app_config {key: value}; si no existe, dict vacío."""
        if not self.client:
            return {}
        try:
            res = await self.client.table("app_config").select("key,value").execute()
            return {r["key"]: r["value"] for r in res.data or []}
        except Exception:  # noqa: BLE001
            return {}


# Instancia global
db = Database()
