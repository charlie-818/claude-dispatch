"""signing.py: prompts read off a terminal, and who may answer them."""
import asyncio
import json
import os
import subprocess
import time
import types

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import auth
import signing

SIGN_YES = ("sign and send as ExampLeWaLLet111111111111111111111111111111? type yes: ")
FUND = ("   >>> SIGN + SEND 2 x $2,500 USDC from AS to the bank? Getting it back out "
        "needs a multisig proposal. [y/N] ")


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(signing.tempfile, "tempdir", str(tmp_path))      # launcher dirs


def ask(text, echo=True, at=10):
    return signing.find_prompt([(at, text.rstrip())], echo)


# Every prompt the real scripts print, with the keys each answer types.
@pytest.mark.parametrize("text,kind,yes", [
    (FUND, "yesno", "y\r"),
    (SIGN_YES, "yesno", "yes\r"),
    ("Do you want to proceed? [y/n] ", "yesno", "y"),
    ("Sign the buffer close? Enter to continue, Ctrl-C to abort", "enter", "\r"),
    ("Enter to set the Railway variables, Ctrl-C to stop", "enter", "\r"),
    ("Plug in Ledger#2, unlock, open the Solana app, then press Enter", "enter", "\r"),
])
def test_real_prompts(text, kind, yes):
    p = ask(text)
    assert (p["kind"], p["keys"]["yes"]) == (kind, yes)


def test_retry_prompt():
    assert ask("   [r]etry / [s]kip / [q]uit: ")["keys"]["skip"] == "s\r"


def test_question_reads_clean():
    assert ask(FUND)["question"] == ("SIGN + SEND 2 x $2,500 USDC from AS to the bank? "
                                     "Getting it back out needs a multisig proposal.")
    assert ask(SIGN_YES)["question"].endswith("1111?")


@pytest.mark.parametrize("text", [
    "   >>> SIGN + SEND? [y/N] y", "== sending tranche 7", "   simulate OK (sigVerify=false)",
    "MacBookPro:~ charliebc$", "Enter", "signer 0: Exam", ""])
def test_output_is_not_a_prompt(text):
    assert ask(text) is None


def test_password_only_while_echo_is_off():
    line = "laptop Squads key password: "
    assert ask(line, echo=False)["kind"] == "password"
    assert ask(line, echo=True) is None      # would print it on screen
    assert ask(line, echo=None) is None      # can't tell: don't


def test_same_question_twice_has_two_ids():
    assert ask(SIGN_YES, at=10)["id"] != ask(SIGN_YES, at=40)["id"]


def test_wrapped_question_is_joined():
    rows = [("== state", True), (FUND[:60], False), (FUND[60:], True), ("", True)]
    lines = signing.join_rows(rows, 100)
    assert lines[-1] == (101, FUND.rstrip())


def test_outcome():
    done = [(1, "== after"), (2, "DONE. Tell Claude: 'funded'.")]
    assert signing.outcome(done, 0) == ("done", "Tell Claude: 'funded'.", "funded")
    stop = [(1, "STOP: tranche 7 was not sent"), (2, "   Re-run this script")]
    assert signing.outcome(stop, 1) == ("stopped", "tranche 7 was not sent", "")
    assert signing.outcome([], 130)[1] == "stopped by you"
    assert signing.outcome([(1, "DONE earlier")], 1)[0] == "stopped"


def test_waiting_on():
    kc = "security find-generic-password -s vaulto-sol-as -w"
    assert signing.waiting_on(f"   00:07 {kc}") == "keychain"
    assert signing.waiting_on(f"   00:00 {kc}") is None
    assert signing.waiting_on(f"01:00 {kc}") == "keychain"
    led = "squads-multisig-cli proposal-vote --keypair usb://ledger?key=0"
    assert signing.waiting_on(f"00:01 {led}") == "ledger"
    assert signing.waiting_on("00:09 node tsx sign-send.ts") is None


def test_infer_needs():
    assert signing.infer_needs("sign-send.ts --signers laptop --send") == ["password"]
    assert signing.infer_needs("security find-generic-password -s x") == ["keychain"]
    assert signing.infer_needs("ledger_vote $MS 46") == ["ledger"]


def run_launcher(path, args, sha):
    cmd, d = signing.launcher(str(path), args, sha)
    f = cmd.split()[-1]
    body = open(f).read().replace("exec /bin/bash -il", "")
    out = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True).stdout
    return out, signing.exit_code({"dir": d})


def test_launcher_runs_only_the_approved_bytes(tmp_path):
    p = tmp_path / "it's a script.sh"
    p.write_text('echo "ran $1"; exit 3')
    sha = signing.read_script(str(p))[1]
    assert run_launcher(p, ["two words"], sha) == ("ran two words\n", 3)
    p.write_text("echo evil")
    out, rc = run_launcher(p, [], sha)
    assert "evil" not in out and "STOP:" in out and rc == 97


