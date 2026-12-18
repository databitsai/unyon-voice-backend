from fastapi.testclient import TestClient

from app.main import app


def test_health_and_coaches():
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200 and r.json()["status"] == "ok"
        keys = [c["system_key"] for c in client.get("/coaches").json()["coaches"]]
        assert keys[:2] == ["normas_policiales", "soft_skills"]


def test_ws_rejects_unknown_and_disabled_coach():
    with TestClient(app) as client:
        with client.websocket_connect("/ws?system_key=nope") as ws:
            assert ws.receive_json()["code"] == "coach_not_found"
        with client.websocket_connect("/ws/chat?system_key=coach_comercial") as ws:
            assert ws.receive_json()["code"] == "coach_disabled"
