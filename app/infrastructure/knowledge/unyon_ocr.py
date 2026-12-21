"""OCR de páginas escaneadas con el servicio de OCR de Unyon (PaddleOCR en Cloud Run).

Solo se mandan las páginas sin texto, en PDFs chicos. Llave: header X-API-Key con el token
del cliente "voice" (Secret Manager VC_OCR_API_KEY).
"""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Dict, List, Optional

import httpx
from pypdf import PdfReader, PdfWriter

logger = logging.getLogger(__name__)

PAGES_PER_REQUEST = 5
PARALLEL_REQUESTS = 2
TIMEOUT_SECONDS = 600


def _subset(pdf: bytes, pages: List[int]) -> bytes:
    reader, writer = PdfReader(io.BytesIO(pdf)), PdfWriter()
    for number in pages:
        writer.add_page(reader.pages[number - 1])
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class UnyonOcr:
    def __init__(self, url: str, api_key: str, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self._url = url.strip().rstrip("/") + "/ocr"
        self._headers = {"X-API-Key": api_key.strip()}
        self._transport = transport

    async def ocr_pages(self, pdf: bytes, pages: List[int]) -> Dict[int, str]:
        """Texto de las páginas pedidas (1 = primera). Las que no se pudieron leer no vienen."""
        texts: Dict[int, str] = {}
        limit = asyncio.Semaphore(PARALLEL_REQUESTS)

        async def read(client: httpx.AsyncClient, batch: List[int]) -> None:
            async with limit:
                try:
                    content = await asyncio.to_thread(_subset, pdf, batch)
                    res = await client.post(
                        self._url,
                        params={"native_text": "0"},
                        files={"file": ("paginas.pdf", content, "application/pdf")},
                        headers=self._headers,
                    )
                    res.raise_for_status()
                    items = (res.json().get("paddle") or {}).get("pages") or []
                except Exception as e:  # noqa: BLE001
                    detail = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
                    logger.warning("OCR falló en %d páginas: %s", len(batch), detail)
                    return
            for item in items:
                position = int(item.get("page", 0))
                text = str(item.get("text") or "").strip()
                if text and 1 <= position <= len(batch):
                    texts[batch[position - 1]] = text

        timeout = httpx.Timeout(TIMEOUT_SECONDS, connect=15)
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            await asyncio.gather(
                *(read(client, pages[i:i + PAGES_PER_REQUEST]) for i in range(0, len(pages), PAGES_PER_REQUEST))
            )
        return texts
