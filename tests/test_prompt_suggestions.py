import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import security
from app.application import prompt_suggestions as ps
from app.infrastructure.database.supabase_db import db
from app.infrastructure.llm.prompt_manager import Entry
from app.main import app

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)


class Query:
    """Lo mínimo del cliente de Supabase que usa el módulo."""

    def __init__(self, store, table):
        self.store, self.table, self.filters, self.row = store, table, [], None

    def select(self, *_):
        return self

    def eq(self, column, value):
        self.filters.append(lambda r: r.get(column) == value)
        return self

    def gte(self, column, value):
        self.filters.append(lambda r: r[column] >= value)
        return self

    def lt(self, column, value):
        self.filters.append(lambda r: r[column] < value)
        return self

    def order(self, column, desc=False):
        self.sort = (column, desc)
        return self

    def limit(self, n):
        self.n = n
        return self

    def insert(self, row):
        self.row = row
        return self

    async def execute(self):
        rows = self.store.setdefault(self.table, [])
        if self.row is not None:
            rows.append({**self.row, "id": len(rows) + 1})
            return SimpleNamespace(data=[rows[-1]])
        found = [r for r in rows if all(f(r) for f in self.filters)]
        column, desc = getattr(self, "sort", ("created_at", False))
        found.sort(key=lambda r: r.get(column) or "", reverse=desc)
        return SimpleNamespace(data=found[: getattr(self, "n", None)])


@pytest.fixture
def store(monkeypatch):
    data = {"coach_response_feedback": []}
    monkeypatch.setattr(db, "client", SimpleNamespace(table=lambda name: Query(data, name)))
    seen = {}

    async def analyze(prompt_text, rows, coach_name):
        seen.update(prompt=prompt_text, rows=rows)
        return "RESUMEN\nContesta muy largo."

    async def lookup(key, sub=None):
        return Entry(content="compuesto", raw="Eres Central.", version="7")

    monkeypatch.setattr(ps, "_analyze", analyze)
    monkeypatch.setattr(ps.prompt_manager, "lookup", lookup)
    data["seen"] = seen
    yield data
    monkeypatch.setattr(db, "client", None)


def feedback(coach, rating, days_ago):
    return {"coach_id": coach, "user_rating": rating, "feedback_reasons": ["Muy larga"],
            "user_message": "¿Qué hago?", "assistant_response": "Mucho texto",
            "created_at": (NOW - timedelta(days=days_ago)).isoformat()}


def test_suggestion_uses_only_last_week_of_that_coach(store):
    store["coach_response_feedback"] += [
        feedback("normas_policiales", "dislike", 1), feedback("normas_policiales", "like", 3),
        feedback("normas_policiales", "dislike", 9), feedback("soft_skills", "dislike", 1)]
    created = asyncio.run(ps.generate("normas_policiales", kind="weekly", until=NOW))
    assert created["feedback_total"] == 2 and created["dislikes"] == 1 and created["prompt_version"] == "7"
    assert store["seen"]["prompt"] == "Eres Central."
    assert created["content"].startswith("Para pedírselo a Claude:")
    assert "prompt normas_policiales" in created["content"] and "Contesta muy largo." in created["content"]


def test_no_feedback_no_suggestion(store):
    assert asyncio.run(ps.generate("normas_policiales", until=NOW)) is None
    assert store.get("coach_prompt_suggestions", []) == []


def test_weekly_runs_once_per_week(store, monkeypatch):
    monkeypatch.setattr(ps, "_now", lambda: NOW)
    store["coach_response_feedback"] += [feedback("normas_policiales", "dislike", 1)]
    asyncio.run(ps.weekly_due())
    asyncio.run(ps.weekly_due())
    weekly = [s for s in store["coach_prompt_suggestions"] if s["kind"] == "weekly"]
    assert [s["coach_id"] for s in weekly] == ["normas_policiales"]


def user(**kw):
    base = dict(id="u", email="ana@x.com", metadata_role="admin")
    return security.CurrentUser(**{**base, **kw})


def test_only_the_super_user_sees_the_tray(store, monkeypatch):
    who = {}

    async def current():
        return who["user"]

    app.dependency_overrides[security.get_current_user] = current
    try:
        with TestClient(app) as client:
            who["user"] = user()
            assert client.get("/prompt-suggestions").status_code == 403
            who["user"] = user(global_role="super_admin")
            assert client.get("/prompt-suggestions").status_code == 200
            monkeypatch.setattr(security.settings, "VC_SUPER_USER_EMAILS", "otra@x.com, Ana@x.com")
            who["user"] = user()
            assert client.get("/prompt-suggestions").status_code == 200
            assert client.post("/prompt-suggestions/normas_policiales/generate").status_code == 404
    finally:
        app.dependency_overrides.clear()
    assert TestClient(app).get("/prompt-suggestions").status_code == 401
