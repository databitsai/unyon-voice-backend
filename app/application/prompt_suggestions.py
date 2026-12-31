"""Sugerencias de prompt a partir del 👍👎 de cada coach.

Cada semana (o a mano, desde la bandeja del super usuario) se leen las calificaciones del
coach, se resumen con el modelo de chat y se propone qué cambiar en su prompt de CORE-UNYON.
El resultado es solo texto, listo para pasárselo a Claude: nada cambia el prompt solo.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from openai import AsyncOpenAI

from app.config.settings import settings
from app.core.coaches import COACHES, get_coach
from app.infrastructure.database.supabase_db import db
from app.infrastructure.llm import prompt_manager

logger = logging.getLogger(__name__)

TABLE = "coach_prompt_suggestions"
PERIOD = timedelta(days=7)
CHECK_EVERY_SECONDS = 3600
MAX_FEEDBACK = 150
MAX_TEXT = 700
MAX_PROMPT_CHARS = 30_000

ANALYST = """Eres un experto en prompts de agentes de voz. Recibes el prompt actual de un coach y las
calificaciones (👍/👎, motivos y comentarios) que le dieron los usuarios en una semana.

Escribe en español, solo texto plano (sin tablas ni Markdown), con estas secciones:

RESUMEN
2 a 4 líneas: cuántas calificaciones hubo, qué va bien y qué falla.

PROBLEMAS MÁS REPETIDOS
Lista numerada. En cada uno: qué pasa, cuántas veces, y un ejemplo corto (pregunta y respuesta resumidas).

CAMBIOS PROPUESTOS AL PROMPT
Lista numerada. Cada cambio con: qué sección del prompt tocar, el texto exacto a agregar o reemplazar, y qué problema resuelve.

