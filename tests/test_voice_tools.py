import asyncio
import json

from app.application.sessions.althea_tools import tools_for
from app.application.sessions.voice_session import VoiceSession


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


def make_session(tools=True, email="persona@empresa.com"):
    cfg = {
        "system_key": "soft_skills",
        "coach_name": "Althea",
        "system_prompt": "Eres Althea.",
        "tools": tools_for(["reportar_estado", "enviar_correo_resumen"]) if tools else [],
    }
    s = VoiceSession("s1", FakeWS(), user_id=None, coach_config=cfg, user_email=email)
    s.to_openai = []

    async def send_to_openai(msg):
        s.to_openai.append(msg)

    s.send_to_openai = send_to_openai
    s.is_connected_to_openai = lambda: True
    return s


def test_session_config_includes_tools_only_for_guided():
    assert "tools" in make_session(tools=True).session_config
    assert "tools" not in make_session(tools=False).session_config


def test_reportar_estado_sends_progress_and_waits_for_response_done():
    s = make_session()
    asyncio.run(s.handle_openai_message(json.dumps({
        "type": "response.function_call_arguments.done",
        "call_id": "c1",
        "name": "reportar_estado",
        "arguments": json.dumps({"estado": 3, "nombre_estado": "Repaso de Conceptos Clave"}),
    })))
    assert s.to_openai[0]["item"]["type"] == "function_call_output"
    assert not any(m["type"] == "response.create" for m in s.to_openai)
    state = [m for m in s.client_ws.sent if m["type"] == "session.state_change"][0]
    assert state["estado"] == 3 and state["progreso"] == 33

    asyncio.run(s.handle_openai_message(json.dumps({"type": "response.done", "response": {"status": "completed"}})))
    assert s.to_openai[-1] == {"type": "response.create"}


def test_email_always_goes_to_account_email(monkeypatch):
    sent = {}

    async def fake_send(correo, nombre, resumen_sesion, session_id=None):
        sent["to"] = correo
        return {"success": True, "message": "ok"}

    import app.application.sessions.althea_tools as tools_mod

    monkeypatch.setattr(tools_mod, "send_session_summary_email", fake_send)
    s = make_session()
    asyncio.run(s._run_tool_call("c2", "enviar_correo_resumen", json.dumps({
        "correo": "otra@persona.com", "nombre": "Ana", "resumen_sesion": {"usuario": {}, "sesion": {}, "resultados": {}},
    })))
    assert sent["to"] == "persona@empresa.com"
    assert any(m.get("type") == "function.executed" and m["success"] for m in s.client_ws.sent)
