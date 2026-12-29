import copy
import json
import asyncio
import base64
import struct
import re
import unicodedata
from enum import Enum
from datetime import datetime
from typing import Optional, Dict, Any
from fastapi import WebSocket
import websockets

# Módulo de búsqueda vectorial en Redis
from app.config.settings import settings
from app.infrastructure.rag.redis_search import get_rag_context


def get_openai_realtime_url():
    """Construye la URL de OpenAI Realtime con el modelo configurado"""
    model = settings.VC_OPENAI_REALTIME_MODEL
    if not model:
        raise ValueError("VC_OPENAI_REALTIME_MODEL no configurada")
    return f"wss://api.openai.com/v1/realtime?model={model}"


# Herramienta sin efecto: le da al modelo una forma de callarse cuando lo que oyó no era para él
# (patrón recomendado por OpenAI para TV, ruido y pláticas ajenas).
WAIT_TOOL_NAME = "wait_for_user"
WAIT_TOOL = {
    "type": "function",
    "name": WAIT_TOOL_NAME,
    "description": (
        "Call this when the latest audio does not need a spoken response, such as silence, background noise, "
        "hold music, TV audio, side conversation, or speech not addressed to the assistant. "
        "This tool helps end the turn without a spoken reply."
    ),
    "parameters": {"type": "object", "properties": {}, "required": []},
}
WAIT_INSTRUCTIONS = """

## Silencio y ruido de fondo
Si el último audio es silencio, ruido, música, televisión, una plática ajena o alguien que no te habla a ti, llama a `wait_for_user` y no digas nada, ni antes ni después.
No digas "aquí estoy", "guardo silencio" ni "avísame cuando estés listo".
Úsala solo cuando no te están hablando a ti. Si el usuario sí te habla pero no le entendiste, pídele que lo repita."""


def _transcription_config(model: str) -> Dict[str, Any]:
    # Los modelos nuevos usan `languages` (lista); los anteriores, `language`.
    if model in ("gpt-transcribe", "gpt-live-transcribe"):
        return {"model": model, "languages": ["es"]}
    return {"model": model, "language": "es"}


class SessionState(Enum):
    """Estados posibles de una sesión de voz"""
    CREATED = "created"
    CONNECTING = "connecting"
    READY = "ready"
    LISTENING = "listening"
    PROCESSING = "processing"
    RESPONDING = "responding"
    INTERRUPTED = "interrupted"
    CLOSED = "closed"
    ERROR = "error"


