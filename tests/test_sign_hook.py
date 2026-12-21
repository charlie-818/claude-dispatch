"""sign-hook: which closing messages send a chat back to queue something."""
import json
import os
import pathlib
import subprocess
import sys
import time

import pytest

HOOK = pathlib.Path(__file__).parent.parent / "sign-hook"


@pytest.fixture
def stop(tmp_path):
    sh = tmp_path / "go caps.sh".replace(" ", "-")
    sh.write_text('read -r -p "type yes: " a </dev/tty')
    (tmp_path / "wrap.sh").write_text(f"exec {sh} --go")
    (tmp_path / "quiet.sh").write_text("echo hi")
    (tmp_path / "notes.md").write_text("type yes")

    def run(msg, sid="s1", token="t", queue=None, **kw):
        (tmp_path / "queue.json").write_text(json.dumps(queue or []))
        env = {k: v for k, v in os.environ.items() if k != "DISPATCH_AGENT_TOKEN"}
        env |= {"SIGN_QUEUE_FILE": str(tmp_path / "queue.json"), "SIGN_HOOK_STATE": str(tmp_path / "seen.json")}
        if token:
            env["DISPATCH_AGENT_TOKEN"] = token
        p = subprocess.run([sys.executable, "-I", str(HOOK)], env=env, text=True, capture_output=True,
                           input=json.dumps({"session_id": sid, "cwd": str(tmp_path),
                                             "last_assistant_message": msg.replace("@", str(tmp_path)), **kw}))
        assert p.returncode == 0 and not p.stderr, p.stderr
        return json.loads(p.stdout)["reason"] if p.stdout else ""
    run.dir = tmp_path
    return run


ASKS = ["**Your step after 2:30 PM PT:**\n```\n@/go-caps.sh --go\n```",
        "Run it in your own terminal:\n\n```bash\n! @/go-caps.sh --go\n```",
        "Proposals are approved. You run `@/go-caps.sh --go` after the lock.",
        "Then:\n```\nEMAIL=me@x.com @/go-caps.sh --go\n```".replace("me@x", "me(at)x"),
        "Run this:\n```\n@/wrap.sh\n```",
        "Plug in the Ledger and run:\n```\nsquads-multisig-cli vote --keypair usb://ledger\n```"]


@pytest.mark.parametrize("msg", ASKS)
def test_sends_the_chat_back_to_queue_it(stop, msg):
    assert "dispatch-sign add" in stop(msg)


@pytest.mark.parametrize("msg", [
    "All done. 64 tests pass.",
    "**Undo:** the rollback is\n```\n@/go-caps.sh --rollback\n```",
    "Please keep holding `@/go-caps.sh --go` until I say it is clear.",
    "I'm running `@/go-caps.sh --go` now.",
    "Check the state:\n```\n@/go-caps.sh status\n```",
    "Run this:\n```\n@/quiet.sh\n```",
    "Run through `@/notes.md` first.",
    "Run this:\n```\n@/missing.sh --go\n```",
    "It is on your Sign list: `@/go-caps.sh --go`, opens 3:31 PM.",
    "```\nunclosed 'quote\n"])
def test_leaves_other_messages_alone(stop, msg):
    assert stop(msg) == ""


def test_asks_each_chat_once(stop):
    assert stop(ASKS[0]) and not stop(ASKS[0]) and stop(ASKS[0], sid="s2")


def test_never_loops_and_needs_a_dispatch_pane(stop):
    assert not stop(ASKS[0], stop_hook_active=True)
    assert not stop(ASKS[0], token=None)
    assert stop(ASKS[0])                        # neither of those used up its one question


@pytest.mark.parametrize("status,finished,sent_back", [
    ("pending", None, False), ("running", None, False),
    ("done", time.time() - 60, False), ("done", time.time() - 86400, True), ("dismissed", 1, True)])
def test_already_on_the_list(stop, status, finished, sent_back):
    item = {"script": str(stop.dir / "go-caps.sh"), "status": status, "finished": finished}
    assert bool(stop(ASKS[0], queue=[item])) == sent_back


def test_broken_input_never_blocks(stop):
    p = subprocess.run([sys.executable, "-I", str(HOOK)], input="not json", text=True, capture_output=True)
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")


def test_cli_takes_arguments_that_start_with_a_dash(tmp_path):
    """--args "--go" is the usual case, and argparse alone refuses it."""
    import http.server
    import threading
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"id": "x", "needs": [], "after": 0}')

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env = os.environ | {"DISPATCH_URL": f"http://127.0.0.1:{srv.server_port}", "DISPATCH_AGENT_TOKEN": "t"}
    sh = tmp_path / "x.sh"
    sh.write_text('[ "$1" = --dry-run ] && echo "REHEARSED: nothing sent"')
    r = subprocess.run([sys.executable, str(HOOK.parent / "dispatch-sign"), "add", str(sh), "--title", "t", "--args",
                        "--go --fast", "--check", "--dry-run", "--after", "2030-01-01T00:00Z"],
                       env=env, text=True, capture_output=True)
    srv.shutdown()
    assert r.returncode == 0, r.stderr
    assert (got[0]["args"], got[0]["check"], got[0]["after"]) == (["--go", "--fast"], ["--dry-run"], 1893456000)
