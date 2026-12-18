"""Prompts de los coaches desde CORE-UNYON (única fuente de prompts).

Mismo patrón que SIGMA: se descarga el catálogo de la app `voice_coach` y se guarda en
memoria VC_CORE_UNYON_PROMPTS_TTL_SECONDS. Si CORE-UNYON no responde se sigue usando el
último catálogo bueno (para que una caída de CORE no tumbe las llamadas).

Estructura en CORE-UNYON (SQL: docs/sql/core_unyon/001_voice_coach_prompts.sql):

    APP voice_coach
    └─ SERVICIO coach
       └─ PROMPT <system_key>                 prompt general del coach
          ├─ SUBPROMPT voz                   variante para llamadas de voz (opcional)
          ├─ SUBPROMPT chat                  variante para chat de texto (opcional)
          ├─ SUBPROMPT saludo_conocido       instrucción de saludo, usuario conocido (opcional)
          └─ SUBPROMPT saludo_nuevo          instrucción de saludo, usuario nuevo (opcional)
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Literal

import httpx

from app.config.settings import settings

logger = logging.getLogger(__name__)

RETRY_SECONDS = 30
GREETING_KNOWN = "saludo_conocido"
GREETING_NEW = "saludo_nuevo"

Channel = Literal["voz", "chat"]
Key = tuple[str, str, str | None]


@dataclass(frozen=True, slots=True)
class Entry:
    content: str  # texto final compuesto por CORE-UNYON (prompt + variante + partes {{>clave}})
    raw: str  # texto tal cual de la versión activa
    version: str


@dataclass(frozen=True, slots=True)
class CoachPrompts:
    system_prompt: str
    version: str
    greeting_known_user: str | None
    greeting_unknown_user: str | None


class PromptsUnavailable(Exception):
    """CORE-UNYON no tiene (o no pudo dar) el prompt del coach."""


_cache: dict[Key, Entry] = {}
_loaded_at = float("-inf")  # nunca cargado
_retry_after = 0.0
_lock = asyncio.Lock()


def enabled() -> bool:
    return bool(settings.VC_CORE_UNYON_API_URL and settings.VC_CORE_UNYON_API_KEY)


def invalidate() -> None:
    global _loaded_at, _retry_after
    _loaded_at = float("-inf")
    _retry_after = 0.0


async def _fetch_catalog() -> dict[Key, Entry]:
    async with httpx.AsyncClient(timeout=10) as client:
        res = await client.get(
            f"{settings.VC_CORE_UNYON_API_URL.rstrip('/')}/api/v1/prompts/catalog",
            params={"app_key": settings.VC_CORE_UNYON_APP_KEY, "include_content": "true"},
            headers={"X-API-Key": settings.VC_CORE_UNYON_API_KEY},
        )
        res.raise_for_status()
    return {
        (r["service_key"], r["prompt_key"], r.get("subprompt_key")): Entry(
            content=r.get("content") or "",
            raw=r.get("active_content") or "",
            version=str(r.get("composed_version") or r.get("active_version") or ""),
        )
        for r in res.json()
        if r.get("active_version_id")
        and r.get("is_active")
        and r.get("app_is_active")
        and r.get("service_is_active")
    }


async def _ensure_fresh() -> None:
    global _loaded_at, _retry_after
    ttl = settings.VC_CORE_UNYON_PROMPTS_TTL_SECONDS
    now = time.monotonic()
    if now - _loaded_at <= ttl or now < _retry_after:
        return
    async with _lock:
        if time.monotonic() - _loaded_at <= ttl:
            return
        try:
            fresh = await _fetch_catalog()
        except Exception:  # noqa: BLE001
            _retry_after = time.monotonic() + RETRY_SECONDS
            logger.warning("CORE-UNYON no disponible; se usa el último catálogo (%s prompts)", len(_cache), exc_info=True)
            return
        _cache.clear()
        _cache.update(fresh)
        _loaded_at = time.monotonic()
        logger.info("CORE-UNYON: %s prompts cargados", len(fresh))


async def lookup(prompt_key: str, subprompt_key: str | None = None) -> Entry | None:
    if not enabled():
        return None
    await _ensure_fresh()
    return _cache.get((settings.VC_CORE_UNYON_SERVICE_KEY, prompt_key, subprompt_key))


async def get_coach_prompts(system_key: str, channel: Channel) -> CoachPrompts:
    """Prompt del coach para el canal: variante coach/<key>/<canal> o, si no hay, coach/<key>.

    Los saludos usan el texto crudo del subprompt: es una instrucción para el modelo.
    """
    if not enabled():
        raise PromptsUnavailable("Falta VC_CORE_UNYON_API_URL / VC_CORE_UNYON_API_KEY")
    main = await lookup(system_key, channel)
    if not main or not main.content.strip():
        main = await lookup(system_key)
    if not main or not main.content.strip():
        raise PromptsUnavailable(
            f"CORE-UNYON no tiene prompt activo para {settings.VC_CORE_UNYON_APP_KEY}/"
            f"{settings.VC_CORE_UNYON_SERVICE_KEY}/{system_key}"
        )
    known = await lookup(system_key, GREETING_KNOWN)
    new = await lookup(system_key, GREETING_NEW)
    return CoachPrompts(
        system_prompt=main.content,
        version=main.version,
        greeting_known_user=known.raw.strip() if known and known.raw.strip() else None,
        greeting_unknown_user=new.raw.strip() if new and new.raw.strip() else None,
    )
