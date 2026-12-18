"""Arma la configuración de un coach para una sesión: comportamiento (app/core/coaches.py)
+ prompt y saludos (CORE-UNYON).

Devuelve el mismo dict que usaba la app anterior (antes salía de las tablas coach /
coach_prompt_version), así las sesiones de voz y chat no cambian.
"""

from __future__ import annotations

from typing import Any

from app.application.sessions.althea_tools import tools_for
from app.config.settings import settings
from app.core.coaches import get_coach
from app.infrastructure.llm import prompt_manager
from app.infrastructure.llm.prompt_manager import Channel, PromptsUnavailable


class CoachNotFound(Exception):
    pass


class CoachDisabled(Exception):
    pass


async def load_coach_config(system_key: str, channel: Channel) -> dict[str, Any]:
    spec = get_coach(system_key)
    if spec is None:
        raise CoachNotFound(f"Coach '{system_key}' no existe")
    if not spec.enabled:
        raise CoachDisabled(f"El coach '{spec.name}' todavía no está disponible")

    prompts = await prompt_manager.get_coach_prompts(system_key, channel)  # PromptsUnavailable

    return {
        "coach_id": spec.system_key,
        "system_key": spec.system_key,
        "system_title": f"{spec.name} — {spec.title}",
        "coach_name": spec.name,
        "mode": spec.mode,
        "system_prompt": prompts.system_prompt,
        "prompt_version": f"core:{prompts.version}" if prompts.version else "core",
        "voice": spec.voice,
        "greeting_known_user": prompts.greeting_known_user or "",
        "greeting_unknown_user": prompts.greeting_unknown_user or "",
        "rag_enabled": spec.rag_enabled,
        "rag_context_label": spec.rag_context_label,
        "rag_top_k": spec.rag_top_k,
        "rag_min_score": spec.rag_min_score,
        "redis_url": settings.redis_url_for(spec.system_key),
        "vad_threshold": spec.vad_threshold,
        "vad_prefix_padding_ms": spec.vad_prefix_padding_ms,
        "vad_silence_duration_ms": spec.vad_silence_duration_ms,
        "max_output_tokens": spec.max_output_tokens,
        "idle_timeout_seconds": spec.idle_timeout_seconds,
        "tools": tools_for(spec.tools),
    }


__all__ = ["CoachDisabled", "CoachNotFound", "PromptsUnavailable", "load_coach_config"]
