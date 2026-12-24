import asyncio

import pytest

import server as srv

UUID = "PANE-UUID"
TP = "/fake/transcript/path.jsonl"


def row(state="idle", provider="claude", tier_model="sonnet", tier_effort="low",
        name="Test Session", prompts=0, sid="sid-1", ctx=0, prompt=None):
    return {
        "uuid": UUID, "state": state, "provider": provider,
        "model": tier_model, "effort": tier_effort, "name": name,
        "prompts": prompts, "sid": sid, "ctx": ctx, "prompt": prompt,
    }


@pytest.fixture(autouse=True)
def clean_state(monkeypatch, tmp_path):
    srv._route_state.clear()
    ops_store = {}
    monkeypatch.setattr(srv, "_ROUTE_LOG", tmp_path / "route.log")
    monkeypatch.setattr(srv, "_OPS", ops_store)
    monkeypatch.setattr(srv, "_TP_BY_UUID", {UUID: TP})
    monkeypatch.setattr(srv, "_bga_notes", lambda path: {})
    monkeypatch.setattr(srv, "_ROUTE_MODE", "log")
    ops_store[TP] = {"res": [], "apierr": 0.0}
    return ops_store


def tick(r, now):
    asyncio.run(srv._route_eval(UUID, r, now))


def err_res(n, tool="Bash", arg="pytest"):
    return [{"ts": 0, "tool": tool, "arg": arg, "cls": "err"} for _ in range(n)]


def test_sustained_thrash_produces_one_would_line(clean_state):
    ops_store = clean_state
    now = 1000.0
    tick(row(), now)  # seed track

    ops_store[TP]["res"] = err_res(3)
    now += 1
    tick(row(), now)              # cand set, not yet confirmed
    now += srv.router.CONFIRM + 1
    tick(row(), now)              # EPISODE + WOULD fire here

    text = srv._ROUTE_LOG.read_text()
    lines = text.strip().splitlines()
    would_lines = [l for l in lines if " WOULD " in l]
    assert len(would_lines) == 1
    assert f"uuid={UUID}" in would_lines[0]

    # staying stuck shouldn't refire WOULD (armed is now False)
    now += 1
    tick(row(), now)
    text = srv._ROUTE_LOG.read_text()
    assert len([l for l in text.strip().splitlines() if " WOULD " in l]) == 1


def test_codex_provider_row_writes_nothing(clean_state):
    ops_store = clean_state
    now = 1000.0
    tick(row(provider="codex"), now)

    ops_store[TP]["res"] = err_res(3)
    now += 1
    tick(row(provider="codex"), now)
    now += srv.router.CONFIRM + 1
    tick(row(provider="codex"), now)

    assert not srv._ROUTE_LOG.exists() or srv._ROUTE_LOG.read_text() == ""
    assert UUID not in srv._route_state


def test_clean_row_writes_nothing_beyond_episode_recovered(clean_state):
    now = 1000.0
    tick(row(), now)  # seed

    now += 1
    tick(row(), now)
    now += 1
    tick(row(), now)

    assert not srv._ROUTE_LOG.exists() or srv._ROUTE_LOG.read_text() == ""

    text = srv._ROUTE_LOG.read_text() if srv._ROUTE_LOG.exists() else ""
    assert " WOULD " not in text
