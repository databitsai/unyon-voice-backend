"""Knowledge por coach: categorías y documentos que entran (o salen) del RAG de voz.

Subir   -> registro "processing" -> (en segundo plano) texto (OCR en páginas escaneadas) -> chunks 1000/200 ->
           embeddings text-embedding-3-large -> Redis del coach (embeddings_index).
Borrar  -> se quitan el registro y todos sus chunks: el coach deja de usar esa información.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from uuid import uuid4

from app.infrastructure.knowledge.chunking import chunk_text
from app.infrastructure.knowledge.redis_store import KnowledgeStore
from app.infrastructure.knowledge.text_extraction import (
    SUPPORTED_EXTENSIONS,
    UnsupportedFileError,
    extension_of,
    extract_pdf_pages,
    extract_text,
)
from app.infrastructure.knowledge.unyon_ocr import UnyonOcr

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TEXT_CHARS = 500_000
EMBED_BATCH = 64
# Una página de PDF con menos letras que esto se trata como escaneada y pasa por OCR.
MIN_PAGE_CHARS = 40
STALE_PROCESSING = timedelta(minutes=30)

STATUS_PROCESSING = "processing"
STATUS_READY = "ready"
STATUS_EMPTY = "empty"
STATUS_FAILED = "failed"

Embedder = Callable[[List[str]], Awaitable[List[List[float]]]]


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_filename(name: str) -> str:
    base = re.sub(r"[^\w.\- ()áéíóúÁÉÍÓÚñÑüÜ]+", "_", (name or "").split("/")[-1].split("\\")[-1]).strip()
    return (base or "documento")[:150]


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("El nombre no puede ir vacío")
    return name[:80]


class KnowledgeService:
    def __init__(self, store: KnowledgeStore, embed: Embedder, ocr: Optional[UnyonOcr] = None) -> None:
        self.store = store
        self.embed = embed
        self.ocr = ocr

    # ── categorías ─────────────────────────────────────────────────────────

    async def list_categories(self) -> List[Dict[str, Any]]:
        cats = await self.store.list_categories()
        counts: Dict[Optional[str], int] = {}
        for d in await self.store.list_documents():
            counts[d.get("category_id")] = counts.get(d.get("category_id"), 0) + 1
        return [{**c, "documents": counts.get(c["id"], 0)} for c in cats]

    async def create_category(self, name: str, user_email: str) -> Dict[str, Any]:
        name = _clean_name(name)
        if any(c["name"].lower() == name.lower() for c in await self.store.list_categories()):
            raise Conflict("Ya existe una categoría con ese nombre")
        category = {"id": str(uuid4()), "name": name, "created_by": user_email, "created_at": _now()}
        await self.store.save_category(category)
        return {**category, "documents": 0}

    async def rename_category(self, category_id: str, name: str) -> Dict[str, Any]:
        category = await self.store.get_category(category_id)
        if not category:
            raise NotFound("Categoría no encontrada")
        name = _clean_name(name)
        if any(c["name"].lower() == name.lower() and c["id"] != category_id for c in await self.store.list_categories()):
            raise Conflict("Ya existe una categoría con ese nombre")
        category["name"] = name
        await self.store.save_category(category)
        return category

    async def delete_category(self, category_id: str, delete_documents: bool) -> Dict[str, Any]:
        """Sin delete_documents, solo se borra si está vacía; con él, borra también sus documentos del RAG."""
        if not await self.store.get_category(category_id):
            raise NotFound("Categoría no encontrada")
        docs = [d for d in await self.store.list_documents() if d.get("category_id") == category_id]
        if docs and not delete_documents:
            raise Conflict(f"La categoría tiene {len(docs)} documento(s). Bórralos o muévelos primero.")
        chunks = 0
        for d in docs:
            chunks += await self.store.delete_document(d["id"])
        await self.store.delete_category(category_id)
        return {"id": category_id, "deleted_documents": len(docs), "deleted_chunks": chunks}

    async def _check_category(self, category_id: Optional[str]) -> Optional[str]:
        if not category_id:
            return None
        if not await self.store.get_category(category_id):
            raise NotFound("Categoría no encontrada")
        return category_id

    # ── documentos ─────────────────────────────────────────────────────────

    async def list_documents(self, category_id: Optional[str] = None) -> List[Dict[str, Any]]:
        try:
            await self.store.import_legacy()
        except Exception as e:  # noqa: BLE001
            logger.warning("No se pudieron registrar los documentos anteriores: %s", e)
        docs = await self.store.list_documents()
        now = datetime.now(timezone.utc)
        for d in docs:
            # Un proceso que se cortó (p. ej. reinicio del contenedor) no se queda "procesando" para siempre.
            if d.get("status") == STATUS_PROCESSING and d.get("uploaded_at"):
                if now - datetime.fromisoformat(d["uploaded_at"]) > STALE_PROCESSING:
                    d.update(status=STATUS_FAILED, error="El proceso se interrumpió; vuelve a subirlo")
                    await self.store.update_document(d["id"], status=d["status"], error=d["error"])
        if category_id == "none":
            return [d for d in docs if not d.get("category_id")]
        if category_id:
            return [d for d in docs if d.get("category_id") == category_id]
        return docs

    async def _register(
        self, filename: str, file_type: str, category_id: Optional[str], user_email: str, size: int
    ) -> Dict[str, Any]:
        await self.store.ensure_index()
        document = {
            "id": str(uuid4()),
            "filename": filename,
            "file_type": file_type,
            "category_id": await self._check_category(category_id),
            "status": STATUS_PROCESSING,
            "chunks": 0,
            "characters": None,
            "size_bytes": size,
            "uploaded_by": user_email,
            "uploaded_at": _now(),
            "processed_at": None,
            "error": None,
            "legacy": False,
        }
        await self.store.save_document(document)
        return document

    async def register_file(
        self, filename: str, data: bytes, category_id: Optional[str], user_email: str
    ) -> Dict[str, Any]:
        name = _safe_filename(filename)
        ext = extension_of(name)
        if ext not in SUPPORTED_EXTENSIONS:
            raise UnsupportedFileError(
                f"Tipo de archivo no soportado ({ext or 'sin extensión'}). Usa: {', '.join(SUPPORTED_EXTENSIONS)}"
            )
        if not data:
            raise UnsupportedFileError("El archivo está vacío")
        if len(data) > MAX_FILE_BYTES:
            raise UnsupportedFileError(f"El archivo pesa más de {MAX_FILE_BYTES // (1024 * 1024)} MB")
        return await self._register(name, ext.lstrip("."), category_id, user_email, len(data))

    async def register_text(
        self, title: str, content: str, category_id: Optional[str], user_email: str
    ) -> Dict[str, Any]:
        title = _clean_name(title)
        if not (content or "").strip():
            raise UnsupportedFileError("El texto está vacío")
        if len(content) > MAX_TEXT_CHARS:
            raise UnsupportedFileError("El texto es demasiado largo")
        return await self._register(title, "texto", category_id, user_email, len(content.encode("utf-8")))

    async def _read(self, filename: str, data: bytes) -> Tuple[str, Optional[str]]:
        """Texto del archivo y, si quedaron páginas sin leer, un aviso para quien lo subió."""
        # En otro hilo: leer un PDF grande no debe trabar las conversaciones de voz.
        if extension_of(filename) != ".pdf":
            return await asyncio.to_thread(extract_text, filename, data), None
        pages = await asyncio.to_thread(extract_pdf_pages, data)
        pending = [n for n, text in enumerate(pages, start=1) if len(text) < MIN_PAGE_CHARS]
        if pending and self.ocr:
            for number, text in (await self.ocr.ocr_pages(data, pending)).items():
                if len(text) > len(pages[number - 1]):
                    pages[number - 1] = text
        missing = [n for n in pending if not pages[n - 1]]
        notice = None
        if missing:
            shown = ", ".join(map(str, missing[:15])) + ("…" if len(missing) > 15 else "")
            notice = f"{len(missing)} de {len(pages)} páginas sin texto (en blanco o ilegibles): {shown}"
        return "\n".join(pages).strip(), notice

    async def process(self, document_id: str, *, data: Optional[bytes] = None, text: Optional[str] = None) -> None:
        """Segundo plano: texto -> chunks -> embeddings -> Redis. Nunca lanza."""
        document = await self.store.get_document(document_id)
        if not document:
            return
        try:
            notice = None
            if text is None:
                text, notice = await self._read(document["filename"], data or b"")
            chunks = chunk_text(text)
            if not chunks:
                await self.store.update_document(
                    document_id, status=STATUS_EMPTY, characters=0, processed_at=_now(),
                    error="No se pudo leer texto, ni con OCR. Vuelve a subirlo para reintentar" if self.ocr else "No se encontró texto (¿PDF escaneado como imagen?)",
                )
                return
            vectors: List[List[float]] = []
            for start in range(0, len(chunks), EMBED_BATCH):
                vectors += await self.embed(chunks[start:start + EMBED_BATCH])
            # Si lo borraron mientras se procesaba, no se agregan chunks huérfanos.
            if not await self.store.get_document(document_id):
                return
            count = await self.store.add_chunks(document, chunks, vectors)
            await self.store.update_document(
                document_id, status=STATUS_READY, chunks=count, characters=len(text), processed_at=_now(), error=notice
            )
            logger.info("Knowledge %s/%s: %d chunks", self.store.sk, document_id, count)
        except Exception as e:  # noqa: BLE001
            logger.warning("Knowledge %s falló: %s", document_id, type(e).__name__)
            await self.store.update_document(
                document_id, status=STATUS_FAILED, processed_at=_now(), error=f"{type(e).__name__}: {str(e)[:200]}"
            )

    async def move_document(self, document_id: str, category_id: Optional[str]) -> Dict[str, Any]:
        document = await self.store.get_document(document_id)
        if not document:
            raise NotFound("Documento no encontrado")
        category_id = await self._check_category(category_id)
        await self.store.update_document(document_id, category_id=category_id)
        await self.store.set_chunks_category(document_id, category_id)
        return {**document, "category_id": category_id}

    async def delete_document(self, document_id: str) -> Dict[str, Any]:
        if not await self.store.get_document(document_id):
            raise NotFound("Documento no encontrado")
        return {"id": document_id, "deleted_chunks": await self.store.delete_document(document_id)}
