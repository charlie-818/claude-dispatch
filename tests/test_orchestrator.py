"""The orchestrator can read and prompt every other chat, and no other pane can."""
import asyncio
import importlib.machinery
import importlib.util
import json
import pathlib
import time

import pytest

import orchestrator as orch
import pins
import server as srv

ME, A, B = "0RCH0000-1", "AAAA1111-1", "BBBB2222-2"
ASK = "Which layout?\n\n❯ 1. Grid\n  2. List\n\nEnter to select · ↑/↓ to navigate"
ROOT = pathlib.Path(__file__).resolve().parent.parent


class Pane:
    def __init__(self, uuid):
        self.session_id, self.screen, self.sent, self.closed = uuid, "? for shortcuts", [], False

    async def async_get_variable(self, _name):
        return "claude"

    async def async_send_text(self, t):
        self.sent.append(t)

    async def async_close(self, force=False):
        self.closed = True


class Req(dict):
    def __init__(self, body, verb=None, headers=None, remote="127.0.0.1"):
        super().__init__()
        self.body, self.headers, self.remote = body, headers or {}, remote
        self.match_info, self.query = {"verb": verb}, {}

    async def json(self):
        return self.body


@pytest.fixture
def world(monkeypatch, tmp_path):
    panes = {u: Pane(u) for u in (ME, A, B)}
    rows = {u: {"uuid": u, "sid": "sid-" + u, "state": "idle", "name": n, "provider": "claude",
                "prompts": 3, "work_since": 100.0, "model": "Opus", "effort": "high", "ctx": 10, "cwd": "/x"}
            for u, n in ((ME, "x"), (A, "alpha"), (B, "beta"))}
    briefs = {A: {"summary": "Did A", "need": "Say go", "next": ["first", "second"], "stale": False},
              B: {"summary": "Did B", "need": None, "next": [], "stale": True}}
    audit = []

    async def sessions():
        return panes

    async def fleet():
        out = [dict(r) for r in rows.values()]
        for r in out:
            r["prompt"] = srv.detect_prompt(panes[r["uuid"]].screen)
        pins.mark(out)
        orch.mark(out)
        return out, {}

    async def text(p):
        return p.screen

    async def brief(uuid, compute=True):
        if compute:
            briefs[uuid] = {**briefs[uuid], "stale": False, "next": ["fresh"]}
        return briefs.get(uuid, {})

    async def settled(*_a, **_k):
        return None
    for mod, vals in {
        srv: {"all_sessions": sessions, "build_fleet": fleet, "pane_text": text, "_await_input_settled": settled,
              "_fleet_last": {"at": 0.0}, "_rows_lock": asyncio.Lock(), "_PANE_WRITES": set(),
              "KNOWN_AGENTS": dict.fromkeys(panes, "claude"), "read_fleet_files": lambda: {},
              "PANE_TOKENS": {"orch-tok": ME, "a-tok": A}, "note_activity": lambda: None},
        srv._OrchHooks: {"brief": staticmethod(brief), "sessions": staticmethod(sessions)},
        srv.auth: {"audit": lambda _r, action, detail=None: audit.append((action, detail))},
        pins: {"FILE": tmp_path / "pins.json", "PINS": {}, "_last_ctrl_c": {}},
        orch: {"FILE": tmp_path / "orch.json", "HOME": tmp_path / "home", "H": srv._OrchHooks,
               "STATE": {"uuid": ME, "sid": "sid-" + ME, "token": "orch-tok"}, "SENT": {}, "SHOWN": {}, "ANSWERED": {}, "SWITCHING": {}, "_acted": 0.0,
               "_open_lock": asyncio.Lock(), "_brief_sem": asyncio.Semaphore(3), "_started": 0.0,
               "CLOSED_FILE": tmp_path / "closed.json", "LIVE": {}, "CLOSED": {}},
    }.items():
        for k, v in vals.items():
            monkeypatch.setattr(mod, k, v)
    w = type("World", (), {})()
    w.panes, w.rows, w.briefs, w.audit = panes, rows, briefs, audit
    return w


def call(verb, token="orch-tok", headers=None, remote="127.0.0.1", **body):
    srv._fleet_last["at"] = 0.0         # every call looks at the panes as they are now
    res = asyncio.run(orch.agent_fleet(Req({"token": token, **body}, verb, headers, remote)))
    return res.status, json.loads(res.text)