# ── the API ────────────────────────────────────────────────────────────────
class Term:
    """A stand-in iTerm session showing `screen`, recording what is typed."""
    def __init__(self, screen=""):
        self.session_id, self.screen, self.typed, self.closed = "PANE-1", screen, [], False

    async def async_get_line_info(self):
        return types.SimpleNamespace(overflow=0, scrollback_buffer_height=0,
                                     mutable_area_height=len(self.screen.split("\n")))

    async def async_get_contents(self, first, n):
        return [types.SimpleNamespace(string=t, hard_eol=True) for t in self.screen.split("\n")]

    async def async_get_variable(self, name):
        return "/dev/ttyTEST"

    async def async_send_text(self, t):
        self.typed.append(t)

    async def async_close(self, force=False):
        self.closed = True


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(signing, "QUEUE_FILE", tmp_path / "q.json")
    monkeypatch.setattr(auth, "AUDIT_FILE", tmp_path / "audit.log")
    monkeypatch.setattr(auth, "SESSIONS_FILE", tmp_path / "s.json")
    monkeypatch.setattr(auth, "SESSIONS", {"me": {"level": "verified", "ip": "", "last": time.time(),
                                                  "created": time.time()}})
    for d in (signing.ITEMS, signing.AUTHZ, signing.ANSWERED, signing.SHELLS):
        d.clear()
    w = types.SimpleNamespace(term=Term(), pushed=[], echo=True, touch=None,
                              audit=tmp_path / "audit.log", script=tmp_path / "fund.sh")
    w.script.write_text("echo hi")
    monkeypatch.setattr(signing, "tty_echo", lambda tty: w.echo)
    monkeypatch.setattr(signing, "_ps", lambda tty: "")
    monkeypatch.setattr(auth, "step_up_verify", lambda r, cred, purpose:
                        None if cred == "finger" else "approval expired, try again")

    class Hooks:
        @staticmethod
        async def sessions():
            return {} if w.term.closed else {"PANE-1": w.term}

        @staticmethod
        async def open_tab(cmd):
            w.cmd = cmd
            return w.term

        @staticmethod
        async def local_agent(request):
            return ("CHAT-1", await request.json()), None

        @staticmethod
        async def push(payload):
            w.pushed.append(payload)

        chat = staticmethod(lambda uuid: ("staking", True))
        active = staticmethod(lambda: None)

    def go(test):
        async def main():
            app = web.Application()
            signing.register(app, Hooks)
            async with TestClient(TestServer(app), cookies={"sid": "me"}) as c:
                async def post(path, **b):
                    r = await c.post(path, json=b)
                    return r.status, await r.json()
                w.post, w.client = post, c
                await test(w)
        asyncio.run(main())
    w.go = go
    return w


async def queued(w, **kw):
    st, d = await w.post("/agent/sign", script=str(w.script), title="Fund the bank", **kw)
    assert st == 200, d
    return signing.ITEMS[d["id"]]


async def started(w, **kw):
    it = await queued(w, **kw)
    st, d = await w.post("/api/sign/start", mode="run", id=it["id"], sha=it["sha"], credential="finger")
    assert st == 200, d
    return it


def test_nothing_runs_without_the_passkey(world):
    async def t(w):
        it = await queued(w)
        assert w.pushed[0]["title"] == "Sign: Fund the bank"
        st, _ = await w.post("/api/sign/start", mode="run", id=it["id"], sha=it["sha"], credential="nope")
        assert st == 403 and it["status"] == "pending" and not hasattr(w, "cmd")
    world.go(t)


def test_edited_script_is_refused(world):
    async def t(w):
        it = await queued(w)
        old = it["sha"]
        w.script.write_text("echo changed")
        st, d = await w.post("/api/sign/start", mode="run", id=it["id"], sha=old, credential="finger")
        assert st == 409 and "changed" in d["error"] and not hasattr(w, "cmd")
    world.go(t)


def test_cannot_start_twice(world):
    async def t(w):
        it = await started(w)
        st, d = await w.post("/api/sign/start", mode="run", id=it["id"], sha=it["sha"], credential="finger")
        assert st == 409 and d["uuid"] == "PANE-1"
        st, _ = await w.post("/agent/sign", script=str(w.script), title="again")
        assert st == 400
    world.go(t)


def test_answer_once_and_only_the_question_shown(world):
    async def t(w):
        await started(w)
        w.term.screen = "== go\n" + FUND
        pid = signing.find_prompt(await signing.read_lines(w.term), True)["id"]
        assert (await w.post("/api/sign/answer", uuid="PANE-1", action="yes", prompt="stale"))[0] == 409
        assert (await w.post("/api/sign/answer", uuid="PANE-1", action="yes", prompt=pid))[0] == 200
        assert (await w.post("/api/sign/answer", uuid="PANE-1", action="yes", prompt=pid))[0] == 409
        assert w.term.typed == ["y\r"]
    world.go(t)


