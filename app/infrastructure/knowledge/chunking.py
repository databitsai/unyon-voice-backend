"""Chunks de 1000 caracteres con 200 de solapamiento, cortando en espacio (igual que la carga original)."""

from __future__ import annotations

from typing import List

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200
MIN_CHUNK_CHARS = 50


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[str]:
    text = " ".join((text or "").split())
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks: List[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            space = text.rfind(" ", start + size - overlap, end)
            if space > start:
                end = space
        piece = text[start:end].strip()
        if len(piece) >= MIN_CHUNK_CHARS or not chunks:
            chunks.append(piece)
        if end >= len(text):
            break
        next_start = end - overlap
        space = text.find(" ", next_start, end)
        start = space + 1 if space != -1 else next_start
    return chunks
