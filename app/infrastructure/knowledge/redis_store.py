"""Knowledge del coach en su propio Redis: categorías, documentos y chunks del RAG de voz.

Los chunks van en el MISMO índice que ya consulta el coach (embeddings_index, prefijo "doc:"),
así lo que se carga aquí entra al RAG de voz sin cambiar la búsqueda:

  Chunk:       HASH doc:kb:<document_id>:<n>  content, source_file, file_type, chunk_index, embedding
                                              (+ document_id, category_id, system_key)
  Documento:   HASH kb:<system_key>:doc:<id>  +  SET kb:<system_key>:docs
  Sus chunks:  SET  kb:<system_key>:doc_keys:<id>  (para borrarlos exactos)
  Categorías:  HASH kb:<system_key>:categories  {id: json}

Los documentos que ya estaban (cargados con scripts/load_pdfs_to_redis.py, llaves doc:<md5>)
se registran una vez como "legacy" agrupados por archivo, sin categoría, para verlos y borrarlos.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import redis.asyncio as aioredis

INDEX_NAME = "embeddings_index"
INDEX_PREFIX = "doc:"
CHUNK_PREFIX = "doc:kb:"
EMBEDDING_DIM = 3072

_clients: Dict[str, aioredis.Redis] = {}


def _client(redis_url: str) -> aioredis.Redis:
    # Vectores binarios: este cliente no decodifica respuestas.
    if redis_url not in _clients:
        _clients[redis_url] = aioredis.from_url(redis_url, decode_responses=False)
    return _clients[redis_url]


async def close_knowledge_clients() -> None:
    for url, client in list(_clients.items()):
        await client.aclose()
        del _clients[url]


def _t(value: Any) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value)


def _vector_bytes(vector: Sequence[float]) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def chunk_key(document_id: str, n: int) -> str:
    return f"{CHUNK_PREFIX}{document_id}:{n}"


class KnowledgeStore:
    def __init__(self, redis_url: str, system_key: str, redis: Optional[aioredis.Redis] = None) -> None:
        self.r = redis or _client(redis_url)
        self.sk = system_key
        self._cats = f"kb:{system_key}:categories"
        self._docs = f"kb:{system_key}:docs"
        self._legacy_flag = f"kb:{system_key}:legacy_imported"

    def _doc_key(self, document_id: str) -> str:
        return f"kb:{self.sk}:doc:{document_id}"

    def _doc_keys(self, document_id: str) -> str:
        return f"kb:{self.sk}:doc_keys:{document_id}"

    async def ensure_index(self) -> None:
        """Crea embeddings_index (mismo esquema que la carga original) si el Redis no lo tiene."""
        try:
            await self.r.execute_command("FT.INFO", INDEX_NAME)
            return
        except aioredis.ResponseError:
            pass
        await self.r.execute_command(
            "FT.CREATE", INDEX_NAME, "ON", "HASH", "PREFIX", "1", INDEX_PREFIX, "SCHEMA",
            "content", "TEXT", "source_file", "TEXT", "file_type", "TAG", "chunk_index", "NUMERIC",
            "embedding", "VECTOR", "HNSW", "6", "TYPE", "FLOAT32", "DIM", str(EMBEDDING_DIM),
            "DISTANCE_METRIC", "COSINE",
        )

    # ── categorías ─────────────────────────────────────────────────────────

    async def list_categories(self) -> List[Dict[str, Any]]:
        raw = await self.r.hgetall(self._cats)
        cats = [json.loads(_t(v)) for v in raw.values()]
        return sorted(cats, key=lambda c: c.get("name", "").lower())

    async def get_category(self, category_id: str) -> Optional[Dict[str, Any]]:
        raw = await self.r.hget(self._cats, category_id)
        return json.loads(_t(raw)) if raw else None

    async def save_category(self, category: Dict[str, Any]) -> None:
        await self.r.hset(self._cats, category["id"], json.dumps(category))

    async def delete_category(self, category_id: str) -> None:
        await self.r.hdel(self._cats, category_id)

    # ── documentos ─────────────────────────────────────────────────────────

    async def save_document(self, document: Dict[str, Any]) -> None:
        await self.r.hset(self._doc_key(document["id"]), mapping={k: json.dumps(v) for k, v in document.items()})
        await self.r.sadd(self._docs, document["id"])

    async def update_document(self, document_id: str, **fields: Any) -> None:
        await self.r.hset(self._doc_key(document_id), mapping={k: json.dumps(v) for k, v in fields.items()})

    async def get_document(self, document_id: str) -> Optional[Dict[str, Any]]:
        raw = await self.r.hgetall(self._doc_key(document_id))
        return {_t(k): json.loads(_t(v)) for k, v in raw.items()} if raw else None

    async def list_documents(self) -> List[Dict[str, Any]]:
        ids = [_t(i) for i in await self.r.smembers(self._docs)]
        docs = [d for d in [await self.get_document(i) for i in ids] if d]
        return sorted(docs, key=lambda d: (d.get("uploaded_at") or "", d.get("filename") or ""), reverse=True)

    async def add_chunks(
        self, document: Dict[str, Any], chunks: Sequence[str], vectors: Sequence[Sequence[float]]
    ) -> int:
        keys = []
        pipe = self.r.pipeline(transaction=False)
        for n, (text, vector) in enumerate(zip(chunks, vectors)):
            key = chunk_key(document["id"], n)
            keys.append(key)
            pipe.hset(key, mapping={
                "content": text,
                "source_file": document["filename"],
                "file_type": document.get("file_type") or "",
                "chunk_index": n,
                "embedding": _vector_bytes(vector),
                "document_id": document["id"],
                "category_id": document.get("category_id") or "",
                "system_key": self.sk,
            })
        if keys:
            pipe.sadd(self._doc_keys(document["id"]), *keys)
        await pipe.execute()
        return len(keys)

    async def set_chunks_category(self, document_id: str, category_id: Optional[str]) -> None:
        keys = list(await self.r.smembers(self._doc_keys(document_id)))
        pipe = self.r.pipeline(transaction=False)
        for key in keys:
            pipe.hset(key, "category_id", category_id or "")
        await pipe.execute()

    async def delete_document(self, document_id: str) -> int:
        """Quita el documento y TODOS sus chunks del Redis (deja de estar en el RAG de voz)."""
        keys = list(await self.r.smembers(self._doc_keys(document_id)))
        deleted = 0
        for start in range(0, len(keys), 500):
            deleted += await self.r.delete(*keys[start:start + 500])
        await self.r.delete(self._doc_keys(document_id), self._doc_key(document_id))
        await self.r.srem(self._docs, document_id)
        return deleted

    # ── documentos cargados antes (script) ────────────────────────────────

    async def import_legacy(self) -> int:
        """Registra una vez los archivos que ya estaban en el índice, agrupados por source_file."""
        if await self.r.exists(self._legacy_flag):
            return 0
        groups: Dict[str, Dict[str, Any]] = {}
        batch: List[bytes] = []

        async def flush() -> None:
            pipe = self.r.pipeline(transaction=False)
            for key in batch:
                pipe.hmget(key, "source_file", "file_type")
            for key, (source, ftype) in zip(batch, await pipe.execute()):
                name = _t(source) if source else "(sin nombre)"
                g = groups.setdefault(name, {"keys": [], "file_type": _t(ftype) if ftype else ""})
                g["keys"].append(key)
            batch.clear()

        async for key in self.r.scan_iter(match=f"{INDEX_PREFIX}*", count=1000):
            if _t(key).startswith(CHUNK_PREFIX):
                continue
            batch.append(key)
            if len(batch) >= 500:
                await flush()
        if batch:
            await flush()

        for name, g in groups.items():
            document_id = "legacy-" + hashlib.md5(name.encode("utf-8")).hexdigest()[:16]
            for start in range(0, len(g["keys"]), 500):
                await self.r.sadd(self._doc_keys(document_id), *g["keys"][start:start + 500])
            await self.save_document({
                "id": document_id,
                "filename": name,
                "file_type": g["file_type"],
                "category_id": None,
                "status": "ready",
                "chunks": len(g["keys"]),
                "characters": None,
                "uploaded_by": None,
                "uploaded_at": None,
                "processed_at": None,
                "error": None,
                "legacy": True,
            })
        await self.r.set(self._legacy_flag, "1")
        return len(groups)
