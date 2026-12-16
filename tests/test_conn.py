"""Connection liveness + outage attribution: connlog.py and the server side of
the phone's heartbeat watchdog (/ws/fleet, /ws/pane, /api/connlog, build stamp)."""
import asyncio
import hashlib
import json
import types
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import connlog
import server as srv


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "conn.log"
    monkeypatch.setattr(connlog, "LOG_PATH", path)
    monkeypatch.setattr(connlog, "ALIVE_PATH", tmp_path / ".conn_alive")
    return path


def events(path):
    return [json.loads(ln) for ln in path.read_text().splitlines()]


# ── connlog ─────────────────────────────────────────────────────────────────

def test_log_event_is_timestamped_jsonl(log):
    connlog.log_event("ws_close", ch="fleet", why="reset", skip=None, now=1700000000.5)
    (e,) = events(log)
    assert e["ev"] == "ws_close" and e["ch"] == "fleet" and e["why"] == "reset"
    assert e["t"] == 1700000000.5
    assert e["ts"].startswith(time.strftime("%Y-%m-%dT", time.localtime(1700000000)))
    assert "skip" not in e, "None fields are dropped, not written as null"


def test_log_rotates_past_cap(log, monkeypatch):
    monkeypatch.setattr(connlog, "MAX_BYTES", 50)
    for i in range(5):
        connlog.log_event("loop_stall", lag_s=i)
    assert log.with_name("conn.log.1").exists()
    kept = [e["lag_s"] for e in connlog.read_events()]
    # one old generation is kept: the newest events survive, in order
    assert kept == sorted(kept) and kept[-1] == 4 and 0 not in kept


def test_alive_stamp_roundtrip(log):
    assert connlog.read_alive() is None
    connlog.stamp_alive(now=123.5)
    assert connlog.read_alive() == 123.5


T = 1_700_000_000.0


def ev(name, t, **kw):
    return {"ev": name, "t": t, "ts": f"t{int(t - T)}", **kw}


@pytest.mark.parametrize("evs,outage,want", [
    ([ev("server_start", T + 20, gap_s=300)], {}, "server"),
    # server came back long after the phone did give up; its gap covers the window
    ([ev("server_start", T + 900, gap_s=1000)], {}, "server"),
    ([ev("loop_stall", T + 10, lag_s=12.0)], {}, "server"),
    ([ev("loop_stall", T + 10, lag_s=2.5)], {"ping_fail": 2}, "network"),
    ([ev("ts_state", T + 5, state="Starting", online=False)], {}, "tailscale"),
    ([ev("ts_cli", T + 5, ok=False, err="timeout")], {"ping_fail": 1}, "tailscale"),
    ([ev("ts_state", T + 5, state="Running", online=True)], {"offline": True}, "network"),
    ([], {"ping_ok": 3}, "network"),
    ([], {"ping_fail": 3}, "network"),
    ([], {}, "unknown"),
    # evidence well outside the window is not blamed
    ([ev("server_start", T - 3600, gap_s=60)], {}, "unknown"),
])
def test_attribute(evs, outage, want):
    verdict, why = connlog.attribute(evs, T, T + 60, outage)
    assert verdict == want, why
    assert why


def test_attribute_prefers_server_over_tailscale():
    evs = [ev("ts_state", T + 5, state="Stopped", online=False),
           ev("server_start", T + 30, gap_s=200)]
    assert connlog.attribute(evs, T, T + 60)[0] == "server"


def test_report_lists_attributed_outages():
    evs = [ev("ts_state", T + 5, state="NeedsLogin", online=False,
              prev_state="Running", prev_online=True),
           ev("client_outage", T + 70, ch="pane", cause="stale",
              lost_at=T, back_at=T + 60)]
    lines = connlog.report(evs, now=T + 100, hours=1)
    assert any("TS" in ln and "Running→NeedsLogin" in ln for ln in lines)
    assert any("OUTAGE" in ln and "TAILSCALE" in ln for ln in lines)


# ── build stamp ─────────────────────────────────────────────────────────────

def test_stamp_build_writes_the_file_hash_into_head():
    raw = b"<!doctype html>\n<html><head>\n<title>x</title></head></html>"
    out = srv._stamp_build(raw)
    want = hashlib.sha256(raw).hexdigest()[:12]
    assert f'<meta name="dispatch-build" content="{want}">'.encode() in out
    assert out.index(b"dispatch-build") < out.index(b"<title>")


def test_served_shell_build_matches_ping_and_etag():
    raw, _ = srv._index_bytes()
    assert f'content="{srv._build_id()}"'.encode() in raw


# ── sockets ─────────────────────────────────────────────────────────────────

@pytest.fixture
def fast(monkeypatch, log):
    monkeypatch.setattr(srv, "authed", lambda request: True)
    monkeypatch.setattr(srv, "WS_HB_EVERY", 0.05)
    monkeypatch.setattr(srv, "POLL", 0.01)

    async def build_fleet():
        return [], {}
    monkeypatch.setattr(srv, "build_fleet", build_fleet)
    monkeypatch.setattr(srv.vault, "pending_count", lambda: 0)
    return log


async def _client(*routes):
    app = web.Application()
    for path, h in routes:
        app.router.add_route("*", path, h)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


