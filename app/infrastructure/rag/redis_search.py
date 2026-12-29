"""
Redis Vector Search Module
Búsqueda semántica en Redis usando embeddings de OpenAI
"""

import asyncio
import time
from typing import List, Dict, Any, Optional
import numpy as np

# Redis
import redis.asyncio as redis
from redis.commands.search.query import Query

# OpenAI para embeddings
from openai import AsyncOpenAI

from app.config.settings import settings

# Configuración
# URL base de fallback (sin hardcodeo — debe venir de env vars en GCP)
# Por sistema: REDIS_URL_NORMAS_POLICIALES, REDIS_URL_SOPORTE_TECNICO, etc.
# Fallback general: REDIS_URL
EMBEDDING_MODEL = "text-embedding-3-large"
EMBEDDING_DIMENSIONS = 3072
INDEX_NAME = "embeddings_index"

# Pool de clientes Redis: { redis_url -> AsyncRedis }
_redis_clients: Dict[str, redis.Redis] = {}

# Cliente OpenAI singleton (evita crear un httpx.AsyncClient en cada embedding)
_openai_client: Optional[AsyncOpenAI] = None


def _get_openai_client() -> AsyncOpenAI:
    """Retorna el cliente OpenAI singleton, creándolo si aún no existe."""
    global _openai_client
    if _openai_client is None:
        _openai_client = AsyncOpenAI(api_key=settings.VC_OPENAI_API_KEY)
    return _openai_client


def get_redis_url(system_key: Optional[str] = None) -> str:
    """
    URL de Redis del coach: VC_REDIS_URL_<SYSTEM_KEY> o, si no existe, VC_REDIS_URL.
    Lanza ValueError si ninguna está definida.
    """
    url = settings.redis_url_for(system_key)
    if not url:
        raise ValueError(
            "No hay URL de Redis configurada. "
            f"Define VC_REDIS_URL o VC_REDIS_URL_{(system_key or 'SYSTEM_KEY').upper()}."
        )
    return url


async def get_redis_client(redis_url: str) -> redis.Redis:
    """Obtiene o crea el cliente Redis para una URL dada (un cliente por URL)"""
    if redis_url not in _redis_clients:
        _redis_clients[redis_url] = redis.from_url(redis_url, decode_responses=True)
    return _redis_clients[redis_url]


async def close_redis_clients():
    """Cierra todos los clientes Redis del pool"""
    for url, client in list(_redis_clients.items()):
        await client.aclose()
        del _redis_clients[url]


# Cuántos chunks tiene cada Redis, revisado cada tanto: { redis_url -> (cuándo, cuántos) }
_index_sizes: Dict[str, tuple[float, int]] = {}
INDEX_SIZE_TTL_SECONDS = 30


async def index_is_empty(url: str) -> bool:
    """True si el coach no tiene Knowledge: así no se gasta medio segundo en buscar en vano."""
    checked = _index_sizes.get(url)
    if checked is None or time.monotonic() - checked[0] > INDEX_SIZE_TTL_SECONDS:
        info = await (await get_redis_client(url)).ft(INDEX_NAME).info()
        checked = (time.monotonic(), int(info["num_docs"]))
        _index_sizes[url] = checked
    return checked[1] == 0


async def generate_embedding(text: str) -> List[float]:
    """Genera embedding para un texto usando OpenAI"""
    client = _get_openai_client()
    response = await client.embeddings.create(
        model=EMBEDDING_MODEL,
        input=text
    )
    return response.data[0].embedding


def float_list_to_bytes(floats: List[float]) -> bytes:
    """Convierte lista de floats a bytes para búsqueda Redis"""
    return np.array(floats, dtype=np.float32).tobytes()