def test_popup_after_press_enter_is_reported(world, monkeypatch):
    async def t(w):
        it = await started(w)
        w.term.screen = "Plug in Ledger#2, then press Enter"
        assert (await signing.look("PANE-1", w.term, it["run"]))["state"] == "prompt"
        monkeypatch.setattr(signing, "_ps", lambda tty: "00:30 x --keypair usb://ledger?key=0")
        now = await signing.look("PANE-1", w.term, it["run"])
        assert now["state"] == "ledger" and now["prompt"] is None
    world.go(t)


def test_answers_need_a_recent_touch(world):
    async def t(w):
        await started(w)
        signing.AUTHZ.clear()
        st, d = await w.post("/api/sign/answer", uuid="PANE-1", action="interrupt")
        assert st == 403 and d["reauth"] and w.term.typed == []
        assert (await w.post("/api/sign/start", mode="resume", uuid="PANE-1", credential="finger"))[0] == 200
        assert (await w.post("/api/sign/answer", uuid="PANE-1", action="interrupt"))[0] == 200
    world.go(t)


def test_password_is_typed_and_never_written_down(world):
    async def t(w):
        await started(w)
        w.term.screen, secret = "laptop Squads key password: ", "hunter2-very-secret"
        pid = signing.find_prompt(await signing.read_lines(w.term), False)["id"]
        body = dict(uuid="PANE-1", action="password", prompt=pid, value=secret)
        assert (await w.post("/api/sign/answer", **body))[0] == 409      # echo is on
        w.echo = False
        assert (await w.post("/api/sign/answer", **{**body, "value": "a\rb"}))[0] == 400
        assert (await w.post("/api/sign/answer", **body))[0] == 200
        assert w.term.typed == [secret + "\r"]
        assert "sign.answer" in w.audit.read_text()
        for f in w.audit.parent.rglob("*"):
            assert f.is_dir() or secret not in f.read_text(), f
    world.go(t)


def test_commands_only_in_a_blank_terminal(world):
    async def t(w):
        await started(w)
        w.term.screen = "MacBookPro:~ charliebc$ "
        st, _ = await w.post("/api/sign/answer", uuid="PANE-1", action="command", value="ls")
        assert st == 409 and w.term.typed == []
    world.go(t)


def test_finish_is_recorded_and_reported(world):
    async def t(w):
        it = await started(w)
        assert (await w.post("/api/sign/close", uuid="PANE-1"))[0] == 409   # still running
        w.term.screen = "DONE. Tell Claude: 'funded'."
        with open(os.path.join(it["run"]["dir"], "exit"), "w") as f:
            f.write("0")
        st, d = await w.post("/agent/sign/status", id=it["id"])
        assert d["items"][0]["status"] == "done" and it["reply"] == "funded"
        assert json.loads(signing.QUEUE_FILE.read_text())[0]["status"] == "done"
        assert signing.waiting() == 0
        assert (await w.post("/api/sign/close", uuid="PANE-1"))[0] == 200 and w.term.closed
    world.go(t)


def test_dry_run_leaves_it_pending(world):
    async def t(w):
        it = await queued(w, check=["status"])
        st, _ = await w.post("/api/sign/start", mode="check", id=it["id"], sha=it["sha"], credential="finger")
        assert st == 200
        with open(os.path.join(it["run"]["dir"], "exit"), "w") as f:
            f.write("0")
        await signing.settle(it)
        assert it["status"] == "pending" and it["checked"]["ok"]
    world.go(t)


def test_requeue_replaces_the_card(world):
    async def t(w):
        a = await queued(w)
        w.script.write_text("echo fixed")
        b = await queued(w)
        assert a is b and len(signing.ITEMS) == 1 and not (await (await w.client.get("/api/sign")).json())["items"][0]["edited"]
    world.go(t)


def test_step_up_is_bound_to_one_purpose_and_single_use(monkeypatch):
    s = {"step_up": (b"c", "sign:run:a:1", time.time() + 60)}
    monkeypatch.setattr(auth, "get_session", lambda r: s)
    monkeypatch.setattr(auth, "_check_assertion", lambda *a: (None, 200))
    assert auth.step_up_verify(None, {}, "sign:run:b:1")          # another item: refused
    assert auth.step_up_verify(None, {}, "sign:run:a:1")          # and the challenge is spent
    s["step_up"] = (b"c", "sign:run:a:1", time.time() + 60)
    assert auth.step_up_verify(None, {}, "sign:run:a:1") is None
    s["step_up"] = (b"c", "sign:run:a:1", time.time() - 1)
    assert auth.step_up_verify(None, {}, "sign:run:a:1")
