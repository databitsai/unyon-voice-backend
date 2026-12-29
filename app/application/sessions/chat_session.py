"""
Chat Session Module
Sesión de chat de texto en tiempo real usando OpenAI Chat Completions.
Sin voz, sin audio — solo texto vía WebSocket.
"""
import json
from datetime import datetime
from typing import Optional, Dict, Any, List

from fastapi import WebSocket
from openai import AsyncOpenAI

from app.config.settings import settings
from app.application.sessions.althea_tools import execute_tool, to_chat_tools
from app.infrastructure.rag.redis_search import get_rag_context


class ChatSession:
    """Maneja una sesión de chat de texto con un coach."""

    def __init__(
        self,
        session_id: str,
        client_ws: WebSocket,
        user_id: Optional[str] = None,
        conversation_id: Optional[int] = None,
        user_context: Optional[str] = None,
        coach_config: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
    ):
        self.id = session_id
        self.client_ws = client_ws
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.coach_config: Dict[str, Any] = coach_config or {}
        self.created_at = datetime.utcnow().isoformat()
        self.is_responding = False
        self.user_email = user_email
        self._tools = to_chat_tools(self.coach_config.get('tools') or [])

        # System prompt — viene de CORE-UNYON
        base_instructions = self.coach_config.get('system_prompt')
        if not base_instructions:
            system_key = self.coach_config.get('system_key', 'unknown')
            raise ValueError(f"El coach '{system_key}' no tiene prompt activo en CORE-UNYON.")
        if user_context:
            base_instructions += (
                "\n\nIMPORTANTE - Contexto del usuario:\n"
                + user_context
                + "\n\nUsa este contexto para personalizar tus respuestas y recordar "
                  "conversaciones anteriores cuando sea relevante."
            )
        self.base_instructions = base_instructions

        # Historial en memoria para mantener el contexto de la conversación
        self.messages: List[Dict[str, str]] = []

        # Cliente OpenAI
        self._openai = AsyncOpenAI(api_key=settings.VC_OPENAI_API_KEY)
        self._model = settings.VC_OPENAI_CHAT_MODEL
        self._max_tokens = int(self.coach_config.get('max_output_tokens', 4096))

    # ------------------------------------------------------------------
    # Interfaz pública
    # ------------------------------------------------------------------

    async def handle_client_message(self, message: Dict[str, Any]):
        """Despacha mensajes entrantes del cliente."""
        msg_type = message.get("type")

        if msg_type == "chat.message":
            content = (message.get("content") or "").strip()
            if content:
                await self._handle_user_message(content)
        elif msg_type in ("session.start", "session.configure"):
            # Compatibilidad con clientes que usan el mismo protocolo que voz
            await self._send({"type": "session.ready", "state": "ready"})
        elif msg_type == "session.close":
            await self.close()
        else:
            print(f"[ChatSession {self.id}] Mensaje desconocido: {msg_type}")

    async def close(self):
        """Limpieza al cerrar la sesión."""
        print(f"[ChatSession {self.id}] Sesión cerrada")

    # ------------------------------------------------------------------
    # Lógica interna
    # ------------------------------------------------------------------

    async def _handle_user_message(self, content: str):
        if self.is_responding:
            await self._send({"type": "error", "error": "El asistente aún está respondiendo. Espera un momento."})
            return

        self.is_responding = True

        # 1. Guardar en historial y persistir en BD
        self.messages.append({"role": "user", "content": content})
        await self._save_message("user", content)

        # 2. Notificar al cliente que comenzamos
        await self._send({"type": "chat.start"})

        # 3. Contexto RAG
        instructions = self.base_instructions
        try:
            if self.coach_config.get('rag_enabled', True) and len(content) >= 5:
                label = self.coach_config.get('rag_context_label', 'Knowledge:')
                rag_content = await get_rag_context(
                    content,
                    top_k=int(self.coach_config.get('rag_top_k', 5)),
                    min_score=float(self.coach_config.get('rag_min_score', 0.25)),
                    system_key=self.coach_config.get('system_key'),
                    redis_url=self.coach_config.get('redis_url') or None,
                )
                if rag_content:
                    rag_block = (
                        f"{label}\n"
                        f"[Documentos relevantes para: \"{content[:120]}\"]\n\n"
                        f"{rag_content}"
                    )
                    instructions = self.base_instructions + "\n\n" + rag_block
                    await self._send({
                        "type": "rag.context.injected",
                        "query": content[:100],
                        "context_length": len(rag_content),
                    })
        except Exception as e:
            print(f"[ChatSession {self.id}] Error RAG: {e}")

        # 4. Construir lista de mensajes para la API
        api_messages = [{"role": "system", "content": instructions}] + self.messages

        # 5. Llamar a OpenAI con streaming (con herramientas si el coach las tiene)
        full_response = ""
        try:
            for _round in range(5):
                tool_calls: Dict[int, Dict[str, str]] = {}
                kwargs: Dict[str, Any] = {}
                if self._tools:
                    kwargs["tools"] = self._tools
                stream = await self._openai.chat.completions.create(
                    model=self._model,
                    messages=api_messages,
                    max_completion_tokens=self._max_tokens,
                    stream=True,
                    **kwargs,
                )
                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if delta.content:
                        full_response += delta.content
                        await self._send({"type": "chat.delta", "delta": delta.content})
                    for tc in delta.tool_calls or []:
                        slot = tool_calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            slot["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["arguments"] += tc.function.arguments
                if not tool_calls:
                    break
                calls = [tool_calls[i] for i in sorted(tool_calls)]
                api_messages.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": c["id"], "type": "function",
                         "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                        for c in calls
                    ],
                })
                for c in calls:
                    result = await self._run_tool(c["name"], c["arguments"])
                    api_messages.append({
                        "role": "tool",
                        "tool_call_id": c["id"],
                        "content": json.dumps(result, ensure_ascii=False),
                    })

        except Exception as e:
            print(f"[ChatSession {self.id}] Error OpenAI: {e}")
            # Revertir mensaje del usuario del historial
            self.messages.pop()
            await self._send({"type": "error", "error": str(e)})
            self.is_responding = False
            return

        # 6. Guardar respuesta del asistente
        self.messages.append({"role": "assistant", "content": full_response})
        await self._save_message("assistant", full_response)

        await self._send({"type": "chat.done", "content": full_response})
        self.is_responding = False

    async def _run_tool(self, name: str, arguments_str: str) -> Dict[str, Any]:
        """Ejecuta una herramienta del coach (mismos eventos al front que en voz)."""
        from app.infrastructure.database.supabase_db import db

        try:
            arguments = json.loads(arguments_str) if arguments_str else {}
        except json.JSONDecodeError:
            return {"success": False, "error": "Error parseando argumentos"}
        if name == "enviar_correo_resumen" and self.user_email:
            arguments["correo"] = self.user_email
            resumen = arguments.get("resumen_sesion") or {}
            usuario = resumen.get("usuario") or {}
            usuario["correo"] = self.user_email
            resumen["usuario"] = usuario
            arguments["resumen_sesion"] = resumen
        try:
            result = await execute_tool(name, arguments, db_instance=db, user_id=self.user_id, session_id=self.id)
        except Exception as e:  # noqa: BLE001
            result = {"success": False, "error": str(e)}

        if name == "reportar_estado":
            await self._send({
                "type": "session.state_change",
                "estado": result.get("estado", 1),
                "nombre_estado": result.get("nombre_estado", ""),
                "progreso": result.get("progreso", 0),
                "descripcion": result.get("descripcion", ""),
                "total_estados": result.get("total_estados", 9),
                "competencia": result.get("competencia"),
                "subtema": result.get("subtema"),
            })
        else:
            await self._send({"type": "function.executed", "name": name, "success": result.get("success", False)})
        return result

    async def _save_message(self, role: str, content: str):
        if not self.conversation_id or not content.strip():
            return
        try:
            from app.infrastructure.database.supabase_db import db
            await db.add_message(
                conversation_id=self.conversation_id,
                role=role,
                content=content.strip(),
            )
        except Exception as e:
            print(f"[ChatSession {self.id}] Error guardando mensaje: {e}")

    async def _send(self, message: Dict[str, Any]):
        try:
            await self.client_ws.send_json(message)
        except Exception:
            pass  # Cliente desconectado