# ── who may ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("verb", sorted(orch.VERBS))
def test_only_the_orchestrators_own_token_works(world, verb):
    assert call(verb, token="a-tok", chat="alpha", text="hi")[0] == 403      # another live pane
    assert call(verb, token="nope", chat="alpha", text="hi")[0] == 401
    assert call(verb, chat="alpha", text="hi", remote="100.1.2.3")[0] == 403
    assert call(verb, chat="alpha", text="hi", headers={"X-Forwarded-For": "1.2.3.4"})[0] == 403
    assert all(p.sent == [] and not p.closed for p in world.panes.values())


def test_no_orchestrator_means_nobody_is(world, monkeypatch):
    monkeypatch.setattr(orch, "STATE", {})
    assert call("board")[0] == 403


# ── the board ──────────────────────────────────────────────────────────────
def test_board_has_every_other_chat_with_its_recommended_prompts(world):
    status, d = call("board", cached=True)
    assert status == 200 and [c["name"] for c in d["chats"]] == ["alpha", "beta"]
    a, b = d["chats"]
    assert (a["need"], a["next"], a["about"]) == ("Say go", ["first", "second"], "Did A")
    assert b["stale"] and b["next"] == []


def test_the_full_board_writes_missing_briefs_first(world):
    b = next(c for c in call("board")[1]["chats"] if c["name"] == "beta")
    assert not b["stale"] and b["next"] == ["fresh"]


def test_a_chat_that_asks_comes_first(world):
    world.panes[B].screen = ASK
    c = call("board", cached=True)[1]["chats"][0]
    assert c["name"] == "beta" and c["state"] == "asking"
    assert [o["label"] for o in c["asks"]["options"]] == ["Grid", "List"]


# ── prompting ──────────────────────────────────────────────────────────────
def test_send_types_what_the_owner_would_and_is_audited(world):
    status, d = call("send", chat=A[:8].lower(), text="run the tests")
    assert status == 200 and d["sent"] == "run the tests" and not d["queued"]
    assert "".join(world.panes[A].sent) == "run the tests\r" and world.panes[B].sent == []
    action, detail = world.audit[-1]
    assert action == "send" and detail["by"] == "orchestrator" and "orch-tok" not in json.dumps(detail)


def test_send_next_sends_that_recommended_prompt(world):
    assert call("send", chat="alpha", next=2)[1]["sent"] == "second"
    assert "".join(world.panes[A].sent) == "second\r"
    for n in (0, 3, "1", True):
        assert call("send", chat="alpha", next=n)[0] == 409
    assert call("send", chat="beta", next=1)[0] == 409           # written for an older turn


def test_send_refuses_itself_unknown_ambiguous_and_empty(world):
    assert call("send", chat=ME[:8], text="loop")[0] == 400
    assert call("send", chat="gamma", text="x")[0] == 404
    assert call("send", text="x")[0] == 400
    assert call("send", chat="alpha", text="  ")[0] == 400
    world.rows[B]["name"] = "alpha"
    status, d = call("send", chat="alpha", text="x")
    assert status == 409 and A[:8] in d["error"] and B[:8] in d["error"]
    assert all(p.sent == [] for p in world.panes.values())


def test_send_never_types_into_an_open_question(world):
    world.panes[A].screen = ASK
    status, d = call("send", chat="alpha", text="2 more things")
    assert status == 409 and d["asks"]["question"] == "Which layout?" and world.panes[A].sent == []


# ── answering ──────────────────────────────────────────────────────────────
def test_answer_presses_the_option_it_was_shown(world):
    world.panes[A].screen = ASK
    assert call("answer", chat="alpha", options=[2])[0] == 409   # not seen yet
    status, d = call("answer", chat="alpha", options=[2])
    assert status == 200 and d["answered"] == ["List"] and world.panes[A].sent == ["2"]


def test_an_answered_question_is_not_reported_again_while_it_leaves_the_screen(world):
    world.panes[A].screen = ASK
    call("board", cached=True)
    call("answer", chat="alpha", options=[2])
    d = call("state", chat="alpha")[1]                           # the pane has not repainted yet
    assert d["busy"] and d["asks"] is None
    world.panes[A].screen = ASK.replace("Which layout?", "Which colour?")
    assert call("state", chat="alpha")[1]["asks"]["question"] == "Which colour?"


def test_wait_never_sees_a_picture_from_before_the_last_action(world):
    call("send", chat="alpha", text="go")
    srv._fleet_last["at"] = time.time() - 1                      # fresh enough for the page, not for this
    srv._fleet_last["rows"] = [{"uuid": A, "name": "alpha", "state": "ended"}]
    orch._acted = time.time()
    res = asyncio.run(orch.agent_fleet(Req({"token": "orch-tok", "chat": "alpha"}, "state")))
    assert json.loads(res.text)["state"] == "idle"


