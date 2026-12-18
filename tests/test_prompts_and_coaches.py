import asyncio
import json

import pytest

from app.application import coach_config
from app.application.coach_config import CoachDisabled, CoachNotFound, load_coach_config
from app.infrastructure.llm import prompt_manager
from app.infrastructure.llm.prompt_manager import Entry, PromptsUnavailable

CATALOG = {
    ("coach", "normas_policiales", None): Entry("Eres Central.", "Eres Central.", "1"),
    ("coach", "normas_policiales", "chat"): Entry("Eres Central.\nEn chat usa listas.", "En chat usa listas.", "1+1"),
    ("coach", "normas_policiales", "saludo_conocido"): Entry("x", "  Saluda por su nombre.  ", "1"),
    ("coach", "soft_skills", None): Entry("Eres Althea.", "Eres Althea.", "1"),
}


@pytest.fixture(autouse=True)
def fake_catalog(monkeypatch):
    calls = {"n": 0}

    async def fetch():
        calls["n"] += 1
        return dict(CATALOG)

    monkeypatch.setattr(prompt_manager, "_fetch_catalog", fetch)
    prompt_manager.invalidate()
    prompt_manager._cache.clear()
    yield calls
    prompt_manager.invalidate()
    prompt_manager._cache.clear()


def run(coro):
    return asyncio.run(coro)


def test_voice_uses_general_prompt_when_no_voice_variant():
    p = run(prompt_manager.get_coach_prompts("normas_policiales", "voz"))
    assert p.system_prompt == "Eres Central."
    assert p.greeting_known_user == "Saluda por su nombre."
    assert p.greeting_unknown_user is None


def test_chat_uses_chat_variant():
    p = run(prompt_manager.get_coach_prompts("normas_policiales", "chat"))
    assert p.system_prompt.endswith("En chat usa listas.")
    assert p.version == "1+1"


def test_catalog_is_cached(fake_catalog):
    run(prompt_manager.get_coach_prompts("normas_policiales", "voz"))
    run(prompt_manager.get_coach_prompts("soft_skills", "voz"))
    assert fake_catalog["n"] == 1


def test_missing_prompt_raises():
    with pytest.raises(PromptsUnavailable):
        run(prompt_manager.get_coach_prompts("coach_inexistente", "voz"))


def test_core_down_keeps_last_good_catalog(monkeypatch):
    run(prompt_manager.get_coach_prompts("normas_policiales", "voz"))

    async def boom():
        raise RuntimeError("CORE caído")

    monkeypatch.setattr(prompt_manager, "_fetch_catalog", boom)
    prompt_manager.invalidate()
    p = run(prompt_manager.get_coach_prompts("normas_policiales", "voz"))
    assert p.system_prompt == "Eres Central."


def test_althea_config_has_tools_and_guided_mode():
    cfg = run(load_coach_config("soft_skills", "voz"))
    assert cfg["mode"] == "guided"
    assert cfg["rag_enabled"] is False
    assert {t["name"] for t in cfg["tools"]} == {"reportar_estado", "guardar_sesion_json", "enviar_correo_resumen"}
    assert cfg["coach_name"] == "Althea"


def test_central_config_is_rag_without_tools():
    cfg = run(load_coach_config("normas_policiales", "voz"))
    assert cfg["mode"] == "rag" and cfg["rag_enabled"] is True and cfg["tools"] == []
    assert cfg["coach_name"] == "Central"


def test_unknown_and_disabled_coaches():
    with pytest.raises(CoachNotFound):
        run(load_coach_config("nope", "voz"))
    with pytest.raises(CoachDisabled):
        run(load_coach_config("soporte_tecnico", "voz"))


def test_tools_round_trip_to_chat_format():
    from app.application.sessions.althea_tools import to_chat_tools, tools_for

    chat = to_chat_tools(tools_for(["reportar_estado"]))
    assert chat[0]["type"] == "function" and chat[0]["function"]["name"] == "reportar_estado"
    json.dumps(chat)  # serializable
    assert coach_config  # módulo importa sin BD
