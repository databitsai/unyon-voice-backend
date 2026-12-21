"""Consulta directa al RAG de un coach (diagnóstico)."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.security import CurrentUser, require_admin
from app.config.settings import settings
from app.core.coaches import get_coach
from app.infrastructure.rag.redis_search import search_documents

router = APIRouter(tags=["rag"])


class RagQueryRequest(BaseModel):
    query: str
    system_key: str = "normas_policiales"
    top_k: int = 5


@router.post("/rag/query")
async def rag_query(req: RagQueryRequest, _: CurrentUser = Depends(require_admin)):
    """Consulta directa al índice RAG del coach indicado, sin pasar por el agente de voz."""
    spec = get_coach(req.system_key)
    if spec is None:
        raise HTTPException(status_code=404, detail="Coach no encontrado")
    try:
        docs = await search_documents(
            query=req.query,
            top_k=min(max(req.top_k, 1), 20),
            min_score=spec.rag_min_score,
            system_key=req.system_key,
            redis_url=settings.redis_url_for(req.system_key) or None,
        )
        return {"results": docs, "index": req.system_key, "total": len(docs)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(e))
