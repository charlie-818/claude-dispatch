"""Cloud chats: started here, run by Anthropic, never uploaded without a yes."""
import asyncio
import json
import os
import stat
import subprocess

import pytest

import cloud
import server as srv

SID = "session_01TmRyMeJ8UGe67EYwE77uqa"

FAKE = r'''#!/usr/bin/env python3
import json, os, sys, tty
args = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(args) + "\n")
if "-p" in args:
    if "fail" in args[1]:
        sys.exit("Error: this session was archived")
    print(json.dumps({"ok": True, "session_id": "x"})); sys.exit()
if os.path.exists("ASK"):
    tty.setcbreak(0)
    print("Upload this repository to Anthropic?\n\x1b[1m❯\x1b[5GNo, don't start\n  Yes, upload it", flush=True)
    if os.read(0, 3) != b"\x1b[B": sys.exit("Error: refused")
    print("  No, don't start\n\x1b[1m❯\x1b[1CYes, upload it", flush=True)
    if os.read(0, 1) not in (b"\r", b"\n"): sys.exit("Error: refused")
    open("UPLOADED", "w").close()
if os.path.exists("BROKEN"):
    sys.exit("Error: cloud sessions are not enabled")
print("\x1b[?25hCreated cloud session: Fix the\x1b[1Cbug\nView: https://claude.ai/code/%s?from=cli" % os.environ["FAKE_SID"])
print("x" * 20000)
'''


@pytest.fixture
def world(monkeypatch, tmp_path):
    fake = tmp_path / "claude"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    log = tmp_path / "log"
    log.touch()
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_SID", SID)
    monkeypatch.setenv("DISPATCH_AGENT_TOKEN", "secret")
    monkeypatch.setattr(cloud, "FILE", tmp_path / "chats.json")
    monkeypatch.setattr(cloud, "CHATS", [])
    monkeypatch.setattr(cloud, "WORKTREES", tmp_path / "wt")
    monkeypatch.setattr(cloud, "CREATE_TIMEOUT", 10)
    calls = lambda: [json.loads(x) for x in log.read_text().splitlines()]  # noqa: E731
    return str(fake), repo, calls


def test_create_remembers_the_chat(world):
    fake, repo, calls = world
    chat = asyncio.run(cloud.create(fake, str(repo), "  --fix the bug "))
    assert (chat["id"], chat["title"]) == (SID, "Fix the bug")
    assert calls() == [["--cloud=--fix the bug"]]
    assert cloud._load() == [chat]
    assert stat.S_IMODE(os.stat(cloud.FILE).st_mode) == 0o600
    assert cloud.rows()[0]["url"] == f"https://claude.ai/code/{SID}"


def test_never_uploads_without_a_yes(world):
    fake, repo, _ = world
    (repo / "ASK").touch()
    with pytest.raises(cloud.NeedsUpload):
        asyncio.run(cloud.create(fake, str(repo), "x"))
    assert not (repo / "UPLOADED").exists() and cloud.CHATS == []
    asyncio.run(cloud.create(fake, str(repo), "x", upload=True))
    assert (repo / "UPLOADED").exists() and len(cloud.CHATS) == 1


def test_create_says_why_it_failed(world):
    fake, repo, calls = world
    (repo / "BROKEN").touch()
    with pytest.raises(cloud.CloudError, match="not enabled"):
        asyncio.run(cloud.create(fake, str(repo), "x"))
    for bad in ("", "  ", None, "y" * (cloud.TEXT_MAX + 1), f"https://claude.ai/code/{SID}"):
        with pytest.raises(cloud.CloudError):
            asyncio.run(cloud.create(fake, str(repo), bad))
    with pytest.raises(cloud.CloudError, match="git repo"):
        asyncio.run(cloud.create(fake, str(repo.parent), "x"))
    assert len(calls()) == 1


def test_send(world):
    fake, repo, calls = world
    asyncio.run(cloud.create(fake, str(repo), "x"))
    asyncio.run(cloud.send(fake, SID, "-p go on"))
    assert calls()[-1] == ["-p", " -p go on", f"--cloud={SID}", "--output-format", "json"]
    with pytest.raises(cloud.CloudError, match="archived"):
        asyncio.run(cloud.send(fake, SID, "fail"))
    with pytest.raises(cloud.CloudError, match="no such"):
        asyncio.run(cloud.send(fake, "session_01unknownunknown", "hi"))


