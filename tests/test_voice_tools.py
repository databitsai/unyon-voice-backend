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
    def names(session):
        return {t["name"] for t in session.session_config["tools"]}

    assert names(make_session(tools=True)) == {"reportar_estado", "enviar_correo_resumen", "wait_for_user"}
    assert names(make_session(tools=False)) == {"wait_for_user"}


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


def heard(session, *events):
    """Pasa eventos de OpenAI a la sesión y espera a que se guarde lo pendiente."""
    saved = []

    async def save(role, content):
        saved.append((role, content))

    session.save_message_to_db = save

    async def flow():
        for event in events:
            await session.handle_openai_message(json.dumps(event))
        await asyncio.gather(*session._save_tasks)

    asyncio.run(flow())
    return saved


def transcription(text):
    return {"type": "conversation.item.input_audio_transcription.completed", "item_id": "i1", "transcript": text}


def shown(session):
    return [m["transcript"] for m in session.client_ws.sent if m["type"] == "user.transcript"]


def quiet_session():
    s = make_session(tools=False)
    s.coach_config["rag_enabled"] = False
    return s


def test_tv_audio_is_neither_answered_nor_saved():
    s = quiet_session()
    saved = heard(
        s,
        transcription("Estoy viendo toda la televisión."),
        {"type": "response.function_call_arguments.done", "call_id": "c1", "name": "wait_for_user", "arguments": "{}"},
        {"type": "response.done", "response": {"status": "completed"}},
    )
    assert saved == [] and shown(s) == [""]
    assert [m["type"] for m in s.to_openai] == ["response.create", "conversation.item.create"]


def test_real_question_is_shown_before_the_answer_and_saved_in_order():
    s = quiet_session()
    saved = heard(
        s,
        transcription("¿Cómo hago una detención?"),
        {"type": "response.output_audio_transcript.delta", "delta": "Primero", "response_id": "r1"},
        {"type": "response.output_audio_transcript.done", "transcript": "Primero…", "response_id": "r1"},
        {"type": "response.done", "response": {"status": "completed"}},
    )
    assert saved == [("user", "¿Cómo hago una detención?"), ("assistant", "Primero…")]
    types = [m["type"] for m in s.client_ws.sent]
    assert types.index("user.transcript") < types.index("assistant.transcript.delta")


def test_interrupted_answer_keeps_what_the_user_said():
    s = quiet_session()
    saved = heard(s, transcription("Espera, otra cosa"), {"type": "response.done", "response": {"status": "cancelled"}})
    assert saved == [("user", "Espera, otra cosa")]


def test_noise_is_ignored_but_short_answers_are_not():
    noise = quiet_session()
    assert heard(noise, transcription("...")) == []
    assert noise.to_openai == [] and shown(noise) == [""]
    yes = quiet_session()
    heard(yes, transcription("Sí."))
    assert yes.to_openai == [{"type": "response.create"}]


def test_rejected_config_is_retried_once_with_the_basic_one():
    s = quiet_session()
    assert s.session_config["reasoning"] == {"effort": "low"}
    assert s.session_config["audio"]["input"]["noise_reduction"] == {"type": "far_field"}
    error = {"type": "error", "error": {"message": "unknown parameter"}}
    heard(s, error, error)
    updates = [m["session"] for m in s.to_openai if m["type"] == "session.update"]
    assert len(updates) == 1
    assert "reasoning" not in updates[0] and "noise_reduction" not in updates[0]["audio"]["input"]
    assert updates[0]["audio"]["input"]["transcription"] == {"model": "gpt-4o-transcribe", "language": "es"}


def test_empty_knowledge_skips_the_search(monkeypatch):
    from app.infrastructure.rag import redis_search

    class Index:
        async def info(self):
            return {"num_docs": "0"}

    class Client:
        def ft(self, _):
            return Index()

    async def client(_):
        return Client()

    async def embedding(_):
        raise AssertionError("no debe pedir embedding")

    monkeypatch.setattr(redis_search, "get_redis_client", client)
    monkeypatch.setattr(redis_search, "generate_embedding", embedding)
    monkeypatch.setattr(redis_search, "_index_sizes", {})
    assert asyncio.run(redis_search.get_rag_context("¿qué dice la ley?", redis_url="redis://x")) is None


def test_rag_context_passes_full_chunks_and_lower_threshold(monkeypatch):
    from app.infrastructure.rag import redis_search
    """Los artículos largos no se cortan a la mitad y el umbral viene del coach."""
    seen = {}

    async def fake_search(query, top_k, min_score, system_key=None, redis_url=None):
        seen["min_score"] = min_score
        return [{"content": "A" * 950 + " escombros", "source_file": "Reglamento.pdf", "score": 0.29}]

    monkeypatch.setattr(redis_search, "search_documents", fake_search)
    ctx = asyncio.run(redis_search.get_rag_context("veo que tiran escombros", min_score=0.25))
    assert seen["min_score"] == 0.25
    assert "escombros" in ctx
    assert "cita la ley y el artículo" in ctx
