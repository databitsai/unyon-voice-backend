import asyncio
import io

import fakeredis
import httpx
import pytest
from docx import Document
from pypdf import PdfReader, PdfWriter
from fastapi.testclient import TestClient

from app.api import security
from app.api.routes import knowledge as knowledge_routes
from app.application.knowledge import Conflict, KnowledgeService
from app.infrastructure.knowledge.chunking import chunk_text
from app.infrastructure.knowledge.redis_store import KnowledgeStore
from app.infrastructure.knowledge.text_extraction import extract_text
from app.infrastructure.knowledge.unyon_ocr import UnyonOcr
from app.main import app


async def fake_embed(texts):
    return [[0.1, 0.2, 0.3] for _ in texts]


def make_service():
    r = fakeredis.FakeAsyncRedis()
    store = KnowledgeStore("redis://test", "normas_policiales", redis=r)

    async def no_index():
        return None

    store.ensure_index = no_index  # fakeredis no tiene RediSearch
    return KnowledgeService(store, fake_embed), r


def run(coro):
    return asyncio.run(coro)


def test_chunking_overlaps_and_keeps_short_text():
    assert chunk_text("hola mundo") == ["hola mundo"]
    words = " ".join(f"palabra{i}" for i in range(600))
    chunks = chunk_text(words)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)
    assert chunks[0].split()[-1] in chunks[1]  # solapamiento


def test_extract_docx_and_txt():
    doc = Document()
    doc.add_paragraph("Artículo 1. Uso de la fuerza.")
    buf = io.BytesIO()
    doc.save(buf)
    assert "Uso de la fuerza" in extract_text("ley.docx", buf.getvalue())
    assert extract_text("nota.txt", "Protocolo ñandú".encode("utf-8")) == "Protocolo ñandú"


def test_category_and_text_document_go_to_rag_and_delete_removes_chunks():
    svc, r = make_service()

    async def flow():
        cat = await svc.create_category("Protocolos", "admin@x.com")
        with pytest.raises(Conflict):
            await svc.create_category("protocolos", "admin@x.com")
        doc = await svc.register_text("Detención", "texto " * 400, cat["id"], "admin@x.com")
        await svc.process(doc["id"], text="texto " * 400)
        saved = await svc.store.get_document(doc["id"])
        assert saved["status"] == "ready" and saved["chunks"] >= 2
        keys = [k async for k in r.scan_iter(match="doc:kb:*")]
        assert len(keys) == saved["chunks"]
        chunk = await r.hgetall(keys[0])
        assert chunk[b"source_file"] == b"Detenci\xc3\xb3n"
        assert chunk[b"category_id"] == cat["id"].encode()

        cats = await svc.list_categories()
        assert cats[0]["documents"] == 1
        with pytest.raises(Conflict):
            await svc.delete_category(cat["id"], delete_documents=False)

        # mover a "sin categoría" cambia también los chunks
        await svc.move_document(doc["id"], None)
        assert (await r.hget(keys[0], "category_id")) == b""

        res = await svc.delete_document(doc["id"])
        assert res["deleted_chunks"] == saved["chunks"]
        assert [k async for k in r.scan_iter(match="doc:kb:*")] == []
        assert await svc.list_documents() == []
        await svc.delete_category(cat["id"], delete_documents=False)
        assert await svc.list_categories() == []

    run(flow())


def test_delete_category_with_documents_removes_them_from_rag():
    svc, r = make_service()

    async def flow():
        cat = await svc.create_category("Leyes", "a@x.com")
        doc = await svc.register_text("Ley", "contenido de la ley " * 10, cat["id"], "a@x.com")
        await svc.process(doc["id"], text="contenido de la ley " * 10)
        res = await svc.delete_category(cat["id"], delete_documents=True)
        assert res["deleted_documents"] == 1 and res["deleted_chunks"] >= 1
        assert [k async for k in r.scan_iter(match="doc:*")] == []

    run(flow())


def test_existing_documents_are_listed_and_can_be_deleted():
    svc, r = make_service()

    async def flow():
        for i in range(3):
            await r.hset(f"doc:old{i}", mapping={"source_file": "Reglamento.pdf", "file_type": "pdf", "content": "x"})
        await r.hset("doc:other", mapping={"source_file": "Manual.docx", "file_type": "docx", "content": "y"})
        docs = await svc.list_documents()
        by_name = {d["filename"]: d for d in docs}
        assert by_name["Reglamento.pdf"]["chunks"] == 3 and by_name["Reglamento.pdf"]["legacy"] is True
        assert (await svc.list_documents("none"))[0]["category_id"] is None
        await svc.delete_document(by_name["Reglamento.pdf"]["id"])
        assert await r.exists("doc:old0") == 0
        assert await r.exists("doc:other") == 1
        # no se vuelven a registrar
        assert [d["filename"] for d in await svc.list_documents()] == ["Manual.docx"]

    run(flow())