class VoiceSession:
    """Maneja una sesión individual de voz en tiempo real con OpenAI"""

    DEFAULT_BLOCKED_TRANSCRIPT_PHRASES = {
        "subtitulos realizados por la comunidad de amara org",
        "un saludo y hasta la proxima",
        "gracias por ver el video",
        "hay menores",
    }
    
    def __init__(
        self, 
        session_id: str, 
        client_ws: WebSocket,
        user_id: Optional[str] = None,  # UUID de auth.users de Supabase
        conversation_id: Optional[int] = None,
        user_context: Optional[str] = None,
        coach_config: Optional[Dict[str, Any]] = None,  # app/application/coach_config.py
        user_email: Optional[str] = None,
    ):
        self.id = session_id
        self.client_ws = client_ws
        self.openai_ws: Optional[websockets.WebSocketClientProtocol] = None
        self.state = SessionState.CREATED
        self.created_at = datetime.utcnow().isoformat()

        # Datos del usuario para persistencia
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.user_context = user_context
        self.user_email = user_email

        # Herramientas (coaches en modo guided, p. ej. Althea)
        self.current_function_arguments = ""
        self._needs_followup_response = False

        # Config del coach (comportamiento en app/core/coaches.py + prompt de CORE-UNYON)
        self.coach_config: Dict[str, Any] = coach_config or {}

        # Control de interrupción
        self.is_user_speaking = False
        self.is_model_responding = False
        self.current_response_id: Optional[str] = None
        self.is_greeting = False  # Bloquea interrupciones durante presentación
        
        # 🔊 Control de audio para fade-in/fade-out (evitar clicks)
        self.is_first_audio_chunk = True
        self.last_audio_chunk_data = None  # Buffer para aplicar fade-out

        # Lo último que se oyó, sin mostrar ni guardar hasta saber si era para el coach
        self._pending_user: Optional[Dict[str, Any]] = None
        self._save_tasks: set[asyncio.Task] = set()
        self._save_lock = asyncio.Lock()

        # Si OpenAI rechaza la configuración, se reintenta una vez con la básica
        self._config_accepted = False
        self._config_retried = False

        # Buffers para guardar transcripciones completas
        self.current_user_transcript: Optional[str] = None
        self.current_assistant_transcript: Optional[str] = None

        # Flag para saber si en el turno actual se inyectó RAG
        # (evita session.update innecesario al resetear instrucciones)
        self._rag_injected: bool = False

        # Task para escuchar mensajes de OpenAI
        self.openai_listener_task: Optional[asyncio.Task] = None
        self.idle_disconnect_task: Optional[asyncio.Task] = None
        self.pending_response_task: Optional[asyncio.Task] = None  # Fallback timer

        # Control de inactividad para no mantener el socket remoto abierto siempre
        self.idle_timeout_seconds = int(
            self.coach_config.get('idle_timeout_seconds')
            or settings.VC_OPENAI_IDLE_TIMEOUT_SECONDS
        )
        self.greeting_sent = False

        # === Prompt del coach (CORE-UNYON) ===
        base_instructions = self.coach_config.get('system_prompt')
        if not base_instructions:
            system_key = self.coach_config.get('system_key', 'unknown')
            raise ValueError(f"El coach '{system_key}' no tiene prompt activo en CORE-UNYON.")

        if user_context:
            full_instructions = f"""{base_instructions}

IMPORTANTE - Contexto del usuario:
{user_context}

Usa este contexto para personalizar tus respuestas y recordar conversaciones anteriores cuando sea relevante."""
        else:
            full_instructions = base_instructions

        full_instructions += WAIT_INSTRUCTIONS

        # Guardar instrucciones base para poder actualizar dinámicamente con RAG
        self.base_instructions = full_instructions

        # Configuración de sesión (GA schema)
        self.session_config = {
            "type": "realtime",
            "instructions": full_instructions,
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "transcription": _transcription_config(settings.VC_OPENAI_TRANSCRIPTION_MODEL),
                    "turn_detection": {
                        "type": "server_vad",
                        "threshold": self.coach_config.get('vad_threshold', 0.9),
                        "prefix_padding_ms": self.coach_config.get('vad_prefix_padding_ms', 300),
                        "silence_duration_ms": self.coach_config.get('vad_silence_duration_ms', 500),
                        "create_response": False
                    }
                },
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "voice": self.coach_config.get('voice', 'shimmer')
                }
            },
            "max_output_tokens": self.coach_config.get('max_output_tokens', 4096)
        }
        if settings.VC_OPENAI_NOISE_REDUCTION:
            self.session_config["audio"]["input"]["noise_reduction"] = {"type": settings.VC_OPENAI_NOISE_REDUCTION}
        if settings.VC_OPENAI_REALTIME_EFFORT:
            self.session_config["reasoning"] = {"effort": settings.VC_OPENAI_REALTIME_EFFORT}
        self._coach_tools = list(self.coach_config.get('tools') or [])
        self.session_config["tools"] = [*self._coach_tools, WAIT_TOOL]
        self.session_config["tool_choice"] = "auto"

    @staticmethod
    def _normalize_transcript(text: str) -> str:
        """Normaliza texto para matching tolerante (acentos, puntuación y mayúsculas)."""
        normalized = unicodedata.normalize("NFKD", text or "")
        normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
        normalized = normalized.lower()
        normalized = re.sub(r"[^a-z0-9\s]", " ", normalized)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        return normalized

    @classmethod
    def _get_blocked_transcript_phrases(cls) -> set[str]:
        """Obtiene lista de frases bloqueadas, combinando defaults + variable de entorno."""
        blocked = set(cls.DEFAULT_BLOCKED_TRANSCRIPT_PHRASES)

        # CSV opcional para agregar frases sin tocar código
        # Ejemplo: BLOCKED_TRANSCRIPTS="hola mundo,frase 2"
        raw = settings.VC_BLOCKED_TRANSCRIPTS
        if raw.strip():
            for phrase in raw.split(","):
                normalized = cls._normalize_transcript(phrase)
                if normalized:
                    blocked.add(normalized)

        return blocked

    @classmethod
    def is_blocked_transcript(cls, transcript: str) -> bool:
        """Bloquea frases alucinadas típicas en silencios largos."""
        normalized = cls._normalize_transcript(transcript)
        if not normalized:
            return False

        blocked_phrases = cls._get_blocked_transcript_phrases()

        return any(phrase in normalized for phrase in blocked_phrases)

    @classmethod
    def is_valid_transcript(cls, transcript: str) -> bool:
        """
        Valida que la transcripción sea real y no ruido/alucinación de Whisper.
        Rechaza transcripciones muy cortas, solo puntuación o palabras inválidas.
        """
        if not transcript or not transcript.strip():
            return False
        
        cleaned = transcript.strip()

        # Respuestas cortas reales
        if cls._normalize_transcript(cleaned) in {"si", "no", "ok", "ya", "va"}:
            return True

        # Rechazar si es muy corto (menos de 3 caracteres)
        if len(cleaned) < 3:
            return False
        
        # Rechazar si solo contiene puntuación/números
        if not any(c.isalpha() for c in cleaned):
            return False
        
        # Rechazar palabras de ruido/alucinaciones comunes de Whisper
        noise_words = {'um', 'uh', 'ah', 'eh', 'oh', 'hmm', 'huh', 'ahem', 'shh'}
        if cleaned.lower() in noise_words:
            return False

        # Rechazar frases alucinadas típicas en videos/subtítulos
        if cls.is_blocked_transcript(cleaned):
            return False
        
        return True

    def refresh_idle_timeout(self):
        """Reinicia el contador de inactividad para pausar OpenAI cuando no hay interacción."""
        if self.idle_timeout_seconds <= 0:
            return

        current_task = asyncio.current_task()
        if self.idle_disconnect_task and self.idle_disconnect_task is not current_task:
            self.idle_disconnect_task.cancel()

        self.idle_disconnect_task = asyncio.create_task(self._idle_disconnect_after_timeout())

    async def _idle_disconnect_after_timeout(self):
        """Cierra conexión OpenAI tras un periodo de inactividad."""
        try:
            await asyncio.sleep(self.idle_timeout_seconds)

            if self.is_user_speaking or self.is_model_responding:
                self.refresh_idle_timeout()
                return

            if self.is_connected_to_openai() and self.state != SessionState.CLOSED:
                print(f"[Session {self.id}] Inactividad detectada. Pausando conexión OpenAI.")
                await self.close_openai_connection(reason="idle_timeout")
                await self.send_to_client({
                    "type": "session.idle",
                    "message": "Conexión OpenAI pausada por inactividad. Se reconecta automáticamente al detectar audio."
                })
        except asyncio.CancelledError:
            pass

    async def close_openai_connection(self, reason: str = "manual"):
        """Cierra solo la conexión con OpenAI, manteniendo el WebSocket del cliente activo."""
        if self.openai_listener_task:
            self.openai_listener_task.cancel()
            try:
                await self.openai_listener_task
            except asyncio.CancelledError:
                pass
            self.openai_listener_task = None

        if self.openai_ws:
            try:
                await self.openai_ws.close()
            except Exception as e:
                print(f"[Session {self.id}] Error cerrando OpenAI ({reason}): {e}")
            finally:
                self.openai_ws = None

        self.is_model_responding = False
        if self.state != SessionState.CLOSED:
            self.state = SessionState.READY

    def _apply_audio_fade(self, audio_b64: str, fade_in: bool = False, fade_out: bool = False) -> str:
        """
        🔊 Aplica fade-in y/o fade-out al audio PCM16 para evitar clicks
        Audio: base64 encoded PCM16 24kHz mono
        """
        try:
            # Decodificar base64 a bytes
            audio_bytes = base64.b64decode(audio_b64)
            
            # Convertir a array de int16
            num_samples = len(audio_bytes) // 2
            samples = list(struct.unpack(f'<{num_samples}h', audio_bytes))
            
            # Fade length: ~15ms at 24kHz = 360 samples (más largo para eliminar clicks)
            fade_length = min(360, num_samples // 2)
            
            if fade_in:
                for i in range(fade_length):
                    # Curva suave (ease-in)
                    factor = (i / fade_length) ** 2
                    samples[i] = int(samples[i] * factor)
            
            if fade_out:
                for i in range(fade_length):
                    # Curva suave (ease-out)
                    factor = (i / fade_length) ** 2
                    samples[num_samples - 1 - i] = int(samples[num_samples - 1 - i] * factor)
            
            # Convertir de vuelta a bytes y base64
            processed_bytes = struct.pack(f'<{num_samples}h', *samples)
            return base64.b64encode(processed_bytes).decode('utf-8')
            
        except Exception as e:
            print(f"[Session {self.id}] Error procesando audio fade: {e}")
            return audio_b64  # Retornar original si falla
    
    async def connect_to_openai(self):
        """Conecta a OpenAI Realtime API"""
        api_key = settings.VC_OPENAI_API_KEY
        if not api_key:
            raise ValueError("VC_OPENAI_API_KEY no configurada")
        
        self.state = SessionState.CONNECTING
        await self.send_to_client({"type": "session.state", "state": self.state.value})
        
        headers = [
            ("Authorization", f"Bearer {api_key}")
        ]
        
        try:
            realtime_url = get_openai_realtime_url()
            self.openai_ws = await websockets.connect(
                realtime_url,
                additional_headers=headers
            )
            
            # Configurar sesión
            await self.configure_session()
            
            # Iniciar listener de mensajes de OpenAI
            self.openai_listener_task = asyncio.create_task(self.listen_openai_messages())
            self.refresh_idle_timeout()
            
        except Exception as e:
            print(f"[Session {self.id}] Error conectando a OpenAI: {e}")
            self.state = SessionState.ERROR
            await self.send_to_client({"type": "error", "error": str(e)})
            raise
    
    async def configure_session(self):
        """Configura la sesión con OpenAI"""
        await self.send_to_openai({
            "type": "session.update",
            "session": self.session_config
        })
    
    def _basic_session_config(self) -> Dict[str, Any]:
        """Configuración sin los ajustes opcionales, por si OpenAI rechaza alguno."""
        config = copy.deepcopy(self.session_config)
        config.pop("reasoning", None)
        config["audio"]["input"].pop("noise_reduction", None)
        config["audio"]["input"]["transcription"] = _transcription_config("gpt-4o-transcribe")
        return config

    async def _release_user_transcript(self) -> None:
        """Muestra y guarda lo que dijo el usuario, ya que se sabe que era para el coach."""
        pending, self._pending_user = self._pending_user, None
        if pending:
            self._save_in_background("user", pending["transcript"])
            await self.send_to_client({"type": "user.transcript", **pending})

    async def _discard_user_transcript(self, item_id: Optional[str]) -> None:
        """Quita el turno de la pantalla (un texto vacío lo descarta en el front) y no lo guarda."""
        self._pending_user = None
        await self.send_to_client({"type": "user.transcript", "transcript": "", "item_id": item_id})

    def _save_in_background(self, role: str, content: str) -> None:
        """Guarda sin frenar la conversación; el candado conserva el orden de los mensajes."""
        async def save():
            async with self._save_lock:
                await self.save_message_to_db(role, content)

        task = asyncio.create_task(save())
        self._save_tasks.add(task)
        task.add_done_callback(self._save_tasks.discard)

    async def handle_client_message(self, message: Dict[str, Any]):
        """Maneja mensajes del cliente"""
        msg_type = message.get("type")
        
        if msg_type == "session.start":
            # Iniciar conexión con OpenAI
            if not self.is_connected_to_openai():
                await self.connect_to_openai()
            else:
                self.refresh_idle_timeout()
            
        elif msg_type == "session.configure":
            # Actualizar configuración de sesión
            if config := message.get("config"):
                self.session_config.update(config)
                if self.is_connected_to_openai():
                    await self.configure_session()
                    
        elif msg_type == "audio.append":
            # Recibir audio del cliente y enviarlo a OpenAI
            audio = message.get("audio")
            if not audio:
                return

            # Durante el saludo no enviamos audio del micrófono para evitar que el
            # eco del speaker llene el buffer, active el VAD y cancele el saludo
            if self.is_greeting:
                return

            # Reconexión automática cuando hubo pausa por inactividad
            if not self.is_connected_to_openai() and self.state != SessionState.CLOSED:
                await self.connect_to_openai()

            if self.is_connected_to_openai():
                await self.send_to_openai({
                    "type": "input_audio_buffer.append",
                    "audio": audio
                })
                
        elif msg_type == "audio.commit":
            # Commit manual del buffer de audio
            if self.is_connected_to_openai():
                await self.send_to_openai({
                    "type": "input_audio_buffer.commit"
                })
                
        elif msg_type == "audio.clear":
            # Limpiar buffer de audio
            if self.is_connected_to_openai():
                await self.send_to_openai({
                    "type": "input_audio_buffer.clear"
                })
                
        elif msg_type == "response.cancel":
            # Cancelar respuesta actual
            await self.cancel_current_response()
            
        elif msg_type == "session.close":
            # Cerrar sesión
            await self.close()
            
        else:
            print(f"[Session {self.id}] Mensaje desconocido: {msg_type}")
    
    async def listen_openai_messages(self):
        """Escucha mensajes de OpenAI en un loop"""
        try:
            async for message in self.openai_ws:
                await self.handle_openai_message(message)
        except websockets.ConnectionClosed:
            if self.state != SessionState.CLOSED:
                await self.send_to_client({"type": "openai.disconnected"})
        except Exception as e:
            print(f"[Session {self.id}] Error en listener OpenAI: {e}")
    
    async def handle_openai_message(self, data: str):
        """Maneja mensajes de OpenAI"""
        try:
            event = json.loads(data)
            event_type = event.get("type")
            
            # ===== Eventos de Sesión =====
            if event_type == "session.created":
                await self.send_to_client({
                    "type": "openai.session.created",
                    "session": event.get("session")
                })
                
            elif event_type == "session.updated":
                self._config_accepted = True
                self.state = SessionState.READY
                self.refresh_idle_timeout()
                await self.send_to_client({
                    "type": "session.ready",
                    "state": self.state.value
                })
                
                # 🎙️ El coach se presenta automáticamente
                if not self.greeting_sent:
                    self.greeting_sent = await self.send_greeting()
            
            # ===== Eventos de Detección de Voz (VAD) =====
            elif event_type == "input_audio_buffer.speech_started":
                # ⚡ USUARIO COMENZÓ A HABLAR - INTERRUMPIR RESPUESTA
                if self.is_greeting:
                    # Durante el saludo, limpiar el buffer para que el commit posterior
                    # sea vacío y no cancele el saludo.
                    # ⚠️ NO enviar user.speech.started al cliente: el cliente llama
                    # stopAudioPlayback() al recibirlo, lo que corta el audio del saludo.
                    await self.send_to_openai({"type": "input_audio_buffer.clear"})
                    return
                # Durante el saludo no marcamos is_user_speaking para que el eco del
                # micrófono no corte el audio de bienvenida
                if not self.is_greeting:
                    self.is_user_speaking = True
                self.state = SessionState.LISTENING
                self.refresh_idle_timeout()
                
                # Si el modelo está respondiendo Y NO es el saludo inicial, interrumpir
                if self.is_model_responding and not self.is_greeting:
                    await self.interrupt_response()
                
                await self.send_to_client({
                    "type": "user.speech.started",
                    "state": self.state.value
                })
                
            elif event_type == "input_audio_buffer.speech_stopped":
                # Usuario dejó de hablar
                self.is_user_speaking = False
                self.state = SessionState.PROCESSING
                self.refresh_idle_timeout()

                # Fallback: si transcription.completed no llega en 4s, disparar response.create igual
                if self.pending_response_task and not self.pending_response_task.done():
                    self.pending_response_task.cancel()
                self.pending_response_task = asyncio.create_task(self._fallback_response_if_no_transcript(2.5))
                
                await self.send_to_client({
                    "type": "user.speech.stopped",
                    "state": self.state.value
                })
                
            elif event_type == "input_audio_buffer.committed":
                await self.send_to_client({"type": "audio.committed"})
                
            elif event_type == "input_audio_buffer.cleared":
                await self.send_to_client({"type": "audio.cleared"})
            
            # ===== Eventos de Transcripción del Usuario =====
            elif event_type == "conversation.item.input_audio_transcription.completed":
                # Cancelar fallback timer — el evento llegó correctamente
                if self.pending_response_task and not self.pending_response_task.done():
                    self.pending_response_task.cancel()
                    self.pending_response_task = None

                transcript = event.get('transcript', '')
                item_id = event.get("item_id")
                await self._release_user_transcript()  # el turno anterior, si seguía pendiente
                print(f"[Session {self.id}] transcription.completed: {len(transcript)} caracteres")

                # Bloquear frases alucinadas típicas de subtítulos y cancelar respuesta asociada
                if self.is_blocked_transcript(transcript):
                    print(f"[Session {self.id}] Transcripción bloqueada por patrón no deseado: {transcript!r}")
                    await self._discard_user_transcript(item_id)
                    self.state = SessionState.READY
                    self.refresh_idle_timeout()
                    await self.send_to_client({
                        "type": "user.transcript.ignored",
                        "reason": "blocked_phrase",
                        "transcript": transcript
                    })
                    return
                
                # Validar que la transcripción sea real (no ruido/alucinación)
                if not self.is_valid_transcript(transcript):
                    # Era ruido: no se contesta.
                    print(f"[Session {self.id}] Transcript rechazado como ruido: {transcript!r}")
                    await self._discard_user_transcript(item_id)
                    return

                self.refresh_idle_timeout()
                
                self.current_user_transcript = transcript
                
                # Se muestra y se guarda en cuanto el modelo empieza a contestar; si decide que
                # no le hablaban (wait_for_user), se descarta.
                self._pending_user = {"transcript": transcript, "item_id": item_id}

                # 🔍 Buscar contexto relevante en Redis (RAG)
                await self.inject_rag_context(transcript)

            elif event_type == "conversation.item.input_audio_transcription.delta":
                pass  # Solo se usa la transcripción completa

            elif event_type == "conversation.item.input_audio_transcription.failed":
                print(f"[Session {self.id}] Error transcripción: {event.get('error')}")
                await self.send_to_client({
                    "type": "user.transcript.error",
                    "error": event.get("error")
                })
            
            # ===== Eventos de Respuesta del Modelo =====
            elif event_type == "response.created":
                self.current_response_id = event.get("response", {}).get("id")
                self.is_model_responding = True
                self.state = SessionState.RESPONDING
                self.refresh_idle_timeout()
                print(f"[Session {self.id}] 🟢 response.created id={self.current_response_id}, is_greeting={self.is_greeting}")
                
                await self.send_to_client({
                    "type": "response.started",
                    "response_id": self.current_response_id,
                    "state": self.state.value
                })
                
            elif event_type == "response.output_item.added":
                await self.send_to_client({
                    "type": "response.item.added",
                    "item": event.get("item")
                })
                
            elif event_type == "response.output_audio.delta":
                # Chunk de audio del modelo - solo enviar si no hay interrupción
                if self.is_user_speaking:
                    return
                if not self.is_user_speaking:
                    audio_delta = event.get("delta")
                    if not audio_delta:  # Ignorar chunks vacíos/null
                        return
                    if not hasattr(self, '_audio_delta_count'):
                        self._audio_delta_count = 0
                    self._audio_delta_count += 1
                    if self._audio_delta_count <= 3 or self._audio_delta_count % 20 == 0:
                        print(f"[Session {self.id}] 🔊 Audio delta #{self._audio_delta_count} recibido ({len(audio_delta)} chars, is_greeting={self.is_greeting})")
                    
                    # Enviar chunk anterior (si existe) antes de procesar el nuevo
                    if self.last_audio_chunk_data:
                        await self.send_to_client(self.last_audio_chunk_data)
                    
                    # Procesar audio: aplicar fade-in al primer chunk
                    processed_audio = audio_delta
                    if self.is_first_audio_chunk and audio_delta:
                        processed_audio = self._apply_audio_fade(audio_delta, fade_in=True)
                        self.is_first_audio_chunk = False
                    
                    # Guardar chunk actual para posible fade-out
                    self.last_audio_chunk_data = {
                        "type": "audio.delta",
                        "delta": processed_audio,
                        "response_id": event.get("response_id"),
                        "item_id": event.get("item_id")
                    }
                    
            elif event_type == "response.output_audio.done":
                print(f"[Session {self.id}] ✅ response.output_audio.done — is_greeting={self.is_greeting}, deltas_count={getattr(self, '_audio_delta_count', 0)}")
                self._audio_delta_count = 0
                # Aplicar fade-out al último chunk y enviarlo
                if self.last_audio_chunk_data and self.last_audio_chunk_data.get("delta"):
                    faded_audio = self._apply_audio_fade(self.last_audio_chunk_data["delta"], fade_out=True)
                    self.last_audio_chunk_data["delta"] = faded_audio
                    await self.send_to_client(self.last_audio_chunk_data)
                    self.last_audio_chunk_data = None
                
                # Reset para próxima respuesta
                self.is_first_audio_chunk = True
                
                await self.send_to_client({
                    "type": "audio.done",
                    "response_id": event.get("response_id"),
                    "item_id": event.get("item_id")
                })
                
            elif event_type == "response.output_audio_transcript.delta":
                # Transcripción parcial de la respuesta del modelo
                await self._release_user_transcript()
                await self.send_to_client({
                    "type": "assistant.transcript.delta",
                    "delta": event.get("delta"),
                    "response_id": event.get("response_id")
                })
                
            elif event_type == "response.output_audio_transcript.done":
                transcript = event.get('transcript', '')
                self.current_assistant_transcript = transcript
                
                # Guardar mensaje del asistente en BD
                await self._release_user_transcript()
                self._save_in_background('assistant', transcript)
                
                await self.send_to_client({
                    "type": "assistant.transcript.done",
                    "transcript": transcript,
                    "response_id": event.get("response_id")
                })
                
            elif event_type == "response.done":
                response = event.get("response", {})
                status = response.get("status", "?")
                print(f"[Session {self.id}] response.done status={status}, is_greeting={self.is_greeting}")
                self.is_model_responding = False
                self.current_response_id = None
                # Respuesta cortada antes de decidir: lo que dijo el usuario no se pierde.
                await self._release_user_transcript()
                self.state = SessionState.READY
                self.refresh_idle_timeout()
                
                # Si era el saludo, desbloquear interrupciones
                if self.is_greeting:
                    self.is_greeting = False

                # Si el modelo llamó herramientas, ya se mandaron sus resultados: ahora que
                # terminó la respuesta, se le pide que continúe (no antes, o OpenAI rechaza
                # el response.create por tener una respuesta activa).
                if self._needs_followup_response and self.is_connected_to_openai():
                    self._needs_followup_response = False
                    await self.send_to_openai({"type": "response.create"})
                
                await self.send_to_client({
                    "type": "response.done",
                    "status": status,
                    "state": self.state.value
                })
            
            # ===== Eventos de Interrupción =====
            elif event_type == "response.cancelled":
                self.is_model_responding = False
                self.state = SessionState.INTERRUPTED
                self.refresh_idle_timeout()
                
                await self.send_to_client({
                    "type": "response.cancelled",
                    "state": self.state.value
                })
            
            # ===== Eventos de Conversación =====
            elif event_type == "conversation.item.created":
                await self.send_to_client({
                    "type": "conversation.item.created",
                    "item": event.get("item")
                })
                
            elif event_type == "conversation.item.truncated":
                await self.send_to_client({
                    "type": "conversation.item.truncated",
                    "item_id": event.get("item_id"),
                    "audio_end_ms": event.get("audio_end_ms")
                })
            
            # ===== Eventos de Error =====
            elif event_type == "error":
                print(f"[Session {self.id}] ❌ Error OpenAI: {event.get('error')}")
                if not self._config_accepted and not self._config_retried:
                    print(f"[Session {self.id}] Reintentando con la configuración básica")
                    self._config_retried = True
                    self.session_config = self._basic_session_config()
                    await self.configure_session()
                    return
                await self.send_to_client({
                    "type": "error",
                    "error": event.get("error")
                })
            
            # ===== Rate Limits =====
            # ===== Herramientas (coaches guided, p. ej. Althea) =====
            elif event_type == "response.function_call_arguments.delta":
                self.current_function_arguments += event.get("delta", "")

            elif event_type == "response.function_call_arguments.done":
                await self._run_tool_call(
                    call_id=event.get("call_id"),
                    name=event.get("name"),
                    arguments_str=event.get("arguments") or self.current_function_arguments,
                )
                self.current_function_arguments = ""

            elif event_type == "rate_limits.updated":
                await self.send_to_client({
                    "type": "rate_limits",
                    "rate_limits": event.get("rate_limits")
                })
                
            else:
                if event_type:
                    # Log completo para depuración de eventos desconocidos
                    if 'transcri' in event_type.lower() or 'item.done' in event_type.lower():
                        print(f"[Session {self.id}] Evento no manejado [{event_type}]: {json.dumps(event)[:400]}")
                    else:
                        print(f"[Session {self.id}] Evento GA no manejado: {event_type}")
                
        except json.JSONDecodeError as e:
            print(f"[Session {self.id}] Error decodificando JSON: {e}")
        except Exception as e:
            print(f"[Session {self.id}] Error procesando mensaje OpenAI: {e}")
    
    async def interrupt_response(self):
        """⚡ Interrumpe la respuesta actual del modelo"""
        if not self.is_connected_to_openai():
            return
        
        # Cancelar la respuesta actual
        await self.send_to_openai({
            "type": "response.cancel"
        })
        
        self.state = SessionState.INTERRUPTED
        self.is_model_responding = False
        
        # Notificar al cliente de la interrupción
        await self.send_to_client({
            "type": "response.interrupted",
            "reason": "user_speech_detected",
            "state": self.state.value
        })
    
    async def cancel_current_response(self):
        """Cancela la respuesta actual manualmente"""
        if self.is_model_responding and self.is_connected_to_openai():
            await self.interrupt_response()
    
    async def send_to_client(self, message: Dict[str, Any]):
        """Envía mensaje al cliente"""
        try:
            await self.client_ws.send_json(message)
        except Exception as e:
            print(f"[Session {self.id}] Error enviando al cliente: {e}")
    
    async def send_to_openai(self, message: Dict[str, Any]):
        """Envía mensaje a OpenAI"""
        if self.openai_ws:
            try:
                await self.openai_ws.send(json.dumps(message))
            except Exception as e:
                print(f"[Session {self.id}] Error enviando a OpenAI: {e}")
    
    def is_connected_to_openai(self) -> bool:
        """Verifica si está conectado a OpenAI"""
        try:
            return self.openai_ws is not None and self.openai_ws.state.name == "OPEN"
        except:
            return self.openai_ws is not None
    
    async def _run_tool_call(self, call_id: Optional[str], name: Optional[str], arguments_str: str):
        """Ejecuta una herramienta del coach y le devuelve el resultado al modelo."""
        from app.application.sessions.althea_tools import execute_tool
        from app.infrastructure.database.supabase_db import db

        print(f"[Session {self.id}] 🔧 Function call: {name}")
        if name == WAIT_TOOL_NAME:
            pending = self._pending_user
            if pending:
                await self._discard_user_transcript(pending["item_id"])
            # Sin response.create: el coach se queda callado y sigue escuchando.
            await self.send_to_openai({
                "type": "conversation.item.create",
                "item": {"type": "function_call_output", "call_id": call_id, "output": "{}"},
            })
            return
        await self._release_user_transcript()
        try:
            arguments = json.loads(arguments_str) if arguments_str else {}
        except json.JSONDecodeError as e:
            print(f"[Session {self.id}] Error parseando argumentos de {name}: {e}")
            arguments = None

        if arguments is None:
            result: Dict[str, Any] = {"success": False, "error": "Error parseando argumentos"}
        else:
            if name == "enviar_correo_resumen" and self.user_email:
                # El resumen solo se manda al correo de la cuenta del usuario.
                arguments["correo"] = self.user_email
                resumen = arguments.get("resumen_sesion") or {}
                usuario = resumen.get("usuario") or {}
                usuario["correo"] = self.user_email
                resumen["usuario"] = usuario
                arguments["resumen_sesion"] = resumen
            try:
                result = await execute_tool(
                    tool_name=name or "",
                    arguments=arguments,
                    db_instance=db,
                    user_id=self.user_id,
                    session_id=self.id,
                )
            except Exception as e:  # noqa: BLE001
                print(f"[Session {self.id}] Error ejecutando {name}: {e}")
                result = {"success": False, "error": str(e)}

        await self.send_to_openai({
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps(result, ensure_ascii=False),
            },
        })
        self._needs_followup_response = True

        if name == "reportar_estado":
            await self.send_to_client({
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
            await self.send_to_client({
                "type": "function.executed",
                "name": name,
                "success": result.get("success", False),
            })

    async def save_message_to_db(self, role: str, content: str):
        """Guarda un mensaje en la base de datos si hay conversación activa"""
        if not self.conversation_id or not content or not content.strip():
            return
        
        try:
            from app.infrastructure.database.supabase_db import db
            await db.add_message(
                conversation_id=self.conversation_id,
                role=role,
                content=content.strip()
            )
        except Exception as e:
            print(f"[Session {self.id}] Error guardando mensaje: {e}")
    
    async def inject_rag_context(self, user_query: str):
        """
        Busca contexto RAG en Redis, actualiza las instrucciones de la sesión con
        el contenido bajo el label configurado por coach (rag_context_label),
        y dispara response.create.
        Cada coach puede declarar su propio label en la config (por defecto 'Knowledge:').
        Las instrucciones se resetean al base en response.done para no contaminar
        consultas futuras con contexto de la consulta anterior.
        """
        if not user_query or len(user_query.strip()) < 5:
            if self.is_connected_to_openai() and not self.is_model_responding:
                await self.send_to_openai({"type": "response.create"})
            return

        # Si el coach no tiene RAG habilitado, solo disparar respuesta
        if not self.coach_config.get('rag_enabled', True):
            if self.is_connected_to_openai() and not self.is_model_responding:
                await self.send_to_openai({"type": "response.create"})
            return

        label = self.coach_config.get('rag_context_label', 'Knowledge:')

        try:
            rag_content = await get_rag_context(
                user_query,
                top_k=self.coach_config.get('rag_top_k', 5),
                min_score=float(self.coach_config.get('rag_min_score', 0.25)),
                system_key=self.coach_config.get('system_key'),
                redis_url=self.coach_config.get('redis_url') or None
            )

            if rag_content and self.is_connected_to_openai():
                rag_block = f"{label}\n[Documentos relevantes para la consulta: \"{user_query[:120]}\"]\n\n{rag_content}"
                updated_instructions = self.base_instructions + "\n\n" + rag_block
                print(f"[RAG INJECT] label='{label}' | rag_content={len(rag_content)} chars | total_instructions={len(updated_instructions)} chars")
                await self.send_to_openai({
                    "type": "session.update",
                    "session": {"type": "realtime", "instructions": updated_instructions}
                })
                self._rag_injected = True
                await self.send_to_client({
                    "type": "rag.context.injected",
                    "query": user_query[:100],
                    "context_length": len(rag_content)
                })
            else:
                # Sin RAG: resetear instrucciones solo si hubo inyección previa
                print(f"[Session {self.id}] Sin contexto RAG")
                if self._rag_injected and self.is_connected_to_openai():
                    await self.send_to_openai({
                        "type": "session.update",
                        "session": {"type": "realtime", "instructions": self.base_instructions}
                    })
                self._rag_injected = False

        except Exception as e:
            print(f"[Session {self.id}] Error en RAG: {e}")
        finally:
            if self.is_connected_to_openai() and not self.is_model_responding:
                print(f"[Session {self.id}] Enviando response.create")
                await self.send_to_openai({"type": "response.create"})
            else:
                print(f"[Session {self.id}] response.create bloqueado: connected={self.is_connected_to_openai()}, responding={self.is_model_responding}")

    async def _fallback_response_if_no_transcript(self, delay: float):
        """
        Si transcription.completed no llega en `delay` segundos tras speech_stopped,
        dispara response.create directamente (sin RAG) para que el coach no quede callado.
        """
        try:
            await asyncio.sleep(delay)
            if self.is_connected_to_openai() and not self.is_model_responding:
                print(f"[Session {self.id}] FALLBACK: transcription.completed no llegó en {delay}s — disparando response.create sin RAG")
                await self.send_to_openai({"type": "response.create"})
        except asyncio.CancelledError:
            pass  # transcription.completed llegó a tiempo, fallback cancelado

    async def send_greeting(self) -> bool:
        """
        🎙️ El coach se presenta al inicio de la sesión
        Envía un prompt para que el modelo genere su saludo de bienvenida
        """
        if not self.is_connected_to_openai():
            return False
        
        try:
            # 🛡️ Bloquear interrupciones durante el saludo
            self.is_greeting = True

            # 🧹 Limpiar el buffer de audio
            await self.send_to_openai({"type": "input_audio_buffer.clear"})

            # Construir prompt de saludo: usar textos de BD con fallback a hardcodeados
            has_name = self.user_context and "Nombre:" in self.user_context
            coach_name = self.coach_config.get('coach_name') or "tu coach"

            if has_name:
                greeting_text = self.coach_config.get('greeting_known_user') or (
                    f"Saluda al usuario por su nombre (lo encontrarás en el contexto bajo '- Nombre:'). "
                    f"Preséntate brevemente como {coach_name}. NO pidas su nombre, ya lo tienes. "
                    f"Pregunta en qué puedes apoyarle hoy. Sé breve y amigable."
                )
            else:
                greeting_text = self.coach_config.get('greeting_unknown_user') or (
                    f"Preséntate brevemente como {coach_name} y pregunta en qué puedes ayudar. "
                    f"Sé breve y amigable."
                )

            # Instrucción de idioma solo para el saludo inicial
            greeting_text += (
                " IMPORTANTE: Habla en español mexicano natural y fluido. "
                "Evita calcos del inglés o frases que suenen a traducción literal. "
                "Si más adelante el usuario te pide hablar en otro idioma, cámbialo."
            )

            # Crear un mensaje de usuario pidiendo presentación
            await self.send_to_openai({
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{
                        "type": "input_text",
                        "text": greeting_text
                    }]
                }
            })
            
            # Solicitar que genere respuesta de audio
            greeting: Dict[str, Any] = {"type": "response.create"}
            if not self._coach_tools:
                greeting["response"] = {"tool_choice": "none"}  # el saludo siempre se dice
            await self.send_to_openai(greeting)
            return True
            
        except Exception as e:
            print(f"[Session {self.id}] Error enviando saludo: {e}")
            self.is_greeting = False  # Reset on error
            return False

    async def close(self):
        """Cierra la sesión"""
        print(f"[Session {self.id}] Cerrando sesión...")
        self.state = SessionState.CLOSED

        # Cancelar timeout de inactividad
        if self.idle_disconnect_task:
            self.idle_disconnect_task.cancel()
            self.idle_disconnect_task = None
        
        # Cancelar listener task
        await self.close_openai_connection(reason="session_close")

        # Terminar de guardar lo pendiente
        await self._release_user_transcript()
        if self._save_tasks:
            await asyncio.wait(set(self._save_tasks), timeout=5)
        
        # Notificar al cliente
        await self.send_to_client({
            "type": "session.closed",
            "session_id": self.id
        })