def test_comes_back_in_its_own_worktree(world):
    fake, repo, _ = world
    chat = asyncio.run(cloud.create(fake, str(repo), "x"))
    path = cloud.worktree(chat)
    assert path == cloud.worktree(chat) and path != str(repo)
    assert os.path.exists(os.path.join(path, ".git"))
    head = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"],
                          capture_output=True, text=True).stdout.strip()
    assert head == "main"


def test_child_env_has_no_pane_token(monkeypatch):
    monkeypatch.setenv("DISPATCH_AGENT_TOKEN", "secret")
    assert "DISPATCH_AGENT_TOKEN" not in cloud._env()


def test_only_true_counts_as_a_yes(world, monkeypatch):
    fake, repo, _ = world
    seen = []

    async def create(_bin, _dir, _task, upload=False):
        seen.append(upload)
        raise cloud.NeedsUpload("not linked")

    monkeypatch.setattr(cloud, "create", create)
    monkeypatch.setattr(srv, "trust_dir", lambda p: None)
    handler = srv.api_cloud_start.write[1]
    for v in (None, "true", 1, True):
        r = asyncio.run(handler({"_body": {"dir": str(repo), "task": "x", "upload": v}}))
        assert r.status == 409 and json.loads(r.text)["needs_upload"] is True
    assert seen == [False, False, False, True]


class AgentRequest:
    headers, remote = {}, "127.0.0.1"

    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


@pytest.fixture
def pushed(world, monkeypatch, tmp_path):
    """The repo with everything on its remote, and a pane allowed to hand it over."""
    fake, repo, calls = world
    bare = tmp_path / "github.com" / "r.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    # reads as GitHub, resolves to the local bare repo
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/o/r.git"], check=True)
    real = cloud._git

    def git(dir_, *args):
        if args[:1] == ("remote",):
            return real(dir_, *args)
        return real(dir_, "-c", f"url.file://{bare}.insteadOf=https://github.com/o/r.git", *args)

    monkeypatch.setattr(cloud, "_git", git)
    git(str(repo), "push", "-q", "origin", "main")
    monkeypatch.setattr(srv, "PANE_TOKENS", {"tok": "PANE"})
    monkeypatch.setattr(srv, "_claude_bin", lambda: fake)
    monkeypatch.setattr(srv.auth, "audit", lambda *a, **k: None)

    async def sessions():
        return {"PANE": object()}

    monkeypatch.setattr(srv, "all_sessions", sessions)

    def hand(token="tok"):
        r = asyncio.run(srv.agent_cloud(AgentRequest(
            {"token": token, "dir": str(repo), "task": "fix it", "upload": True})))
        return r.status, json.loads(r.text)

    return repo, calls, hand


def test_handoff_starts_and_stops_at_a_pr(pushed):
    _repo, calls, hand = pushed
    status, d = hand()
    assert status == 200 and d["url"].endswith(SID)
    assert calls()[0][0].startswith("--cloud=fix it") and "Never merge, deploy" in calls()[0][0]


def test_handoff_never_uploads(pushed):
    repo, _calls, hand = pushed
    (repo / "ASK").touch()
    status, d = hand()                     # its body asked for upload: true
    assert status == 409 and not d["unsure"]
    assert not (repo / "UPLOADED").exists()


def test_handoff_refuses_work_github_does_not_have(pushed):
    repo, calls, hand = pushed
    g = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*g, "commit", "-q", "--allow-empty", "-m", "y"], check=True)
    assert "1 unpushed" in hand()[1]["error"]
    subprocess.run([*g, "checkout", "-q", "-b", "mine"], check=True)
    assert "not on GitHub" in hand()[1]["error"]
    subprocess.run([*g, "checkout", "-q", "--detach"], check=True)
    assert "not on a branch" in hand()[1]["error"]
    subprocess.run([*g, "remote", "set-url", "origin", "https://example.com/r.git"], check=True)
    subprocess.run([*g, "checkout", "-q", "main"], check=True)
    assert "not on GitHub" in hand()[1]["error"]
    assert calls() == []


def test_handoff_needs_a_pane_token(pushed):
    _repo, calls, hand = pushed
    assert hand("nope")[0] in (401, 403) and calls() == []


def test_a_timeout_is_reported_as_unsure(pushed, monkeypatch):
    _repo, _calls, hand = pushed

    async def create(*_a, **_k):
        raise cloud.Unsure("look first")

    monkeypatch.setattr(cloud, "create", create)
    assert hand()[1]["unsure"] is True
