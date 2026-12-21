from fastapi.testclient import TestClient

from types import SimpleNamespace

import pytest

from app.api import security
from app.api.routes import realtime
from app.infrastructure.database.supabase_db import db
from app.main import app

AUTH = ["unyon-auth", "token-ana"]


@pytest.fixture
def ana(monkeypatch):
    """Sesión de Ana: solo 'token-ana' es válido."""
    async def verify(token):
        return SimpleNamespace(id="ana", email="ana@x.com") if token == "token-ana" else None

    monkeypatch.setattr(security, "verify_token", verify)
    monkeypatch.setattr(realtime, "verify_token", verify)


@pytest.fixture
def history(monkeypatch):
    async def by_id(cid):
        owner = {1: "ana", 2: "beto"}.get(cid)
        return owner and {"id": cid, "user_id": owner, "session_id": "s", "title": "t",
                          "created_at": "2026-12-01", "updated_at": "2026-12-01"}

    async def listing(user_id, *_):
        return []

    async def messages(*_):
        return []

    monkeypatch.setattr(db, "get_conversation_by_id", by_id)
    monkeypatch.setattr(db, "get_conversation_messages", messages)
    monkeypatch.setattr(db, "get_user_conversations", listing)


def test_health_and_coaches():
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200 and r.json()["status"] == "ok"
        keys = [c["system_key"] for c in client.get("/coaches").json()["coaches"]]
        assert keys[:2] == ["normas_policiales", "soft_skills"]


def test_ws_rejects_unknown_and_disabled_coach(ana):
    with TestClient(app) as client:
        with client.websocket_connect("/ws?system_key=nope", subprotocols=AUTH) as ws:
            assert ws.receive_json()["code"] == "coach_not_found"
        with client.websocket_connect("/ws/chat?system_key=coach_comercial", subprotocols=AUTH) as ws:
            assert ws.receive_json()["code"] == "coach_disabled"


@pytest.mark.parametrize("path", ["/ws", "/ws/chat"])
@pytest.mark.parametrize("protocols", [None, ["unyon-auth", "token-falso"]])
def test_ws_requires_valid_session_and_ignores_user_id(ana, path, protocols):
    with TestClient(app) as client:
        url = f"{path}?system_key=normas_policiales&user_id=ana"
        with client.websocket_connect(url, subprotocols=protocols) as ws:
            assert ws.receive_json()["code"] == "session_required"


def test_ws_uses_the_user_of_the_token(ana, monkeypatch):
    seen = {}

    async def config(*_):
        return {"prompt_version": "x"}

    async def create(_ws, user_id, _config):
        seen["user_id"] = user_id
        raise ValueError("alto")

    monkeypatch.setattr(realtime, "load_coach_config", config)
    monkeypatch.setattr(realtime.session_manager, "create_session", create)
    with TestClient(app) as client:
        with client.websocket_connect("/ws?system_key=normas_policiales&user_id=beto", subprotocols=AUTH) as ws:
            assert ws.accepted_subprotocol == "unyon-auth"
            ws.receive_json()
    assert seen["user_id"] == "ana"


def test_history_is_only_for_its_owner(ana, history, monkeypatch):
    with TestClient(app) as client:
        monkeypatch.setattr(db, "client", object())
        h = {"Authorization": "Bearer token-ana"}
        assert client.get("/conversations/1").status_code == 401
        assert client.get("/users/ana/conversations").status_code == 401
        assert client.get("/conversations/1", headers={"Authorization": "Bearer otro"}).status_code == 401
        assert client.get("/conversations/1", headers=h).status_code == 200
        assert client.get("/conversations/2", headers=h).status_code == 404
        assert client.get("/conversations/99", headers=h).status_code == 404
        assert client.get("/users/ana/conversations", headers=h).status_code == 200
        assert client.get("/users/beto/conversations", headers=h).status_code == 403
        monkeypatch.setattr(db, "client", None)


def test_diagnostic_routes_require_admin():
    with TestClient(app) as client:
        assert client.get("/sessions").status_code == 401
        assert client.post("/prompts/reload").status_code == 401
        assert client.post("/rag/query", json={"query": "x"}).status_code == 401
