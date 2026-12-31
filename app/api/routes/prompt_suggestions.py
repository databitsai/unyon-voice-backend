"""Bandeja de sugerencias de prompt (solo super usuario)."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.security import CurrentUser, require_super_user
from app.application import prompt_suggestions as suggestions

router = APIRouter(prefix="/prompt-suggestions", tags=["sugerencias de prompt"])


@router.get("")
async def list_prompt_suggestions(
    coach_id: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    _: CurrentUser = Depends(require_super_user),
):
    try:
        return {"suggestions": await suggestions.list_suggestions(coach_id, limit)}
    except suggestions.SuggestionError as e:
        raise HTTPException(status_code=503, detail=str(e))


@router.post("/{coach_id}/generate")
async def generate_prompt_suggestion(coach_id: str, user: CurrentUser = Depends(require_super_user)):
    """Genera ahora la sugerencia con el feedback de los últimos 7 días."""
    try:
        created = await suggestions.generate(coach_id, kind="manual", created_by=user.email)
    except suggestions.SuggestionError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if created is None:
        raise HTTPException(status_code=404, detail="Este coach no tiene calificaciones en los últimos 7 días")
    return created
