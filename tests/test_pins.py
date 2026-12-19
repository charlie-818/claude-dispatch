"""A pinned chat leads the main page and nothing on the phone can end it."""
import asyncio
import json
import time

import pytest

import pins
import server as srv

A, B = "AAAA-1", "BBBB-2"


class Pane:
    def __init__(self, screen="? for shortcuts"):
        self.screen, self.sent, self.closed = screen, [], False

    async def async_get_variable(self, _name):
        return "claude"

    async def async_send_text(self, t):
        self.sent.append(t)

    async def async_close(self, force=False):
        self.closed = True


class Req(dict):
    """Just enough of a request for the handlers behind @writes."""
    def __init__(self, body):
        super().__init__(_body=body)
        self.body, self.headers, self.remote = body, {}, "127.0.0.1"

    async def json(self):
        return self.body


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setattr(pins, "FILE", tmp_path / ".pins.json")
    monkeypatch.setattr(pins, "PINS", {})
    monkeypatch.setattr(pins, "_last_ctrl_c", {})
    panes = {A: Pane(), B: Pane()}
    old = time.time() - 9 * 3600

    async def sessions():
        return panes

    async def fleet():
        rows = [{"uuid": u, "state": "idle", "name": u, "sid": "sid-" + u, "mtime": old} for u in panes]
        pins.mark(rows)
        return rows, {}

    async def text(p):
        return p.screen
    for k, v in {"all_sessions": sessions, "build_fleet": fleet, "pane_text": text}.items():
        monkeypatch.setattr(srv, k, v)
    monkeypatch.setattr(srv, "KNOWN_AGENTS", {A: "claude", B: "claude"})
    monkeypatch.setattr(srv.auth, "same_origin", lambda r: True)
    monkeypatch.setattr(srv.auth, "unlocked", lambda r: {"level": "verified"})
    monkeypatch.setattr(srv.auth, "audit", lambda *a, **k: None)
    return panes


def call(handler, **body):
    res = asyncio.run(handler(Req(body)))
    return res.status, json.loads(res.text)


def row(uuid, sid="s1", state="idle"):
    return {"uuid": uuid, "sid": sid, "state": state}


def test_pin_and_unpin_survive_a_restart(world):
    assert call(srv.api_pin, uuid=A.lower(), on=True) == (200, {"ok": True, "uuid": A, "pinned": True})
    assert A in pins._load() and pins.FILE.stat().st_mode & 0o777 == 0o600
    assert call(srv.api_pin, uuid=A, on=False)[0] == 200
    assert pins._load() == {}


def test_pin_needs_a_real_pane_and_a_clear_answer(world):
    assert call(srv.api_pin, uuid="NOPE", on=True)[0] == 404
    assert call(srv.api_pin, uuid=A)[0] == 400
    assert call(srv.api_pin, uuid=A, on="false")[0] == 400
    assert not pins.PINS


def test_a_pin_that_cannot_be_saved_is_not_claimed(world, monkeypatch, tmp_path):
    monkeypatch.setattr(pins, "FILE", tmp_path / "missing" / ".pins.json")
    assert call(srv.api_pin, uuid=A, on=True)[0] == 500
    assert not pins.has(A)


def test_the_trash_is_refused_until_unpinned(world):
    pins.put(A, True)
    assert call(srv.api_kill, uuid=A) == (409, {"error": pins.REFUSED})
    assert not world[A].closed and world[A].sent == []       # not even interrupted
    pins.put(A, False)
    assert call(srv.api_kill, uuid=A)[0] == 200 and world[A].closed


def test_ending_old_sessions_skips_pinned_ones(world):
    pins.put(A, True)
    status, out = call(srv.api_reap, hours=3)
    assert status == 200 and [k["uuid"] for k in out["killed"]] == [B] and out["failed"] == []
    assert world[B].closed and not world[A].closed and world[A].sent == []


@pytest.mark.parametrize("text", ["/exit", " /quit\n", "EXIT", ":wq"])
def test_typed_exit_is_refused_only_when_pinned(world, text):
    pins.put(A, True)
    assert call(srv.api_send, uuid=A, text=text)[0] == 409 and world[A].sent == []
    assert call(srv.api_send, uuid=B, text=text)[0] == 200 and world[B].sent


def test_normal_messages_still_reach_a_pinned_chat(world):
    pins.put(A, True)
    assert call(srv.api_send, uuid=A, text="exit the loop early when n is 0")[0] == 200 and world[A].sent


def test_one_ctrl_c_stops_but_a_second_cannot_quit(world, monkeypatch):
    pins.put(A, True)
    assert call(srv.api_key, uuid=A, key="^C")[0] == 200
    assert call(srv.api_key, uuid=A, key="^C")[0] == 409
    assert call(srv.api_key, uuid=A, key="^D")[0] == 409
    assert world[A].sent == ["\x03"]
    monkeypatch.setitem(pins._last_ctrl_c, A, time.monotonic() - pins.CTRL_C_GAP - 1)
    world[A].screen = "> \n  Press Ctrl-C again to exit"
    assert call(srv.api_key, uuid=A, key="^C")[0] == 409     # pressed on the Mac a moment ago
    world[A].screen = "> \n  ? for shortcuts"
    assert call(srv.api_key, uuid=A, key="^C")[0] == 200
    assert call(srv.api_key, uuid=A, key="esc")[0] == 200
    for k in ("^C", "^C", "^D"):
        assert call(srv.api_key, uuid=B, key=k)[0] == 200    # not pinned: as before


def test_a_pin_follows_its_chat_into_a_new_pane(world):
    pins.put(A, True)
    pins.mark([row(A)])
    rows = [row(B)]                                          # A's tab is gone, chat s1 resumed in B
    pins.mark(rows)
    assert rows[0]["pinned"] and set(pins._load()) == {B}


def test_a_pin_does_not_jump_while_its_own_pane_is_alive(world):
    pins.put(A, True)
    rows = [row(A), row(B)]                                  # the same chat open twice
    pins.mark(rows)
    assert [r["pinned"] for r in rows] == [True, False]
    rows = [row(A, "after-clear"), row(B, "other")]
    pins.mark(rows)
    assert [r["pinned"] for r in rows] == [True, False] and pins.PINS[A]["sid"] == "after-clear"


def test_a_pin_waits_for_a_chat_that_is_not_open(world):
    pins.put(A, True)
    pins.mark([row(A)])
    rows = [row(B, "someone-else")]
    pins.mark(rows)
    assert not rows[0]["pinned"] and pins.has(A)
    rows = [row(A, state="ended"), row(B)]                   # quit on the Mac, resumed in B
    pins.mark(rows)
    assert [r["pinned"] for r in rows] == [False, True]


def test_the_pin_file_is_only_written_on_a_change(world, monkeypatch):
    pins.put(A, True)
    pins.mark([row(A)])
    writes = []
    monkeypatch.setattr(pins, "_save", lambda: writes.append(1))
    for _ in range(3):
        pins.mark([row(A), row(B, "s2")])
    assert writes == []