def test_empty_pdf_text_is_marked_empty():
    svc, _ = make_service()

    async def flow():
        doc = await svc.register_text("vacío", "algo", None, "a@x.com")
        await svc.process(doc["id"], text="   ")
        assert (await svc.store.get_document(doc["id"]))["status"] == "empty"

    run(flow())


def test_routes_require_session_and_admin():
    client = TestClient(app)
    assert client.get("/knowledge/normas_policiales/categories").status_code == 401

    async def not_admin():
        return security.CurrentUser(id="u1", email="u@x.com", metadata_role="usuario")

    app.dependency_overrides[security.get_current_user] = not_admin
    try:
        assert client.get("/knowledge/normas_policiales/categories").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_routes_work_for_admin():
    svc, _ = make_service()

    async def admin():
        return security.CurrentUser(id="a1", email="a@x.com", metadata_role="administrador")

    app.dependency_overrides[security.get_current_user] = admin
    app.dependency_overrides[knowledge_routes.get_service] = lambda: svc
    try:
        client = TestClient(app)
        cat = client.post("/knowledge/normas_policiales/categories", json={"name": "Protocolos"}).json()
        up = client.post(
            "/knowledge/normas_policiales/documents",
            files={"file": ("nota.txt", "Protocolo de detención " * 30, "text/plain")},
            data={"category_id": cat["id"]},
        )
        assert up.status_code == 202
        bad = client.post(
            "/knowledge/normas_policiales/documents", files={"file": ("x.exe", b"MZ", "application/octet-stream")}
        )
        assert bad.status_code == 422
        docs = client.get(f"/knowledge/normas_policiales/documents?category_id={cat['id']}").json()["items"]
        assert len(docs) == 1 and docs[0]["status"] == "ready"
        assert client.delete(f"/knowledge/normas_policiales/documents/{docs[0]['id']}").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_admin_role_rules():
    assert security.CurrentUser("1", "a", metadata_role="admin").is_admin
    assert security.CurrentUser("1", "a", global_role="super_admin").is_admin
    assert security.CurrentUser("1", "a", is_super_admin=True).is_admin
    assert not security.CurrentUser("1", "a", metadata_role="auditor").is_admin
    assert security.CurrentUser("1", "a", metadata_role="auditor").is_auditor


def scanned_pdf(pages):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _process_scanned(ocr, pages):
    svc, _ = make_service()
    svc.ocr = ocr

    async def flow():
        data = scanned_pdf(pages)
        doc = await svc.register_file("ap04.pdf", data, None, "admin@x.com")
        await svc.process(doc["id"], data=data)
        return await svc.store.get_document(doc["id"])

    return run(flow())


def test_scanned_pdf_is_read_with_ocr_in_batches():
    sizes = []

    async def handler(request):
        assert request.headers["X-API-Key"] == "llave" and request.url.params["native_text"] == "0"
        body = await request.aread()
        pdf = body[body.index(b"%PDF"):body.rindex(b"%%EOF") + 5]
        count = len(PdfReader(io.BytesIO(pdf)).pages)
        sizes.append(count)
        return httpx.Response(200, json={"paddle": {"pages": [
            {"page": n, "text": "Cámaras corporales, texto leído por OCR"} for n in range(1, count + 1)]}})

    doc = _process_scanned(UnyonOcr("https://ocr.test/", "llave", httpx.MockTransport(handler)), 7)
    assert sorted(sizes) == [2, 5]
    assert doc["status"] == "ready" and doc["error"] is None and doc["characters"] > 200


def test_pages_ocr_could_not_read_are_reported():
    def handler(request):
        if b"/Count 5" in request.content:
            return httpx.Response(500)
        return httpx.Response(200, json={"paddle": {"pages": [{"page": 1, "text": "Única página legible"}]}})

    doc = _process_scanned(UnyonOcr("https://ocr.test", "llave", httpx.MockTransport(handler)), 6)
    assert doc["status"] == "ready"
    assert doc["error"].startswith("5 de 6 páginas sin texto") and "1, 2, 3, 4, 5" in doc["error"]


def test_scanned_pdf_without_text_is_empty():
    down = UnyonOcr("https://ocr.test", "llave", httpx.MockTransport(lambda r: httpx.Response(503)))
    assert _process_scanned(down, 2)["status"] == "empty"
    assert _process_scanned(None, 2)["status"] == "empty"
