"""
Script para cargar documentos (PDF y Word) al Redis del coach POLICIAL
con text-embedding-3-large (3072 dimensiones).
Solo sube los archivos nuevos: si el primer chunk ya existe en Redis, lo salta.

Uso:
    py load_pdfs_to_redis.py            # carga lo que falte
    py load_pdfs_to_redis.py --dry-run  # solo muestra qué subiría
"""

import os
import sys
import hashlib
import subprocess
import tempfile
import time
from pathlib import Path
from typing import List
import numpy as np
from dotenv import load_dotenv

# Redis
import redis
from redis.commands.search.field import TextField, NumericField, TagField, VectorField
try:
    from redis.commands.search.index_definition import IndexDefinition, IndexType
except ImportError:  # redis-py < 6
    from redis.commands.search.indexDefinition import IndexDefinition, IndexType

# OpenAI
from openai import OpenAI

# PDF extraction
import fitz  # PyMuPDF

# ============ CONFIGURACIÓN ============
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Redis del coach policial (mismo que usa redis_search.py con system_key="normas_policiales")
REDIS_URL = os.getenv("VC_REDIS_URL_NORMAS_POLICIALES")
# Los documentos NO van en el repo: ponlos en documentos/nuevos/ (está en .gitignore)
PDF_FOLDER = BASE_DIR / "documentos" / "nuevos"
INDEX_NAME = "embeddings_index"
EXTENSIONES = {".pdf", ".doc", ".docx"}

# Modelo de embeddings - LARGE para mejor precisión
EMBEDDING_MODEL = "text-embedding-3-large"
EMBEDDING_DIMENSIONS = 3072

# Configuración de chunking
CHUNK_SIZE = 1000  # caracteres por chunk
CHUNK_OVERLAP = 200  # solapamiento entre chunks

# Configuración de batching
BATCH_SIZE = 20  # embeddings por lote
MAX_RETRIES = 3
RETRY_DELAY = 5  # segundos

# ============ FUNCIONES ============

def extract_text_from_pdf(pdf_path: str) -> str:
    """Extrae texto de un PDF usando PyMuPDF"""
    try:
        doc = fitz.open(pdf_path)
        text = ""
        for page in doc:
            text += page.get_text()
        doc.close()
        return text.strip()
    except Exception as e:
        print(f"  ⚠️ Error extrayendo {pdf_path}: {e}")
        return ""


def extract_text_from_word(doc_path: str) -> str:
    """Extrae texto de .doc/.docx abriendo Word por COM (vía PowerShell)"""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.txt"
        ps = (
            "$w = New-Object -ComObject Word.Application; $w.Visible = $false; "
            "try { $d = $w.Documents.Open($env:DOC_IN, $false, $true); "
            "$d.SaveAs2($env:DOC_OUT, 7, $false, '', $false, '', $false, $false, $false, $false, $false, 65001); "
            "$d.Close($false) } finally { $w.Quit() }"
        )
        env = {**os.environ, "DOC_IN": str(doc_path), "DOC_OUT": str(out)}
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, check=True,
                           capture_output=True, timeout=300)
            return out.read_text(encoding="utf-8", errors="ignore").strip()
        except Exception as e:
            print(f"  ⚠️ Error extrayendo {doc_path}: {e}")
            return ""