async def search_documents(
    query: str,
    top_k: int = 3,
    min_score: float = 0.49,
    system_key: Optional[str] = None,
    redis_url: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Busca documentos relevantes en Redis usando búsqueda vectorial
    
    Args:
        query: Texto de búsqueda
        top_k: Número máximo de resultados
        min_score: Score mínimo (0-1) para incluir resultados
        
    Returns:
        Lista de documentos relevantes con content, source_file, y score
    """
    try:
        url = redis_url or get_redis_url(system_key)
        if await index_is_empty(url):
            return []

        # Generar embedding para la query
        query_embedding = await generate_embedding(query)
        query_vector = float_list_to_bytes(query_embedding)
        
        # Resolver URL y conectar a Redis
        r = await get_redis_client(url)
        index_name = INDEX_NAME
        
        # Construir query KNN
        # Sintaxis: *=>[KNN $K @field $vec AS score]
        q = (
            Query(f"*=>[KNN {top_k} @embedding $vec AS vector_score]")
            .sort_by("vector_score")
            .return_fields("content", "source_file", "file_type", "chunk_index", "vector_score")
            .dialect(2)
        )
        
        # Ejecutar búsqueda
        results = await r.ft(index_name).search(
            q,
            query_params={"vec": query_vector}
        )
        
        # Procesar resultados
        documents = []
        for doc in results.docs:
            # Score de Redis es distancia (menor es mejor), convertir a similitud
            # Para COSINE: score = 1 - distancia
            distance = float(doc.vector_score) if hasattr(doc, 'vector_score') else 1.0
            similarity = 1 - distance
            
            if similarity >= min_score:
                documents.append({
                    "content": doc.content if hasattr(doc, 'content') else "",
                    "source_file": doc.source_file if hasattr(doc, 'source_file') else "unknown",
                    "file_type": doc.file_type if hasattr(doc, 'file_type') else "unknown",
                    "chunk_index": doc.chunk_index if hasattr(doc, 'chunk_index') else 0,
                    "score": round(similarity, 3)
                })
        
        best = max((1 - float(getattr(d, "vector_score", 1.0)) for d in results.docs), default=0.0)
        print(f"[Redis] Búsqueda en '{index_name}' -> {len(documents)} relevantes (min {min_score}, mejor {best:.3f})")
        return documents
        
    except Exception as e:
        print(f"[Redis] Error en búsqueda: {e}")
        return []


# Cada fragmento mide hasta ~1000 caracteres (chunking.CHUNK_SIZE): se pasa completo.
CHUNK_CHARS = 1200
CONTEXT_CHARS = 6000

RAG_GUIDANCE = (
    "[Cómo usar estos fragmentos: el usuario describe la situación con sus palabras, "
    "no con las de la ley. Si algún fragmento aplica aunque use otros términos "
    "(por ejemplo 'tirar escombros' = 'arrojar escombros en la vía pública'), úsalo y "
    "cita la ley y el artículo. Di que la documentación no lo especifica solo si "
    "ninguno de los fragmentos se relaciona con la situación.]"
)


def format_context_for_llm(documents: List[Dict[str, Any]], max_chars: int = CONTEXT_CHARS) -> str:
    """
    Formatea los documentos encontrados como contexto para el LLM
    
    Args:
        documents: Lista de documentos de search_documents()
        max_chars: Límite de caracteres para el contexto
        
    Returns:
        String formateado con el contexto relevante
    """
    if not documents:
        return ""
    
    context_parts = []
    total_chars = 0
    
    for i, doc in enumerate(documents):
        content = doc["content"]
        source = doc["source_file"]
        score = doc["score"]
        
        # Limitar cada chunk
        if len(content) > CHUNK_CHARS:
            content = content[:CHUNK_CHARS] + "..."
        
        part = f"[Fuente: {source} (relevancia: {score})]:\n{content}"
        
        if total_chars + len(part) > max_chars:
            # Truncar el último si excede
            remaining = max_chars - total_chars
            if remaining > 100:
                context_parts.append(part[:remaining] + "...")
            break
            
        context_parts.append(part)
        total_chars += len(part) + 2  # +2 for \n\n
    
    return "\n\n".join(context_parts)


async def get_rag_context(
    query: str,
    top_k: int = 3,
    system_key: Optional[str] = None,
    redis_url: Optional[str] = None,
    min_score: float = 0.25,
) -> Optional[str]:
    """
    Función de alto nivel para obtener contexto RAG
    
    Args:
        query: Pregunta o consulta del usuario
        top_k: Número de documentos a recuperar
        
    Returns:
        Contexto formateado o None si no hay resultados relevantes
    """
    # Umbral más bajo para capturar tablas y contenido estructurado (PDFs con tablas
    # producen embeddings de baja similitud aunque sean el documento correcto)
    documents = await search_documents(
        query,
        top_k=top_k,
        min_score=min_score,
        system_key=system_key,
        redis_url=redis_url
    )
    
    if not documents:
        return None
    
    context = format_context_for_llm(documents)

    return f"{RAG_GUIDANCE}\n\n{context}" if context else None


# Test standalone
if __name__ == "__main__":
    async def test():
        print("Testing Redis Vector Search...")
        
        # Test search
        results = await search_documents("ley de justicia", top_k=3)
        for r in results:
            print(f"\n--- Score: {r['score']} ---")
            print(f"Source: {r['source_file']}")
            print(f"Content: {r['content'][:200]}...")
        
        # Test RAG context
        print("\n\n=== RAG Context ===")
        context = await get_rag_context("¿Qué dice la ley sobre infracciones?", system_key="normas_policiales")
        print(context)
        
        await close_redis_clients()
    
    asyncio.run(test())
