"""Configuración de cada coach (antes vivía en las tablas `coach` / `systems` de la BD).

El texto del prompt y de los saludos NO va aquí: viene de CORE-UNYON
(app voice_coach / servicio coach / prompt = system_key). Aquí solo va cómo se comporta
cada coach: voz, detección de turno, RAG y modo.

Modos:
  rag     responde libre y, en cada pregunta, se le inyecta el conocimiento de su Redis (Central).
  guided  sigue pasos y usa herramientas (reportar_estado, guardar sesión, correo) (Althea).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Mode = Literal["rag", "guided"]


@dataclass(frozen=True, slots=True)
class CoachSpec:
    system_key: str
    name: str
    title: str
    mode: Mode
    enabled: bool = True
    voice: str = "shimmer"
    rag_enabled: bool = False
    rag_context_label: str = "Knowledge:"
    rag_top_k: int = 5
    # Las preguntas habladas se parecen poco al texto legal: 0.35 dejaba fuera artículos correctos.
    rag_min_score: float = 0.25
    vad_threshold: float = 0.9
    vad_prefix_padding_ms: int = 300
    vad_silence_duration_ms: int = 800
    max_output_tokens: int = 4096
    idle_timeout_seconds: int = 600
    tools: tuple[str, ...] = field(default_factory=tuple)


COACHES: dict[str, CoachSpec] = {
    "normas_policiales": CoachSpec(
        system_key="normas_policiales",
        name="Central",
        title="Tu coach táctico policial",
        mode="rag",
        rag_enabled=True,
        idle_timeout_seconds=600,
    ),
    "soft_skills": CoachSpec(
        system_key="soft_skills",
        name="Althea",
        title="Guía de habilidades blandas",
        mode="guided",
        rag_enabled=False,
        idle_timeout_seconds=1800,
        tools=("reportar_estado", "guardar_sesion_json", "enviar_correo_resumen"),
    ),
    # Visibles en el front pero deshabilitados por ahora.
    "soporte_tecnico": CoachSpec(
        system_key="soporte_tecnico", name="Kaizen", title="Soporte técnico", mode="rag", enabled=False
    ),
    "coach_comercial": CoachSpec(
        system_key="coach_comercial", name="Axion", title="Coach comercial", mode="rag", enabled=False
    ),
}


def get_coach(system_key: str | None) -> CoachSpec | None:
    return COACHES.get(system_key or "")
