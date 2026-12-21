"""signing.py: prompts read off a terminal, and who may answer them."""
import asyncio
import json
import os
import pty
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


DEPLOY = "Type 2fbf192a7d9c to deploy to vaulto-sol: "


def test_typed_code_prompt():
    p = ask(DEPLOY)
    assert (p["kind"], p["typed"], p["keys"]) == ("typed", "2fbf192a7d9c",
                                                  {"yes": "2fbf192a7d9c\r", "no": "\x03"})
    assert p["question"] == "Type 2fbf192a7d9c to deploy to vaulto-sol"
    assert ask("Type 'DELETE' to drop the pool: ")["keys"]["yes"] == "DELETE\r"


@pytest.mark.parametrize("text", [
    DEPLOY + "2fbf192a7d9c",                         # answered: the echo ends the line
    "Type the service name to confirm: ",            # no code on the line to type
    "Type vaulto-sol to confirm: ",
])
def test_typed_needs_a_code_on_screen(text):
    assert ask(text) is None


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
    signing.go(d)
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


def test_exit_code_waits_for_the_terminal_to_catch_up(tmp_path):
    p = tmp_path / "s.sh"
    p.write_text("echo re-run after later; exit 4")
    cmd, d = signing.launcher(str(p), [], signing.read_script(str(p))[1])
    signing.go(d)
    pid, fd = pty.fork()
    if pid == 0:
        os.execv("/bin/bash", cmd.split())
    try:
        seen = b""
        while b"\x1b[6n" not in seen:
            seen += os.read(fd, 4096)
        time.sleep(0.3)
        assert b"re-run after later" in seen and signing.exit_code({"dir": d}) is None
        os.write(fd, b"\x1b[5;1R")
        end = time.time() + 3
        while signing.exit_code({"dir": d}) is None and time.time() < end:
            time.sleep(0.02)
        assert signing.exit_code({"dir": d}) == 4
    finally:
        os.kill(pid, 9)
        os.close(fd)
        os.waitpid(pid, 0)