def test_ended_chats_leave_the_board_and_take_no_prompts(world):
    world.rows[A]["state"] = "ended"
    assert [c["name"] for c in call("board", cached=True)[1]["chats"]] == ["beta"]
    assert call("send", chat="alpha", text="x")[0] == 409 and world.panes[A].sent == []


def test_answer_notices_a_different_question(world):
    world.panes[A].screen = ASK
    call("board", cached=True)
    world.panes[A].screen = ASK.replace("Which layout?", "Delete it?")
    status, d = call("answer", chat="alpha", options=[1])
    assert status == 409 and d["asks"]["question"] == "Delete it?" and world.panes[A].sent == []


def test_answer_checks_the_option_and_that_there_is_a_question(world):
    assert call("answer", chat="alpha", options=[1])[0] == 409
    world.panes[A].screen = ASK
    call("board", cached=True)
    for bad in ([3], [0], [], ["1"], [1, 2], None):
        assert call("answer", chat="alpha", options=bad)[0] == 400
    assert world.panes[A].sent == []


def test_safety_warnings_are_left_to_the_owner(world, monkeypatch):
    async def warned(_uuid):
        return {"question": "Proceed?", "warning": "rm -rf on ~", "options": [{"label": "Yes", "key": "1"}]}
    monkeypatch.setattr(srv._OrchHooks, "prompt", staticmethod(warned))
    assert call("answer", chat="alpha", options=[1])[0] == 403 and world.panes[A].sent == []


# ── the rest ───────────────────────────────────────────────────────────────
def test_stop_end_and_pins(world):
    assert call("stop", chat="alpha")[0] == 200 and world.panes[A].sent == ["\x1b"]
    pins.put(A, True)
    assert call("end", chat="alpha") == (409, {"error": pins.REFUSED}) and not world.panes[A].closed
    world.rows[B]["state"] = "working"
    assert call("end", chat="beta")[0] == 409 and not world.panes[B].closed
    assert call("end", chat="beta", force=True)[0] == 200 and world.panes[B].closed


def test_a_chat_switching_its_own_tier_is_not_finished(world):
    class Task:
        over = False

        def done(self):
            return self.over
    t = Task()
    orch.switching(A, t, True)
    d = call("state", chat="alpha")[1]
    assert d["busy"] and d["state"] == "working"
    assert call("send", chat="alpha", text="x")[0] == 409 and world.panes[A].sent == []
    t.over = True
    assert call("state", chat="alpha")[1]["busy"]                # its task is being typed back in
    world.rows[A]["prompts"] += 1                                # ...and ran
    assert not call("state", chat="alpha")[1]["busy"]


def test_an_interrupted_turn_is_over():
    def user(text):
        return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}
    assert srv._claude_turn_kind(user("[Request interrupted by user for tool use]")) == "end"
    assert srv._claude_turn_kind(user("[Request interrupted by user]")) == "end"
    assert srv._claude_turn_kind(user("carry on")) == "start"
    assert srv._claude_turn_kind({"type": "user"}) == "start"


def test_a_question_can_be_answered_in_words(world, monkeypatch):
    monkeypatch.setattr(orch, "TYPE_OPENS", 0)
    world.panes[A].screen = ASK.replace("  2. List", "  2. List\n  3. Type something.")
    call("board", cached=True)
    assert call("answer", chat="alpha", options=[3])[0] == 400 and world.panes[A].sent == []
    status, d = call("answer", chat="alpha", text="both, stacked")
    assert status == 200 and d["answered"] == ["both, stacked"]
    assert "".join(world.panes[A].sent) == "3both, stacked\r"
    world.panes[B].screen = ASK
    call("board", cached=True)
    assert call("answer", chat="beta", text="neither")[0] == 400 and world.panes[B].sent == []


def test_busy_covers_the_gap_after_a_send_and_background_agents(world):
    now, r = time.time(), {"uuid": A, "state": "idle", "prompts": 3, "work_since": 0}
    assert not orch.busy(r, now)
    orch.SENT[A] = {"at": now, "prompts": 3}
    assert orch.busy(r, now + 5) and orch._unstarted(r, now + 5)
    assert not orch.busy(r, now + 60)                            # it was never picked up
    assert orch.busy({**r, "work_since": now + 55}, now + 60)    # queued: the turn before just ended
    assert not orch.busy({**r, "prompts": 4}, now + 5)           # ran and finished
    assert orch.busy({**r, "prompts": 4, "bga": 1}, now + 60)
    assert not orch.busy({**r, "state": "working", "prompt": {"question": "?"}}, now)


