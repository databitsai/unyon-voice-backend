"""Coaches disponibles y recarga de prompts de CORE-UNYON."""

from fastapi import APIRouter, Depends

from app.api.security import CurrentUser, require_admin
from app.core.coaches import COACHES
from app.infrastructure.llm import prompt_manager

router = APIRouter(tags=["coaches"])


@router.get("/coaches")
async def list_coaches():
    """Coaches del backend (el prompt vive en CORE-UNYON: app voice_coach / servicio coach)."""
    return {
        "coaches": [
            {"system_key": c.system_key, "name": c.name, "title": c.title, "mode": c.mode, "enabled": c.enabled}
            for c in COACHES.values()
        ]
    }


@router.post("/prompts/reload")
async def reload_core_prompts(_: CurrentUser = Depends(require_admin)):
    """Vacía la caché de prompts de CORE-UNYON (se recargan en la siguiente sesión)."""
    prompt_manager.invalidate()
    return {"message": "Caché de prompts de CORE-UNYON vaciada", "core_unyon_enabled": prompt_manager.enabled()}