def launched(cmd):
    return subprocess.Popen(cmd.split(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)


def test_the_script_waits_until_its_tab_is_known(tmp_path):
    p, ran = tmp_path / "s.sh", tmp_path / "ran"
    p.write_text(f"touch {ran}")
    cmd, d = signing.launcher(str(p), [], signing.read_script(str(p))[1])
    tab = launched(cmd)
    with pytest.raises(subprocess.TimeoutExpired):
        tab.wait(0.6)
    assert not ran.exists()
    signing.go(d)
    tab.communicate(timeout=20)
    assert ran.exists() and signing.exit_code({"dir": d}) == 0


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
    monkeypatch.setattr(signing, "PANES_FILE", tmp_path / "panes.json")
    monkeypatch.setattr(signing, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(signing, "CLOCK", 3600)          # tests tick it by hand
    for d in (signing.ITEMS, signing.AUTHZ, signing.ANSWERED, signing.SHELLS, signing.PANES):
        d.clear()
    w = types.SimpleNamespace(term=Term(), pushed=[], echo=True, touch=None, spawned=[], chats={"CHAT-1"},
                              audit=tmp_path / "audit.log", script=tmp_path / "fund.sh")
    w.script.write_text("echo hi")
    monkeypatch.setattr(signing, "tty_echo", lambda tty: w.echo)
    monkeypatch.setattr(signing, "_ps", lambda tty: "")
    monkeypatch.setattr(auth, "step_up_verify", lambda r, cred, purpose:
                        None if cred == "finger" else "approval expired, try again")

    class Hooks:
        @staticmethod
        async def sessions():
            return dict.fromkeys(w.chats) | ({} if w.term.closed else {"PANE-1": w.term})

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

        @staticmethod
        async def spawn(request):
            await asyncio.sleep(0)
            w.spawned.append(request["_body"])
            w.chats.add(f"FIX-{len(w.spawned)}")
            return web.json_response({"uuid": f"FIX-{len(w.spawned)}"})

        cwd = staticmethod(lambda uuid: "")
        chat = staticmethod(lambda uuid: ("staking", uuid in w.chats))
        active = staticmethod(lambda: None)

    w.hooks = Hooks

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


def test_a_tab_the_phone_never_got_runs_nothing(world, tmp_path):
    """Opening failed as far as we know, but the tab is there: the retry must be the only run."""
    ran, tabs = tmp_path / "ran", []
    world.script.write_text(f"echo x >> {ran}")

    async def t(w):
        real = signing.D.open_tab

        async def lost(cmd):
            tabs.append(launched(cmd))
            await asyncio.sleep(0.3)               # it is up and waiting
        w.hooks.open_tab = staticmethod(lost)
        it = await queued(w)
        a = dict(mode="run", id=it["id"], sha=it["sha"], credential="finger")
        st, d = await w.post("/api/sign/start", **a)
        assert st == 500 and "nothing ran" in d["error"] and it["status"] == "pending"
        assert await asyncio.to_thread(tabs[0].wait, 5) == 0 and not ran.exists()
        w.hooks.open_tab = staticmethod(real)
        st, d = await w.post("/api/sign/start", **a)
        assert st == 200
        await asyncio.to_thread(launched(w.cmd).communicate, None, 20)
        assert ran.read_text() == "x\n"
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


# ── later: time locks, and scripts that need a second run ──────────────────
LOCKED = "== Approved. 24 h time lock: re-run after {} ({})"


def finish(w, it, text, rc=0):
    w.term.screen = text
    with open(os.path.join(it["run"]["dir"], "exit"), "w") as f:
        f.write(str(rc))


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def test_a_scheduled_card_waits_then_announces_itself_once(world):
    async def t(w):
        it = await queued(w, after=time.time() + 600, check=["status"])
        assert w.pushed == [] and signing.waiting() == 0
        st, d = await w.post("/api/sign/start", mode="run", id=it["id"], sha=it["sha"], credential="finger")
        assert st == 409 and "not time" in d["error"] and not hasattr(w, "cmd")
        assert await signing.open_due() == 0 and w.pushed == []
        it["after"] = time.time() - 1
        assert await signing.open_due() == 1 and await signing.open_due() == 0
        assert [p["title"] for p in w.pushed] == ["Sign: Fund the bank"] and signing.waiting() == 1
        assert json.loads(signing.QUEUE_FILE.read_text())[0]["after"] == 0     # a restart stays quiet
        st, _ = await w.post("/api/sign/start", mode="run", id=it["id"], sha=it["sha"], credential="finger")
        assert st == 200
    world.go(t)


def test_a_dry_run_is_allowed_before_the_time(world):
    async def t(w):
        it = await queued(w, after=time.time() + 600, check=["status"])
        st, _ = await w.post("/api/sign/start", mode="check", id=it["id"], sha=it["sha"], credential="finger")
        assert st == 200
        finish(w, it, "ok")
        await signing.settle(it)
        assert it["status"] == "pending" and it["after"] > time.time()
    world.go(t)


@pytest.mark.parametrize("after", ["soon", True, -5, time.time() + 90 * 86400])
def test_a_nonsense_time_is_refused(world, after):
    async def t(w):
        st, _ = await w.post("/agent/sign", script=str(w.script), title="x", after=after)
        assert st == 400 and not signing.ITEMS
    world.go(t)


def test_half_done_script_comes_back_by_itself(world):
    async def t(w):
        it = await started(w)
        at = int(time.time()) + 86400
        finish(w, it, LOCKED.format("Sat 2:30 PM PT", iso(at)))
        now = await signing.look("PANE-1", w.term, it["run"])
        assert now["state"] == "done" and now["again"] == at
        await signing.open_due()
        assert (it["status"], it["after"]) == ("pending", at) and it["half"]
        assert (await w.post("/api/sign/close", uuid="PANE-1"))[0] == 200
        it["after"], w.pushed[:] = time.time() - 1, []
        assert await signing.open_due() == 1 and len(w.pushed) == 1
    world.go(t)


@pytest.mark.parametrize("text,rc", [
    (LOCKED.format("then", iso(time.time() + 900)), 1),                  # failed
    (LOCKED.format("then", iso(time.time() - 900)), 0),                  # already past
    ("== re-run after boot verifies.", 0),
    (LOCKED.format("then", iso(time.time() + 900)) + "\nx" * 9, 0)])     # not its closing words
def test_not_a_second_run(text, rc):
    assert signing.rerun_at([(i, x) for i, x in enumerate(text.split("\n"))], rc) is None


def test_signing_tabs_are_known_even_after_they_finish(world):
    async def t(w):
        it = await started(w)
        assert signing.panes() == {"PANE-1"}
        it["run"] = None
        signing.load()
        assert "PANE-1" in signing.panes()
    world.go(t)


def test_a_tab_still_opening_is_not_a_closed_tab(world, monkeypatch):
    async def t(w):
        it = await started(w)
        it["run"]["uuid"] = ""
        await signing.open_due()
        assert it["status"] == "running"
        it["run"]["uuid"], w.term.closed = "PANE-1", True
        await signing.open_due()
        assert it["status"] == "running"                     # one miss proves nothing
        monkeypatch.setattr(signing, "LOST", 0)
        await signing.open_due()
        assert it["status"] == "stopped" and "closed" in it["result"]
    world.go(t)


def test_signing_tabs_stay_out_of_the_chat_list(monkeypatch):
    import server as srv
    seen = []

    async def row(uuid, s, files):
        seen.append(uuid)
        return {"uuid": uuid, "state": "idle", "name": uuid}

    async def tabs():
        return {"CHAT-1": None, "SIGN-1": None, "SIGN-2": None}

    async def nothing():
        pass
    for k, v in {"_fleet_row": row, "all_sessions": tabs, "read_fleet_files": dict, "_GROWN": None,
                 "_yield_to_opening_chat": nothing, "fleet_limits": lambda files: {}}.items():
        monkeypatch.setattr(srv, k, v)
    monkeypatch.setattr(signing, "PANES", {"SIGN-1": time.time()})
    monkeypatch.setattr(signing, "ITEMS", {"a": {"run": {"uuid": "SIGN-2"}}})
    rows, _ = asyncio.run(srv.build_fleet())
    assert [r["uuid"] for r in rows] == ["CHAT-1"] == seen


# ── a failed run, and the chat that fixes it ───────────────────────────────
STOP = "== step 5\nhttps://rpc.example/?api-key=abc123def\nSTOP: pin first, then re-run: the watcher must expect #4"


def test_a_failed_run_offers_one_chat_to_fix_it(world, tmp_path):
    async def t(w):
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        it = await started(w, dir=str(repo), args=["--go"], detail="Moves $5")
        assert (await w.post(f"/api/sign/{it['id']}/fix"))[0] == 409            # still running
        finish(w, it, STOP, 1)
        st, d = await w.post(f"/api/sign/{it['id']}/fix")
        assert st == 200 and d["uuid"] == "FIX-1" and d["new"]
        assert w.spawned[0]["dir"] == str(repo)
        said = w.spawned[0]["initial_prompt"]
        log = signing.LOGS / f"{it['id']}.txt"
        for x in ("Fund the bank", "pin first", str(log), '"staking", is still open', "dispatch-sign add"):
            assert x in said
        text = log.read_text()
        assert "== step 5" in text and "Arguments: --go" in text and "abc123def" not in text
        assert log.stat().st_mode & 0o777 == 0o600
        # Close shuts the tab. The log stays, and the card leads back to the same chat.
        assert (await w.post("/api/sign/close", uuid="PANE-1"))[0] == 200 and log.exists()
        card = (await (await w.client.get("/api/sign")).json())["items"][0]
        assert card["failed"] and card["fix"] == "FIX-1"
        assert (await w.post(f"/api/sign/{it['id']}/fix"))[1] == {"ok": True, "uuid": "FIX-1", "new": False}
        w.chats.clear()                                                         # both chats closed since
        assert (await w.post(f"/api/sign/{it['id']}/fix"))[1]["uuid"] == "FIX-2"
        assert "queued it is closed" in w.spawned[1]["initial_prompt"]
        # The fixing chat queues the script again: a fresh card, nothing left to fix.
        assert await queued(w, args=["--go"]) is it
        assert not it["fix"] and not signing.failed(it)
    world.go(t)


def test_a_double_tap_starts_one_chat(world):
    async def t(w):
        it = await started(w)
        finish(w, it, STOP, 1)
        got = await asyncio.gather(*[w.post(f"/api/sign/{it['id']}/fix") for _ in range(3)])
        assert {d["uuid"] for _st, d in got} == {"FIX-1"} and len(w.spawned) == 1
    world.go(t)


def test_a_failed_dry_run_can_be_fixed_and_a_good_one_not(world):
    async def t(w):
        it = await queued(w, check=["status"])
        for rc, want in ((0, 409), (1, 200)):
            await w.post("/api/sign/start", mode="check", id=it["id"], sha=it["sha"], credential="finger")
            finish(w, it, STOP, rc)
            assert (await w.post(f"/api/sign/{it['id']}/fix"))[0] == want
        assert "In the dry run it stopped" in w.spawned[0]["initial_prompt"] and it["status"] == "pending"
    world.go(t)


def test_a_failure_from_before_logs_were_kept_can_be_fixed(world):
    async def t(w):
        it = await queued(w)
        it.update(status="stopped", result="", finished=time.time())
        del it["fix"], it["dir"]
        assert (await w.post(f"/api/sign/{it['id']}/fix"))[0] == 200
        assert w.spawned[0]["dir"] == "" and "(none was kept)" in (signing.LOGS / f"{it['id']}.txt").read_text()
    world.go(t)


def test_a_chat_that_did_not_start_leaves_the_button(world):
    async def t(w):
        async def no(request):
            return web.json_response({"error": "no iTerm window open to spawn into"}, status=409)
        w.hooks.spawn = staticmethod(no)
        it = await started(w)
        finish(w, it, STOP, 1)
        assert (await w.post(f"/api/sign/{it['id']}/fix"))[0] == 409 and not it["fix"]
    world.go(t)


def test_the_first_message_fits_one_typed_line():
    import server
    it = {"id": "a" * 12, "title": "T" * 120, "status": "stopped", "result": "x\n" * 900, "uuid": "C"}
    said = signing.fix_prompt(it, signing.LOGS / "aaaaaaaaaaaa.txt", "c" * 200, True)
    assert "\n" not in said and len(said) <= server.INITIAL_PROMPT_MAX


def test_secrets_are_scrubbed():
    seen = signing.scrub("https://x.io/?dkey=AbC123 https://e.g/v2/abcdefghijklmnopqrstuvwx "
                         "bot123456789:AAabcdefghijklmnopqrstuv Bearer abcdefghijklmnop "
                         "vaulto-key-1." + "Zz" * 85 + " sha256 d57b9b753c1c2582033aa066eead7e1a")
    for s in ("AbC123", "abcdefghijkl", "AAabc", "ZzZz"):
        assert s not in seen
    assert "d57b9b753c1c2582033aa066eead7e1a" in seen


def test_a_worktree_leads_to_its_main_checkout(tmp_path):
    main, wt = tmp_path / "repo", tmp_path / "wt"
    (main / ".git").mkdir(parents=True)
    (wt / "deep").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {main}/.git/worktrees/wt\n")
    assert signing.project_dir(str(wt / "deep")) == str(main)
    assert signing.project_dir(str(main)) == str(main)
    assert signing.project_dir(str(tmp_path / "gone")) == "" == signing.project_dir("")