async def _wait_for(pred, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


async def test_fleet_socket_heartbeats_and_logs_close(fast):
    client = await _client(("/ws/fleet", srv.ws_fleet))
    try:
        ws = await client.ws_connect("/ws/fleet")
        hb = None
        for _ in range(20):
            d = json.loads((await ws.receive(timeout=2)).data)
            if "hb" in d:
                hb = d
                break
        assert hb is not None, "no heartbeat frame on /ws/fleet"
        assert "age" in hb
        await ws.close()
        assert await _wait_for(lambda: fast.exists() and any(
            e["ev"] == "ws_close" for e in events(fast)))
        opened = [e for e in events(fast) if e["ev"] == "ws_open"]
        closed = [e for e in events(fast) if e["ev"] == "ws_close"]
        assert opened[0]["ch"] == "fleet"
        assert closed[0]["id"] == opened[0]["id"]
        assert closed[0]["why"] == "client_closed"
    finally:
        await client.close()


class _Sess:
    async def async_get_variable(self, name):
        return "claude"

    async def async_get_line_info(self):
        return types.SimpleNamespace(overflow=0, scrollback_buffer_height=0)


async def test_quiet_pane_socket_heartbeats(fast, monkeypatch):
    uuid = "ABCDEF12-0000-0000-0000-000000000000"

    async def all_sessions():
        return {uuid: _Sess()}

    async def pane_history(s, since=None, end=None):
        return [], 0

    async def pane_text(s):
        return "nothing changes on this screen"

    async def pane_cols(s):
        return 80

    async def noop(*a, **k):
        return None
    monkeypatch.setattr(srv, "all_sessions", all_sessions)
    monkeypatch.setattr(srv, "pane_history", pane_history)
    monkeypatch.setattr(srv, "pane_text", pane_text)
    monkeypatch.setattr(srv, "pane_cols", pane_cols)
    monkeypatch.setattr(srv, "grow_pane", noop)
    monkeypatch.setattr(srv, "ungrow_pane", noop)
    monkeypatch.setattr(srv, "detect_prompt", lambda *a, **k: None)
    monkeypatch.setattr(srv, "detect_input", lambda *a, **k: None)

    client = await _client(("/ws/pane/{uuid}", srv.ws_pane))
    try:
        ws = await client.ws_connect(f"/ws/pane/{uuid}")
        first = json.loads((await ws.receive(timeout=2)).data)
        assert "text" in first
        # the screen never changes, so without a heartbeat nothing else arrives
        nxt = json.loads((await ws.receive(timeout=2)).data)
        assert set(nxt) == {"hb"}
        await ws.close()
        assert await _wait_for(lambda: any(
            e["ev"] == "ws_close" for e in events(fast)))
        (closed,) = [e for e in events(fast) if e["ev"] == "ws_close"]
        assert closed["ch"] == "pane" and closed["pane"] == uuid[:8]
        assert closed["why"] == "client_closed", \
            "the pane's close frame must be read, or a clean close logs as 'reset'"
    finally:
        await client.close()


async def test_api_connlog_records_and_attributes(fast):
    client = await _client(("/api/connlog", srv.api_connlog))
    try:
        now_ms = time.time() * 1000
        good = {"ch": "pane", "cause": "stale", "lost_at": now_ms - 40000,
                "back_at": now_ms - 1000, "attempts": 3, "ping_ok": 0,
                "ping_fail": 4, "offline": False, "hidden_ms": 0, "build": "abc"}
        junk = {"ch": "fleet", "lost_at": now_ms - 30 * 86400 * 1000, "back_at": now_ms}
        r = await client.post("/api/connlog", json={"outages": [good, junk, "x"]})
        assert r.status == 200
        assert (await r.json())["kept"] == 1
        (o,) = [e for e in events(fast) if e["ev"] == "client_outage"]
        assert o["ch"] == "pane" and o["cause"] == "stale" and o["ping_fail"] == 4
        assert 38 < o["dur_s"] < 40
    finally:
        await client.close()


async def test_api_connlog_needs_a_session(monkeypatch, log):
    monkeypatch.setattr(srv, "authed", lambda request: False)
    client = await _client(("/api/connlog", srv.api_connlog))
    try:
        r = await client.post("/api/connlog", json={"outages": []})
        assert r.status == 401
    finally:
        await client.close()


async def test_conn_watch_logs_restart_gap_and_tailscale(log, monkeypatch):
    connlog.stamp_alive(now=time.time() - 120)
    states = iter([("Running", True, None), ("Stopped", False, None),
                   (None, None, "timeout"), ("Running", True, None)])
    monkeypatch.setattr(srv, "_ts_sample", lambda: next(states, ("Running", True, None)))
    task = asyncio.create_task(srv._conn_watch(tick=0.01, ts_every=0))
    await asyncio.sleep(0.2)
    task.cancel()
    evs = events(log)
    start = evs[0]
    assert start["ev"] == "server_start" and 115 < start["gap_s"] < 130
    ts = [(e["ev"], e.get("state"), e.get("ok")) for e in evs if e["ev"].startswith("ts_")]
    assert ts[:5] == [("ts_state", "Running", None), ("ts_state", "Stopped", None),
                      ("ts_cli", None, False), ("ts_cli", None, True),
                      ("ts_state", "Running", None)]