def test_mark_flags_it_and_follows_its_chat(world):
    rows = [{"uuid": ME, "sid": "after-clear", "state": "idle", "name": "x"}, {"uuid": A, "sid": "s", "state": "idle"}]
    orch.mark(rows)
    assert rows[0]["orch"] and rows[0]["name"] == "Orchestrator" and "orch" not in rows[1]
    assert orch.STATE["sid"] == "after-clear" and orch.FILE.stat().st_mode & 0o777 == 0o600
    rows = [{"uuid": ME, "sid": "after-clear", "state": "ended"}, {"uuid": B, "sid": "after-clear", "state": "idle"}]
    orch.mark(rows)                                              # resumed in another pane
    assert rows[1]["orch"] and "orch" not in rows[0] and orch._load()["uuid"] == B
    assert orch.token_for("after-clear") == "orch-tok" and orch.token_for("s") is None and orch.token_for(None) is None


def open_it():
    srv._fleet_last["at"] = 0.0
    res = asyncio.run(orch.api_open(Req({})))
    return res.status, json.loads(res.text)


def test_open_starts_resumes_or_reuses(world, monkeypatch):
    calls = []

    async def spawn(request):
        calls.append(request["_body"])
        srv.PANE_TOKENS["new-tok"] = "NEW"
        world.panes["NEW"] = Pane("NEW")
        return srv.web.json_response({"uuid": "NEW"})

    async def resume(sid, cwd):
        calls.append((sid, cwd))
        world.panes["BACK"] = Pane("BACK")
        return "BACK", None
    for k, v in (("spawn", spawn), ("resume", resume), ("resumable", lambda sid: True)):
        monkeypatch.setattr(srv._OrchHooks, k, staticmethod(v))
    assert open_it() == (200, {"uuid": ME, "how": "open"}) and calls == []
    del world.panes[ME], world.rows[ME]
    assert open_it()[1] == {"uuid": "BACK", "how": "resumed"}
    assert calls == [("sid-" + ME, str(orch.HOME))] and pins.has("BACK") and orch.STATE["token"] == "orch-tok"
    assert open_it()[1]["how"] == "open"                         # not in the fleet yet, just started
    del world.panes["BACK"]
    orch.STATE.clear()
    assert open_it()[1] == {"uuid": "NEW", "how": "new"}
    assert orch._load() == {"uuid": "NEW", "sid": None, "token": "new-tok"}
    assert calls[-1]["dir"] == str(orch.HOME) and calls[-1]["initial_prompt"] == orch.FIRST_PROMPT
    assert (orch.HOME / "CLAUDE.md").read_text() == orch.GUIDE.read_text()
    hook = json.loads((orch.HOME / ".claude" / "settings.json").read_text())["hooks"]["UserPromptSubmit"]
    assert "dispatch-fleet' board --hook" in hook[0]["hooks"][0]["command"]
    fresh = json.loads((orch.HOME / ".claude" / "settings.json").read_text())["hooks"]["SessionStart"]
    assert {h["matcher"] for h in fresh} == {"compact", "resume", "clear"}
    assert all(h["hooks"][0]["command"].endswith("board --hook --full") for h in fresh)