def extract_text(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        return extract_text_from_pdf(str(path))
    return extract_text_from_word(str(path))


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[str]:
    """Divide texto en chunks con solapamiento"""
    if not text:
        return []

    chunks = []
    start = 0

    while start < len(text):
        end = start + chunk_size
        chunk = text[start:end]

        # Intentar cortar en un espacio o punto para no cortar palabras
        if end < len(text):
            last_period = chunk.rfind('.')
            last_space = chunk.rfind(' ')
            cut_point = max(last_period, last_space)
            if cut_point > chunk_size // 2:  # Solo si no es muy al inicio
                chunk = chunk[:cut_point + 1]
                end = start + cut_point + 1

        chunks.append(chunk.strip())
        start = end - overlap

    return [c for c in chunks if len(c) > 50]  # Filtrar chunks muy pequeños


def generate_embeddings_batch(client: OpenAI, texts: List[str]) -> List[List[float]]:
    """Genera embeddings en lote con reintentos"""
    for attempt in range(MAX_RETRIES):
        try:
            response = client.embeddings.create(
                model=EMBEDDING_MODEL,
                input=texts
            )
            return [item.embedding for item in response.data]
        except Exception as e:
            if attempt < MAX_RETRIES - 1:
                print(f"    ⚠️ Reintento {attempt + 1}/{MAX_RETRIES} tras error: {str(e)[:50]}")
                time.sleep(RETRY_DELAY * (attempt + 1))
            else:
                raise e
    return []


def create_redis_index(r: redis.Redis, force_recreate: bool = False):
    """Crea el índice de búsqueda vectorial en Redis si no existe"""
    try:
        info = r.ft(INDEX_NAME).info()
        if force_recreate:
            r.ft(INDEX_NAME).dropindex(delete_documents=True)
            print(f"  Índice anterior '{INDEX_NAME}' eliminado")
        else:
            print(f"  Índice '{INDEX_NAME}' ya existe con {info['num_docs']} docs")
            return False
    except Exception:
        pass  # Índice no existe

    schema = (
        TextField("content"),
        TextField("source_file"),
        TagField("file_type"),
        NumericField("chunk_index"),
        VectorField(
            "embedding",
            "HNSW",
            {
                "TYPE": "FLOAT32",
                "DIM": EMBEDDING_DIMENSIONS,
                "DISTANCE_METRIC": "COSINE"
            }
        )
    )

    definition = IndexDefinition(prefix=["doc:"], index_type=IndexType.HASH)
    r.ft(INDEX_NAME).create_index(schema, definition=definition)
    print(f"  ✅ Índice '{INDEX_NAME}' creado con {EMBEDDING_DIMENSIONS} dimensiones")
    return True


def doc_id_for(filename: str, chunk_idx: int) -> str:
    return f"doc:{hashlib.md5(f'{filename}_{chunk_idx}'.encode()).hexdigest()}"


def doc_exists(r: redis.Redis, doc_id: str) -> bool:
    """Verifica si un documento ya existe en Redis"""
    return r.exists(doc_id) > 0


def main():
    dry_run = "--dry-run" in sys.argv
    print("=" * 60)
    print("🚀 CARGA DE DOCUMENTOS A REDIS (COACH POLICIAL)" + (" — DRY RUN" if dry_run else ""))
    print("=" * 60)

    if not REDIS_URL:
        sys.exit("❌ Falta VC_REDIS_URL_NORMAS_POLICIALES en .env")

    print("\n📡 Conectando a Redis...")
    r = redis.from_url(REDIS_URL, decode_responses=False)
    print(f"  Conectado. Keys actuales: {r.dbsize()}")

    print("\n📊 Verificando índice vectorial...")
    if not dry_run:
        create_redis_index(r, force_recreate=False)

    openai_client = None if dry_run else OpenAI(api_key=os.getenv("VC_OPENAI_API_KEY"))

    print(f"\n📁 Buscando documentos en: {PDF_FOLDER}")
    # Nombre más corto primero: ante copias idénticas se queda el original y no el "(1)"
    files = sorted((p for p in PDF_FOLDER.rglob("*") if p.suffix.lower() in EXTENSIONES),
                   key=lambda p: (len(p.name), p.name))
    print(f"  Encontrados: {len(files)} archivos")

    total_chunks = 0
    total_tokens_aprox = 0
    failed_chunks = 0
    skipped = 0
    seen_hashes = {}

    for i, path in enumerate(files):
        filename = path.name
        prefix = f"[{i+1}/{len(files)}]"

        # Saltar copias idénticas dentro de la misma carpeta
        content_hash = hashlib.md5(path.read_bytes()).hexdigest()
        if content_hash in seen_hashes:
            print(f"{prefix} ⏭️ {filename} - duplicado de '{seen_hashes[content_hash]}', saltando")
            skipped += 1
            continue
        seen_hashes[content_hash] = filename

        if doc_exists(r, doc_id_for(filename, 0)):
            print(f"{prefix} ⏭️ {filename} - ya procesado, saltando")
            skipped += 1
            continue

        if dry_run:
            print(f"{prefix} 🆕 {filename} - se subiría")
            continue

        print(f"\n{prefix} 📄 {filename}")

        text = extract_text(path)
        if not text:
            print("  ⚠️ Sin texto extraíble, saltando...")
            continue

        print(f"  Texto extraído: {len(text):,} caracteres")

        chunks = chunk_text(text)
        print(f"  Chunks generados: {len(chunks)}")

        file_type = path.suffix.lower().lstrip(".")
        saved_count = 0
        for batch_start in range(0, len(chunks), BATCH_SIZE):
            batch_end = min(batch_start + BATCH_SIZE, len(chunks))
            batch_chunks = chunks[batch_start:batch_end]

            try:
                embeddings = generate_embeddings_batch(openai_client, batch_chunks)

                for j, (chunk, embedding) in enumerate(zip(batch_chunks, embeddings)):
                    chunk_idx = batch_start + j
                    r.hset(doc_id_for(filename, chunk_idx), mapping={
                        "content": chunk,
                        "source_file": filename,
                        "file_type": file_type,
                        "chunk_index": chunk_idx,
                        "embedding": np.array(embedding, dtype=np.float32).tobytes()
                    })
                    saved_count += 1
                    total_tokens_aprox += len(chunk) // 4

            except Exception as e:
                print(f"  ⚠️ Error en lote {batch_start}-{batch_end}: {str(e)[:80]}")
                failed_chunks += len(batch_chunks)
                time.sleep(2)
                continue

            if batch_end < len(chunks):
                time.sleep(0.5)

        total_chunks += saved_count
        print(f"  ✅ {saved_count}/{len(chunks)} chunks guardados")

    print("\n" + "=" * 60)
    print("✅ CARGA COMPLETADA" if not dry_run else "✅ DRY RUN TERMINADO")
    print("=" * 60)
    print(f"  📄 Archivos totales: {len(files)}")
    if skipped:
        print(f"  ⏭️ Saltados (ya existentes o duplicados): {skipped}")
    if not dry_run:
        print(f"  📦 Chunks nuevos guardados: {total_chunks}")
        if failed_chunks:
            print(f"  ⚠️ Chunks fallidos: {failed_chunks}")
        print(f"  💰 Tokens aprox: {total_tokens_aprox:,}")
        print(f"  💵 Costo aprox: ${(total_tokens_aprox / 1_000_000) * 0.13:.2f} USD")

    print(f"\n📊 Keys en Redis: {r.dbsize()}")
    try:
        info = r.ft(INDEX_NAME).info()
        print(f"📊 Documentos indexados: {info['num_docs']}")
    except Exception as e:
        print(f"⚠️ No se pudo leer el índice: {e}")


if __name__ == "__main__":
    main()
