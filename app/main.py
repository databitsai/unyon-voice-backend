"""Backend de voz UnyOn (FastAPI): WebSockets de voz y chat, historial y prompts.

Estructura por capas como SIGMA:
  app/config          settings (variables VC_*)
  app/api/routes      endpoints HTTP y WebSocket
  app/application     sesiones de voz y chat (lógica de la conversación)
  app/infrastructure  BD (Supabase por URL + llave), RAG (Redis), prompts (CORE-UNYON)
"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import conversations, health, knowledge, prompt_suggestions, prompts_admin, rag, realtime
from app.application.prompt_suggestions import weekly_loop
from app.application.sessions.session_manager import session_manager
from app.config.settings import settings
from app.infrastructure.database.supabase_db import db
from app.infrastructure.knowledge.redis_store import close_knowledge_clients
from app.infrastructure.rag.redis_search import close_redis_clients


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        await db.connect()
        print("[Server] Conectado a la base de datos")
    except Exception as e:  # noqa: BLE001
        print(f"[Server] ADVERTENCIA: No se pudo conectar a la BD: {e}")
        print("[Server] El servidor continuará sin persistencia de historial")
    weekly = asyncio.create_task(weekly_loop())  # sugerencias de prompt cada semana
    yield
    weekly.cancel()
    await session_manager.close_all_sessions()
    await db.close()
    await close_redis_clients()
    await close_knowledge_clients()
    print("[Server] Todas las sesiones y conexiones cerradas")


app = FastAPI(title="UnyOn Voice Backend", lifespan=lifespan)

origins = settings.cors_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

for module in (health, conversations, rag, prompts_admin, knowledge, prompt_suggestions, realtime):
    app.include_router(module.router)