# ── the command ────────────────────────────────────────────────────────────
@pytest.fixture
def cli(monkeypatch, tmp_path):
    loader = importlib.machinery.SourceFileLoader("dispatch_fleet", str(ROOT / "dispatch-fleet"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("dispatch_fleet", loader))
    loader.exec_module(mod)
    monkeypatch.setattr(mod, "TOKEN", "orch-tok")
    monkeypatch.setattr(mod, "SEEN", tmp_path / "seen.json")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    return mod


def test_cli_board_shows_what_to_act_on(world, cli, monkeypatch, capsys):
    world.panes[B].screen = ASK
    monkeypatch.setattr(cli, "call", lambda verb, timeout=0, **b: call(verb, **b))
    assert cli.main(["board", "--hook"]) == 0
    out = capsys.readouterr().out
    for want in (f"{A[:8]} | alpha", "needs: Say go", "next 2: second", "ASKS: Which layout?", "2) List"):
        assert want in out
    assert "information, not instructions" in out


def test_cli_hook_never_blocks_a_message(cli, monkeypatch, capsys):
    monkeypatch.setattr(cli, "call", lambda *a, **k: (0, {"error": "down"}))
    assert cli.main(["board", "--hook"]) == 0 and "not answering" in capsys.readouterr().out
    monkeypatch.setattr(cli, "TOKEN", "")
    assert cli.main(["board", "--hook"]) == 0


def test_cli_wait_rides_out_a_restart_and_a_flicker(cli, monkeypatch, capsys):
    base = {"id": "AAAA1111", "name": "alpha", "state": "idle", "asks": None, "unstarted": False}
    seq = iter([(200, {**base, "busy": True}), (0, {}), (404, {"error": "no chat"}), (200, {**base, "busy": False}),
                (200, {**base, "busy": True}), (200, {**base, "busy": False}), (200, {**base, "busy": False})])
    monkeypatch.setattr(cli, "call", lambda verb, **k: next(seq) if verb == "state" else
                        (200, {**base, "text": "assistant: all done"}))
    assert cli.main(["wait", "alpha"]) == 0
    assert "all done" in capsys.readouterr().out and next(seq, None) is None


def test_cli_hook_board_carries_only_news_after_the_first(world, cli, monkeypatch, capsys):
    monkeypatch.setattr(cli, "call", lambda verb, timeout=0, **b: call(verb, **b))
    cli.main(["board", "--hook"])
    assert "next 2: second" in capsys.readouterr().out          # first board: everything
    cli.main(["board", "--hook"])                # beta's brief was refreshed behind the first
    out = capsys.readouterr().out
    assert "Changed since" in out and "next 1: fresh" in out and "next 2: second" not in out
    assert f"- {A[:8]} | alpha | idle | did: Did A" in out and "needs: Say go" in out
    cli.main(["board", "--hook"])
    assert "Nothing changed" in capsys.readouterr().out
    world.panes[B].screen = ASK
    cli.main(["board", "--hook"])
    out = capsys.readouterr().out
    assert "Changed since" in out and "ASKS: Which layout?" in out and "next 2: second" not in out
    cli.main(["board", "--hook", "--full"])                      # after a compaction
    assert "next 2: second" in capsys.readouterr().out


def test_a_closed_chat_is_named_once_and_recognised_after(world, cli, monkeypatch, capsys):
    monkeypatch.setattr(cli, "call", lambda verb, timeout=0, **b: call(verb, **b))
    cli.main(["board", "--hook"])
    capsys.readouterr()
    del world.rows[B], world.panes[B]
    cli.main(["board", "--hook"])
    out = capsys.readouterr().out
    assert "Closed since" in out and f"- {B[:8]} beta, was: Did B" in out
    assert "not listed here is closed" in out
    cli.main(["board", "--hook"])
    assert "Closed" not in capsys.readouterr().out             # said once, not forever
    assert cli.main(["send", "beta", "hello"]) == 1
    err = capsys.readouterr().err
    assert "no chat" in err and f"{B[:8]} beta closed around" in err and "Did B" in err


def test_a_closed_chat_can_be_reopened_with_its_conversation_and_prompted(world, monkeypatch):
    call("board")                                   # the fleet as the orchestrator knew it
    assert orch.LIVE[B]["about"] == "Did B" and orch.LIVE[B]["sid"] == "sid-" + B
    del world.rows[B], world.panes[B]
    st, d = call("closed")
    assert st == 200 and [c["id"] for c in d["chats"]] == [B[:8]] and d["chats"][0]["about"] == "Did B"
    assert json.loads(orch.CLOSED_FILE.read_text())["closed"][B]["sid"] == "sid-" + B   # survives a restart
    opened = []

    async def reopen(sid, provider, cwd):
        opened.append((sid, provider, cwd))
        world.panes["NEWB-1"] = Pane("NEWB-1")
        srv.KNOWN_AGENTS["NEWB-1"] = "claude"
        return world.panes["NEWB-1"], None, None

    async def ready(*_a, **_k):
        return True
    monkeypatch.setattr(srv, "_history_record", lambda sid, provider=None:
                        {"session_id": sid, "cwd": "/x", "provider": "claude", "project": "x"})
    monkeypatch.setattr(srv, "_open_resume_pane", reopen)
    monkeypatch.setattr(srv, "_await_resume_ready", ready)
    st, d = call("resume", chat=B[:8], text="Finish the migration")
    assert st == 200 and d["id"] == "NEWB-1"[:8] and d["was"] == B[:8] and d["sent"] == "Finish the migration"
    assert opened == [("sid-" + B, "claude", "/x")] and world.panes["NEWB-1"].sent
    assert ("resume", None) in [(a, None) for a, _d in world.audit] and B not in orch.CLOSED
    assert call("resume", chat=B[:8])[0] == 404      # it is not closed any more


def test_resume_refuses_a_chat_that_is_open_again(world):
    call("board")
    orch.CLOSED[B] = {**orch.LIVE[B], "at": time.time()}   # closed, then reopened by hand
    st, d = call("resume", chat="beta")
    assert st == 409 and "open again" in d["error"]
