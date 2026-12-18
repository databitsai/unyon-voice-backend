import asyncpg
import json
from typing import Optional, List, Dict, Any
from contextlib import asynccontextmanager

from app.config.settings import settings


class Database:
    """Gestiona la conexión a PostgreSQL (Supabase) via asyncpg"""
    
    def __init__(self):
        self.pool: Optional[asyncpg.Pool] = None
    
    async def connect(self):
        """Crea el pool de conexiones"""
        if self.pool:
            return
        
        # Una sola BD (Supabase de usuarios). Secret Manager: VC_DATABASE_URL
        database_url = settings.VC_DATABASE_URL
        if not database_url:
            raise Exception("[Database] Falta VC_DATABASE_URL")

        print("[Database] Conectando a la base de datos...")
        
        try:
            self.pool = await asyncpg.create_pool(
                database_url,
                min_size=2,
                max_size=10,
                command_timeout=60,
                statement_cache_size=0  # Para pgbouncer
            )
            print("[Database] Pool de conexiones creado")
        except Exception as e:
            print(f"[Database] ERROR conectando: {e}")
            self.pool = None
    
    async def close(self):
        """Cierra el pool de conexiones"""
        if self.pool:
            await self.pool.close()
            self.pool = None
            print("[Database] Pool de conexiones cerrado")
    
    @asynccontextmanager
    async def acquire(self):
        """Context manager para obtener una conexión"""
        if not self.pool:
            raise Exception("No hay conexión a la base de datos")
        async with self.pool.acquire() as conn:
            yield conn
    
    def is_connected(self) -> bool:
        """Verifica si hay conexión activa"""
        return self.pool is not None

    # ==================== USUARIOS ====================
    
    async def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Obtiene un usuario por ID (UUID de auth.users de Supabase)"""
        if not self.pool:
            return None
        try:
            async with self.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT
                        id,
                        email,
                        created_at,
                        COALESCE(
                            raw_user_meta_data->>'full_name',
                            raw_user_meta_data->>'name'
                        ) AS display_name
                    FROM auth.users
                    WHERE id = $1
                    """,
                    user_id
                )
                return dict(row) if row else None
        except Exception as e:
            print(f"[Database] Error obteniendo usuario: {e}")
            return None

    # ==================== CONVERSACIONES ====================
    
    async def create_conversation(
        self, 
        user_id: str, 
        session_id: str, 
        title: Optional[str] = None,
        coach_key: Optional[str] = None
    ) -> Dict[str, Any]:
        """Crea una nueva conversación"""
        if not self.pool:
            return {}
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO conversations (user_id, session_id, title, coach_key)
                VALUES ($1, $2, $3, $4)
                RETURNING id, user_id, session_id, title, coach_key, created_at, updated_at
                """,
                user_id, session_id, title,
                coach_key  # system_key del coach (normas_policiales, soft_skills…)
            )
            return dict(row) if row else {}
    
    async def get_conversation_by_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Obtiene una conversación por session_id"""
        if not self.pool:
            return None
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM conversations WHERE session_id = $1",
                session_id
            )
            return dict(row) if row else None
    
    async def get_conversation_by_id(self, conversation_id: int) -> Optional[Dict[str, Any]]:
        """Obtiene una conversación por ID"""
        if not self.pool:
            return None
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM conversations WHERE id = $1",
                conversation_id
            )
            return dict(row) if row else None
    
    async def get_user_conversations(
        self, 
        user_id: str, 
        limit: int = 20, 
        offset: int = 0,
        system_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Conversaciones del usuario (opcionalmente de un solo coach) con el último mensaje"""
        if not self.pool:
            return []
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT 
                    c.id,
                    c.user_id,
                    c.session_id,
                    c.title,
                    c.coach_key,
                    c.created_at,
                    c.updated_at,
                    (
                        SELECT content 
                        FROM messages 
                        WHERE conversation_id = c.id 
                        ORDER BY created_at DESC 
                        LIMIT 1
                    ) as last_message,
                    (
                        SELECT COUNT(*) 
                        FROM messages 
                        WHERE conversation_id = c.id
                    ) as message_count
                FROM conversations c
                WHERE c.user_id = $1
                  AND ($4::text IS NULL OR c.coach_key = $4)
                ORDER BY c.updated_at DESC
                LIMIT $2 OFFSET $3
                """,
                user_id, limit, offset, system_key
            )
            return [dict(row) for row in rows]
    
    async def update_conversation_title(
        self, 
        conversation_id: int, 
        title: str
    ) -> bool:
        """Actualiza el título de una conversación"""
        if not self.pool:
            return False
        async with self.acquire() as conn:
            result = await conn.execute(
                "UPDATE conversations SET title = $1, updated_at = CURRENT_TIMESTAMP WHERE id = $2",
                title, conversation_id
            )
            return result == "UPDATE 1"
    
    async def touch_conversation(self, conversation_id: int):
        """Actualiza updated_at de una conversación"""
        if not self.pool:
            return
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = $1",
                conversation_id
            )

    # ==================== MENSAJES ====================
    
    async def add_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        audio_duration_ms: Optional[int] = None
    ) -> Dict[str, Any]:
        """Agrega un mensaje a una conversación"""
        if not self.pool:
            return {}
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO messages (conversation_id, role, content, audio_duration_ms)
                VALUES ($1, $2, $3, $4)
                RETURNING id, conversation_id, role, content, audio_duration_ms, created_at
                """,
                conversation_id, role, content, audio_duration_ms
            )
            await conn.execute(
                "UPDATE conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = $1",
                conversation_id
            )
            return dict(row) if row else {}
    
    async def get_conversation_messages(
        self,
        conversation_id: int,
        limit: int = 50,
        offset: int = 0
    ) -> List[Dict[str, Any]]:
        """Obtiene los mensajes de una conversación"""
        if not self.pool:
            return []
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, conversation_id, role, content, audio_duration_ms, created_at
                FROM messages
                WHERE conversation_id = $1
                ORDER BY created_at ASC
                LIMIT $2 OFFSET $3
                """,
                conversation_id, limit, offset
            )
            return [dict(row) for row in rows]
    
    async def get_recent_messages_for_context(
        self,
        conversation_id: int,
        limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Obtiene los mensajes más recientes para contexto del agente"""
        if not self.pool:
            return []
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT role, content
                FROM messages
                WHERE conversation_id = $1
                ORDER BY created_at DESC
                LIMIT $2
                """,
                conversation_id, limit
            )
            return [dict(row) for row in reversed(rows)]
    
    async def get_user_email(self, user_id: str) -> Optional[str]:
        """Correo de la cuenta (auth.users)."""
        if not self.pool:
            return None
        try:
            async with self.acquire() as conn:
                return await conn.fetchval("SELECT email FROM auth.users WHERE id = $1::uuid", user_id)
        except Exception as e:  # noqa: BLE001
            print(f"[Database] No se pudo leer el correo del usuario: {e}")
            return None

    async def get_user_context_summary(
        self,
        user_id: str,
        max_conversations: int = 3,
        messages_per_conversation: int = 5,
        system_key: Optional[str] = None,
    ) -> str:
        """Genera un resumen del contexto histórico del usuario incluyendo nombre y correo"""
        if not self.pool:
            return ""
        async with self.acquire() as conn:
            context_parts = []

            # 1. Datos personales del usuario desde auth.users
            try:
                user_row = await conn.fetchrow(
                    """
                    SELECT
                        email,
                        COALESCE(
                            raw_user_meta_data->>'full_name',
                            raw_user_meta_data->>'name'
                        ) AS display_name
                    FROM auth.users
                    WHERE id = $1
                    """,
                    user_id
                )
                if user_row:
                    user_info = ["Información del usuario:"]
                    if user_row['display_name']:
                        user_info.append(f"- Nombre: {user_row['display_name']}")
                    if user_row['email']:
                        user_info.append(f"- Correo: {user_row['email']}")
                    if len(user_info) > 1:
                        context_parts.append("\n".join(user_info))
            except Exception as e:
                print(f"[Database] No se pudo obtener datos de auth.users: {e}")

            # 2. Historial de conversaciones anteriores
            conversations = await conn.fetch(
                """
                SELECT id, title, created_at
                FROM conversations
                WHERE user_id = $1
                  AND ($3::text IS NULL OR coach_key = $3)
                  AND EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = conversations.id)
                ORDER BY updated_at DESC
                LIMIT $2
                """,
                user_id, max_conversations, system_key
            )

            if conversations:
                context_parts.append("\nHistorial de conversaciones anteriores del usuario:")
                for conv in conversations:
                    messages = await conn.fetch(
                        """
                        SELECT role, content
                        FROM messages
                        WHERE conversation_id = $1
                        ORDER BY created_at DESC
                        LIMIT $2
                        """,
                        conv['id'], messages_per_conversation
                    )
                    if messages:
                        conv_title = conv['title'] or f"Conversación del {conv['created_at'].strftime('%d/%m/%Y')}"
                        context_parts.append(f"\n--- {conv_title} ---")
                        for msg in reversed(messages):
                            role_name = "Usuario" if msg['role'] == 'user' else "Asistente"
                            context_parts.append(f"{role_name}: {msg['content'][:200]}")

            return "\n".join(context_parts)


    # ==================== ALTHEA (modo guided) ====================

    async def save_althea_session(
        self,
        user_id: Optional[str],
        session_id: Optional[str],
        sesion_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Guarda el reporte final de una sesión de Althea (herramienta guardar_sesion_json)."""
        if not self.pool:
            return {"saved": False, "reason": "no_connection"}
        sesion = sesion_data.get("sesion") or {}
        resultados = sesion_data.get("resultados") or {}
        diagnostico = sesion.get("diagnostico") or {}
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO public.althea_sessions (
                    user_id, session_id, competencia, subtema,
                    diagnostico_nivel, diagnostico_promedio,
                    estado, porcentaje_examen, correo_enviado, consentimiento, sesion_data
                )
                VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::jsonb)
                RETURNING id, created_at
                """,
                user_id,
                session_id,
                str(sesion.get("competencia") or "")[:255],
                str(sesion.get("subtema") or "")[:255],
                str(diagnostico.get("nivel") or "")[:50],
                _to_float(diagnostico.get("promedio")),
                str(resultados.get("estado") or "Finalizado")[:100],
                int(_to_float(resultados.get("porcentaje_examen")) or 0),
                bool(resultados.get("correo_enviado", False)),
                bool(sesion_data.get("consentimiento", False)),
                json.dumps(sesion_data, ensure_ascii=False),
            )
            return {"saved": True, "id": row["id"], "created_at": row["created_at"].isoformat()}

    async def get_last_althea_session(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Último reporte de Althea del usuario (para que retome donde se quedó)."""
        if not self.pool:
            return None
        try:
            async with self.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT competencia, subtema, diagnostico_nivel, porcentaje_examen, estado, created_at
                    FROM public.althea_sessions
                    WHERE user_id = $1::uuid
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    user_id,
                )
                return dict(row) if row else None
        except Exception as e:  # noqa: BLE001
            print(f"[Database] No se pudo leer althea_sessions: {e}")
            return None

    # ==================== APP CONFIG ====================

    async def get_app_config(self) -> Dict[str, str]:
        """
        Devuelve todos los registros de app_config como dict {key: value}.
        Si no hay conexión o la tabla no existe retorna dict vacío.
        """
        if not self.pool:
            return {}
        try:
            async with self.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT key, value FROM public.app_config"
                )
                return {row['key']: row['value'] for row in rows}
        except Exception as e:
            print(f"[Database] Error obteniendo app_config: {e}")
            return {}



def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# Instancia global
db = Database()
