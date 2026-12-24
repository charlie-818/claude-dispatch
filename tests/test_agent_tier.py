import asyncio
import json
from unittest.mock import AsyncMock

import pytest

import server as srv

TOKEN = "test-pane-token"
UUID = "PANE-UUID"


class AgentRequest:
    """Stand-in for an aiohttp request hitting the loopback agent broker."""

    def __init__(self, body=None, headers=None, remote="127.0.0.1", query=None):
        self.headers = headers or {}
        self.remote = remote
        self.query = query or {}
        self._body = body if body is not None else {}

    async def json(self):
        return self._body


@pytest.fixture
def tier_api(monkeypatch):
    monkeypatch.setattr(srv, "PANE_TOKENS", {TOKEN: UUID})
    monkeypatch.setattr(srv, "KNOWN_AGENTS", {UUID: "claude"})
    monkeypatch.setattr(srv.auth, "audit", lambda *a, **k: None)
    monkeypatch.setattr(srv, "_PANE_WRITES", set())
    pane = AsyncMock()
    pane.async_get_variable.return_value = "claude"
    monkeypatch.setattr(srv, "all_sessions", AsyncMock(return_value={UUID: pane}))
    monkeypatch.setattr(srv, "pane_text", AsyncMock(return_value="agent UI chrome"))
    monkeypatch.setattr(srv, "is_agent_pane", lambda *a, **k: True)
    return pane


# ── auth gate ────────────────────────────────────────────────────────────────

def test_rejects_non_loopback(tier_api):
    req = AgentRequest({"token": TOKEN, "model": "sonnet"}, remote="10.0.0.5")
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 403


def test_rejects_forwarded_headers(tier_api):
    req = AgentRequest({"token": TOKEN, "model": "sonnet"},
                       headers={"X-Forwarded-For": "1.2.3.4"})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 403


def test_rejects_missing_token(tier_api):
    req = AgentRequest({"model": "sonnet"})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 401


def test_rejects_unknown_token(tier_api):
    req = AgentRequest({"token": "not-a-real-token", "model": "sonnet"})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 401


# ── allowlist ────────────────────────────────────────────────────────────────

def test_rejects_bad_model(tier_api):
    req = AgentRequest({"token": TOKEN, "model": "gpt-not-a-claude-model"})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 400


def test_rejects_ultracode_effort(tier_api):
    req = AgentRequest({"token": TOKEN, "effort": "ultracode"})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 400


def test_rejects_empty_body(tier_api):
    req = AgentRequest({"token": TOKEN})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 400


def test_accepts_allowlisted_model_and_effort(tier_api, monkeypatch):
    monkeypatch.setattr(srv, "_agent_tier_fire", AsyncMock())
    req = AgentRequest({"token": TOKEN, "model": "sonnet", "effort": "high"})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 202
    assert json.loads(resp.text) == {"queued": True}


# ── own-pane resolution ──────────────────────────────────────────────────────

def test_ignores_uuid_in_body_uses_token_pane(tier_api, monkeypatch):
    fired = {}

    async def fake_fire(uuid, model, effort, resume):
        fired["uuid"] = uuid

    monkeypatch.setattr(srv, "_agent_tier_fire", fake_fire)
    req = AgentRequest({"token": TOKEN, "model": "sonnet", "uuid": "SOME-OTHER-PANE"})
    resp = asyncio.run(srv.agent_tier_set(req))
    assert resp.status == 202
    assert fired["uuid"] == UUID


def test_get_tier_resolves_own_pane(tier_api, monkeypatch):
    monkeypatch.setattr(srv, "read_fleet_files",
                        lambda: {UUID: {"model": "Claude Sonnet 4.5", "effort": "high"}})
    req = AgentRequest({"token": TOKEN})
    resp = asyncio.run(srv.agent_tier_get(req))
    assert resp.status == 200
    assert json.loads(resp.text) == {"model": "Claude Sonnet 4.5", "effort": "high"}


def test_get_tier_nulls_when_no_record(tier_api, monkeypatch):
    monkeypatch.setattr(srv, "read_fleet_files", lambda: {})
    req = AgentRequest({"token": TOKEN})
    resp = asyncio.run(srv.agent_tier_get(req))
    assert json.loads(resp.text) == {"model": None, "effort": None}


# ── queue-then-fire ordering ─────────────────────────────────────────────────

def test_fire_waits_for_idle_then_applies_in_order(tier_api, monkeypatch):
    calls = []
    pane = tier_api
    state = {"busy_polls": 2}            # busy twice, then idle

    def fleet_files():
        return {UUID: {"state": "working", "transcript": "/tmp/t.jsonl"}}

    def detect_running(provider, text, transcript):
        state["busy_polls"] -= 1
        return state["busy_polls"] >= 0  # busy twice, then idle (False)

    async def fake_set_model(s, name):
        calls.append(("model", name))

    async def fake_set_effort(s, level):
        calls.append(("effort", level))

    async def fake_send(s, text, provider):
        calls.append(("resume", text))

    monkeypatch.setattr(srv, "read_fleet_files", fleet_files)
    monkeypatch.setattr(srv, "detect_running", detect_running)
    monkeypatch.setattr(srv, "_set_model", fake_set_model)
    monkeypatch.setattr(srv, "_set_effort", fake_set_effort)
    monkeypatch.setattr(srv, "_send_provider_text", fake_send)
    monkeypatch.setattr(srv.asyncio, "sleep", AsyncMock())

    asyncio.run(srv._agent_tier_fire(UUID, "sonnet", "high", "keep going"))

    assert calls == [("model", "sonnet"), ("effort", "high"), ("resume", "keep going")]
    assert UUID not in srv._PANE_WRITES          # released after firing


def test_fire_skips_pane_already_locked_by_a_ui_write(tier_api, monkeypatch):
    """If _PANE_WRITES already holds this uuid, _agent_tier_fire must not fire
    into it concurrently — it should keep polling instead."""
    srv._PANE_WRITES.add(UUID)
    attempts = {"n": 0}

    def fleet_files():
        attempts["n"] += 1
        if attempts["n"] >= 2:
            srv._PANE_WRITES.discard(UUID)
        return {UUID: {"state": "idle", "transcript": ""}}

    fired = AsyncMock()
    monkeypatch.setattr(srv, "read_fleet_files", fleet_files)
    monkeypatch.setattr(srv, "_set_model", fired)
    monkeypatch.setattr(srv, "_set_effort", AsyncMock())
    monkeypatch.setattr(srv.asyncio, "sleep", AsyncMock())

    asyncio.run(srv._agent_tier_fire(UUID, "sonnet", None, None))

    assert attempts["n"] >= 2
    fired.assert_awaited_once()
    assert fired.await_args.args[1] == "sonnet"


def test_fire_gives_up_after_session_ended(tier_api, monkeypatch):
    monkeypatch.setattr(srv, "read_fleet_files", lambda: {UUID: {"state": "ended"}})
    model_call = AsyncMock()
    monkeypatch.setattr(srv, "_set_model", model_call)
    monkeypatch.setattr(srv.asyncio, "sleep", AsyncMock())

    asyncio.run(srv._agent_tier_fire(UUID, "sonnet", None, None))

    model_call.assert_not_awaited()