Reglas:
- Propón solo cambios que el feedback respalde. Si un problema salió una sola vez, dilo.
- Si un problema no se arregla con el prompt (falta un documento, falla la transcripción, el audio), dilo aparte en "FUERA DEL PROMPT".
- No copies datos personales (nombres, teléfonos, direcciones, placas); resúmelos.
- Si casi no hay 👎, dilo y propone pocos cambios o ninguno."""


class SuggestionError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cut(text: Any) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "…"


async def _feedback(coach_id: str, since: datetime, until: datetime) -> List[Dict[str, Any]]:
    res = await (
        db.client.table("coach_response_feedback")
        .select("user_rating,feedback_reasons,feedback_comment,user_message,assistant_response,created_at")
        .eq("coach_id", coach_id)
        .gte("created_at", since.isoformat())
        .lt("created_at", until.isoformat())
        .order("created_at", desc=True)
        .limit(MAX_FEEDBACK)
        .execute()
    )
    return res.data or []


def _describe(rows: List[Dict[str, Any]]) -> str:
    lines = []
    for n, r in enumerate(rows, start=1):
        rating = "👎" if r.get("user_rating") == "dislike" else "👍"
        reasons = ", ".join(r.get("feedback_reasons") or []) or "sin motivo"
        lines.append(
            f"{n}. {rating} | motivos: {reasons} | comentario: {_cut(r.get('feedback_comment')) or '-'}\n"
            f"   Usuario: {_cut(r.get('user_message'))}\n"
            f"   Coach: {_cut(r.get('assistant_response'))}"
        )
    return "\n".join(lines)


async def _analyze(prompt_text: str, rows: List[Dict[str, Any]], coach_name: str) -> str:
    client = AsyncOpenAI(api_key=settings.VC_OPENAI_API_KEY)
    res = await client.chat.completions.create(
        model=settings.VC_OPENAI_CHAT_MODEL,
        messages=[
            {"role": "system", "content": ANALYST},
            {
                "role": "user",
                "content": f"COACH: {coach_name}\n\nPROMPT ACTUAL:\n{prompt_text[:MAX_PROMPT_CHARS]}\n\n"
                           f"CALIFICACIONES DE LA SEMANA ({len(rows)}):\n{_describe(rows)}",
            },
        ],
        max_completion_tokens=4000,
    )
    return (res.choices[0].message.content or "").strip()


def _header(coach_id: str, name: str, since: datetime, until: datetime, rows, version: str) -> str:
    dislikes = sum(r.get("user_rating") == "dislike" for r in rows)
    fmt = "%d/%m/%Y"
    return (
        f"Para pedírselo a Claude:\n"
        f"Revisa y aplica estos cambios al prompt del coach {name} en CORE-UNYON "
        f"(app voice_coach, servicio {settings.VC_CORE_UNYON_SERVICE_KEY}, prompt {coach_id}, "
        f"versión revisada {version or 'sin versión'}). Antes de guardarlo, muéstrame el texto final.\n\n"
        f"Periodo: {since.strftime(fmt)} al {until.strftime(fmt)} · {len(rows)} calificaciones · {dislikes} 👎\n"
        f"{'─' * 40}\n\n"
    )


async def generate(coach_id: str, *, kind: str = "manual", created_by: Optional[str] = None,
                   until: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Crea la sugerencia de los últimos 7 días. None si no hubo calificaciones."""
    spec = get_coach(coach_id)
    if spec is None:
        raise SuggestionError("Coach no encontrado")
    if not db.client:
        raise SuggestionError("Base de datos no disponible")
    until = until or _now()
    since = until - PERIOD
    rows = await _feedback(coach_id, since, until)
    if not rows:
        return None
    entry = await prompt_manager.lookup(coach_id)
    if not entry or not (entry.raw or entry.content).strip():
        raise SuggestionError("CORE-UNYON no tiene prompt activo para este coach")
    analysis = await _analyze(entry.raw or entry.content, rows, spec.name)
    if not analysis:
        raise SuggestionError("El modelo no devolvió texto; inténtalo de nuevo")
    record = {
        "coach_id": coach_id,
        "kind": kind,
        "period_start": since.isoformat(),
        "period_end": until.isoformat(),
        "feedback_total": len(rows),
        "dislikes": sum(r.get("user_rating") == "dislike" for r in rows),
        "prompt_version": entry.version or None,
        "content": _header(coach_id, spec.name, since, until, rows, entry.version) + analysis,
        "created_by": created_by,
    }
    res = await db.client.table(TABLE).insert(record).execute()
    return res.data[0] if res.data else record


async def list_suggestions(coach_id: Optional[str], limit: int) -> List[Dict[str, Any]]:
    if not db.client:
        raise SuggestionError("Base de datos no disponible")
    query = db.client.table(TABLE).select("*").order("created_at", desc=True).limit(limit)
    if coach_id:
        query = query.eq("coach_id", coach_id)
    return (await query.execute()).data or []


async def weekly_due() -> None:
    """Genera la semanal de cada coach activo cuya última semanal tiene 7 días o más."""
    for spec in COACHES.values():
        if not spec.enabled:
            continue
        try:
            last = await (
                db.client.table(TABLE).select("period_end").eq("coach_id", spec.system_key)
                .eq("kind", "weekly").order("period_end", desc=True).limit(1).execute()
            )
            if last.data and _now() - datetime.fromisoformat(last.data[0]["period_end"]) < PERIOD:
                continue
            created = await generate(spec.system_key, kind="weekly")
            if created:
                logger.info("Sugerencia semanal de prompt creada para %s", spec.system_key)
        except Exception as e:  # noqa: BLE001  (p. ej. otra instancia ya la creó)
            logger.warning("Sugerencia semanal de %s no se creó: %s", spec.system_key, type(e).__name__)


async def weekly_loop() -> None:
    """Revisa cada hora; el backend nunca se apaga (min-instances=1)."""
    await asyncio.sleep(300)
    while True:
        if db.client:
            await weekly_due()
        await asyncio.sleep(CHECK_EVERY_SECONDS)
