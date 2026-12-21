"""Texto plano de un archivo subido al Knowledge (PDF, Word .docx, texto)."""

from __future__ import annotations

import io
from typing import List

from docx import Document as DocxDocument
from pypdf import PdfReader

SUPPORTED_EXTENSIONS = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
}


class UnsupportedFileError(ValueError):
    """El tipo de archivo no se puede cargar al Knowledge."""


def extension_of(filename: str) -> str:
    dot = filename.rfind(".")
    return filename[dot:].lower() if dot >= 0 else ""


def extract_pdf_pages(data: bytes) -> List[str]:
    """Texto de cada página; las escaneadas salen vacías o casi vacías."""
    return [(page.extract_text() or "").strip() for page in PdfReader(io.BytesIO(data)).pages]


def extract_text(filename: str, data: bytes) -> str:
    ext = extension_of(filename)
    if ext == ".pdf":
        return "\n".join(extract_pdf_pages(data)).strip()
    if ext == ".docx":
        document = DocxDocument(io.BytesIO(data))
        blocks = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    blocks.append(" | ".join(cells))
        return "\n".join(blocks).strip()
    if ext in (".txt", ".md"):
        for encoding in ("utf-8-sig", "latin-1"):
            try:
                return data.decode(encoding).strip()
            except UnicodeDecodeError:
                continue
    raise UnsupportedFileError(
        f"Tipo de archivo no soportado ({ext or 'sin extensión'}). Usa: {', '.join(SUPPORTED_EXTENSIONS)}"
    )
