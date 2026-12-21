"""Knowledge por coach (solo administradores): categorías y documentos del RAG de voz.

/knowledge/{system_key}/categories          GET, POST
/knowledge/{system_key}/categories/{id}     PATCH (renombrar), DELETE (?delete_documents=true)
/knowledge/{system_key}/documents           GET (?category_id=<id>|none), POST (archivo)
/knowledge/{system_key}/documents/text      POST (texto pegado)
/knowledge/{system_key}/documents/{id}      PATCH (mover de categoría), DELETE
/knowledge/{system_key}/search              POST: qué encontraría el coach para una pregunta
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.api.security import CurrentUser, require_admin
from app.application.knowledge import Conflict, KnowledgeService, NotFound
from app.config.settings import settings
from app.core.coaches import get_coach
from app.infrastructure.knowledge.redis_store import KnowledgeStore
from app.infrastructure.knowledge.unyon_ocr import UnyonOcr
from app.infrastructure.knowledge.text_extraction import UnsupportedFileError
from app.infrastructure.rag import redis_search

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


async def _embed(texts: List[str]) -> List[List[float]]:
    client = redis_search._get_openai_client()
    res = await client.embeddings.create(model=redis_search.EMBEDDING_MODEL, input=texts)
    return [item.embedding for item in res.data]


def get_service(system_key: str) -> KnowledgeService:
    coach = get_coach(system_key)
    if not coach:
        raise HTTPException(status_code=404, detail="Coach no encontrado")
    url = settings.redis_url_for(system_key)
    if not url:
        raise HTTPException(
            status_code=503,
            detail=f"Este coach no tiene Redis configurado (VC_REDIS_URL_{system_key.upper()})",
        )
    ocr = None
    if settings.VC_OCR_URL and settings.VC_OCR_API_KEY:
        ocr = UnyonOcr(settings.VC_OCR_URL, settings.VC_OCR_API_KEY)
    return KnowledgeService(KnowledgeStore(url, system_key), _embed, ocr)


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, Conflict):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=422, detail=str(exc))


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class TextDocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=150)
    content: str = Field(min_length=1)
    category_id: Optional[str] = None


class MoveIn(BaseModel):
    category_id: Optional[str] = None


class SearchIn(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)


# ── categorías ─────────────────────────────────────────────────────────────

@router.get("/{system_key}/categories")
async def list_categories(
    _: CurrentUser = Depends(require_admin), svc: KnowledgeService = Depends(get_service)
) -> Dict[str, Any]:
    return {"items": await svc.list_categories()}


@router.post("/{system_key}/categories", status_code=201)
async def create_category(
    body: CategoryIn, user: CurrentUser = Depends(require_admin), svc: KnowledgeService = Depends(get_service)
) -> Dict[str, Any]:
    try:
        return await svc.create_category(body.name, user.email)
    except (Conflict, ValueError) as e:
        raise _http(e)


@router.patch("/{system_key}/categories/{category_id}")
async def rename_category(
    category_id: str,
    body: CategoryIn,
    _: CurrentUser = Depends(require_admin),
    svc: KnowledgeService = Depends(get_service),
) -> Dict[str, Any]:
    try:
        return await svc.rename_category(category_id, body.name)
    except (NotFound, Conflict, ValueError) as e:
        raise _http(e)


@router.delete("/{system_key}/categories/{category_id}")
async def delete_category(
    category_id: str,
    delete_documents: bool = False,
    _: CurrentUser = Depends(require_admin),
    svc: KnowledgeService = Depends(get_service),
) -> Dict[str, Any]:
    try:
        return await svc.delete_category(category_id, delete_documents)
    except (NotFound, Conflict) as e:
        raise _http(e)


# ── documentos ─────────────────────────────────────────────────────────────

@router.get("/{system_key}/documents")
async def list_documents(
    category_id: Optional[str] = None,
    _: CurrentUser = Depends(require_admin),
    svc: KnowledgeService = Depends(get_service),
) -> Dict[str, Any]:
    return {"items": await svc.list_documents(category_id)}


@router.post("/{system_key}/documents", status_code=202)
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    category_id: Optional[str] = Form(default=None),
    user: CurrentUser = Depends(require_admin),
    svc: KnowledgeService = Depends(get_service),
) -> Dict[str, Any]:
    data = await file.read()
    try:
        document = await svc.register_file(file.filename or "documento", data, category_id or None, user.email)
    except (NotFound, UnsupportedFileError) as e:
        raise _http(e)
    background.add_task(svc.process, document["id"], data=data)
    return document


@router.post("/{system_key}/documents/text", status_code=202)
async def add_text(
    body: TextDocumentIn,
    background: BackgroundTasks,
    user: CurrentUser = Depends(require_admin),
    svc: KnowledgeService = Depends(get_service),
) -> Dict[str, Any]:
    try:
        document = await svc.register_text(body.title, body.content, body.category_id, user.email)
    except (NotFound, UnsupportedFileError, ValueError) as e:
        raise _http(e)
    background.add_task(svc.process, document["id"], text=body.content)
    return document


@router.patch("/{system_key}/documents/{document_id}")
async def move_document(
    document_id: str,
    body: MoveIn,
    _: CurrentUser = Depends(require_admin),
    svc: KnowledgeService = Depends(get_service),
) -> Dict[str, Any]:
    try:
        return await svc.move_document(document_id, body.category_id or None)
    except NotFound as e:
        raise _http(e)


@router.delete("/{system_key}/documents/{document_id}")
async def delete_document(
    document_id: str, _: CurrentUser = Depends(require_admin), svc: KnowledgeService = Depends(get_service)
) -> Dict[str, Any]:
    try:
        return await svc.delete_document(document_id)
    except NotFound as e:
        raise _http(e)


@router.post("/{system_key}/search")
async def search(
    system_key: str,
    body: SearchIn,
    _: CurrentUser = Depends(require_admin),
    __: KnowledgeService = Depends(get_service),
) -> Dict[str, Any]:
    """Los fragmentos que el coach usaría para responder esa pregunta (sin LLM)."""
    docs = await redis_search.search_documents(
        body.question, top_k=body.top_k, min_score=0.0, system_key=system_key
    )
    return {"question": body.question, "matches": docs}
