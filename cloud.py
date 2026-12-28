"""Cloud chats: Claude Code sessions that run on Anthropic's machines, not on this Mac.

What the CLI gives us, and so what Dispatch can do:

  claude --cloud=<task>            creates a chat, prints its id and link, and exits
  claude -p <text> --cloud=<id>    sends it a message and exits
  claude --teleport <id>           opens a copy of the conversation in a local pane

There is no supported way to list cloud chats or to read whether one is working, so
this keeps its own list of the chats started here and never claims a status.

Creating needs a terminal: the CLI may stop to ask before it uploads a repo that it
can't start from GitHub. That upload is the owner's decision. Unless the caller says
yes, the question is refused and NeedsUpload is raised.
"""
import asyncio
import fcntl
import json
import os
import pathlib
import pty
import re
import signal
import struct
import subprocess
import termios
import time

FILE = pathlib.Path(__file__).parent / ".cloud_chats.json"
WORKTREES = pathlib.Path.home() / ".dispatch-cloud"
TEXT_MAX = 8000
KEEP = 50
CREATE_TIMEOUT = 90
ID = re.compile(r"session_[A-Za-z0-9]{10,64}")
_CREATED = re.compile(r"Created cloud session:[ \t]*([^\r\n]*)")
_MOVE_RIGHT = re.compile(r"\x1b\[\d*C")
_ESC = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][0-9A-Z]|[ -~])")


class CloudError(Exception):
    """Something the owner should read."""


class Unsure(CloudError):
    """It may have started: nobody should do the task again without looking."""


class NeedsUpload(CloudError):
    """The repo can't start from GitHub, and nobody has agreed to upload it."""


def _load():
    try:
        rows = json.loads(FILE.read_text())
        return [r for r in rows if ID.fullmatch(str(r.get("id")))]
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"  [cloud] could not read {FILE.name}: {type(e).__name__}: {e}", flush=True)
        return []


CHATS = _load()             # newest first


def _save():
    tmp = FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(CHATS, f, indent=1)
    os.replace(tmp, FILE)


def url(sid):
    return f"https://claude.ai/code/{sid}"


def rows():
    return [{**c, "url": url(c["id"])} for c in CHATS]


def get(sid):
    return next((c for c in CHATS if c["id"] == sid), None)


def forget(sid):
    """Drop a chat from our list. The chat itself stays in the owner's Claude account."""
    c = get(sid)
    if c:
        CHATS.remove(c)
        _save()
    return bool(c)


def clean_text(text):
    if not isinstance(text, str) or not text.strip():
        raise CloudError("write a message first")
    text = text.strip()
    if len(text) > TEXT_MAX:
        raise CloudError(f"too long, the limit is {TEXT_MAX} characters")
    return text


def plain(raw):
    """Terminal output as text. The TUI moves the cursor right instead of printing spaces."""
    return _ESC.sub("", _MOVE_RIGHT.sub(" ", raw.decode("utf-8", "replace")))


def _env():
    # A cloud chat must not look like it belongs to the pane that runs the server.
    drop = ("DISPATCH_AGENT_TOKEN", "DISPATCH_URL", "ITERM_SESSION_ID", "CLAUDECODE")
    return {**{k: v for k, v in os.environ.items() if k not in drop},
            "TERM": "xterm-256color"}


def _git(dir_, *args):
    r = subprocess.run(["git", "-C", dir_, *args], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise CloudError((r.stderr.strip().splitlines() or ["git failed"])[-1])
    return r.stdout.strip()


def _own_terminal():
    """Runs in the child: make stdin its controlling terminal."""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


async def _run_create(binary, dir_, task, upload):
    """Run `claude --cloud` on a private terminal; return what it printed."""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 160, 0, 0))
    os.set_blocking(master, False)
    proc = None
    buf, answered = b"", False
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, f"--cloud={task}", cwd=dir_, env=_env(), stdin=slave, stdout=slave,
            stderr=slave, start_new_session=True, preexec_fn=_own_terminal)
        os.close(slave)
        slave = -1
        deadline = time.monotonic() + CREATE_TIMEOUT
        while time.monotonic() < deadline:
            done = proc.returncode is not None
            try:
                while chunk := os.read(master, 65536):
                    buf += chunk
            except BlockingIOError:
                pass
            except OSError:             # the other end closed
                pass
            text = plain(buf)
            if done or (_CREATED.search(text) and ID.search(text)):
                return text
            if "Upload this repository" in text and not answered:
                if not upload:
                    raise NeedsUpload("this repo isn't linked to Claude through GitHub")
                if "Yes, upload" in text:
                    answered = True
                    mark = len(buf)
                    os.write(master, b"\x1b[B")         # "No" is the default
                    await asyncio.sleep(0.5)
                    try:
                        buf += os.read(master, 65536)
                    except OSError:
                        pass
                    # Only confirm once the cursor is seen on Yes.
                    if not re.search(r"❯\s*Yes", plain(buf[mark:])):
                        raise CloudError("could not answer the upload question, start this one on the Mac")
                    os.write(master, b"\r")
            await asyncio.sleep(0.15)
        raise Unsure("Claude Code didn't finish starting the chat, look in Claude before trying again")
    finally:
        # Let a finished create exit by itself, reading as it goes. On macOS a process
        # can't exit while its terminal holds unread output, not even when killed, so
        # the terminal closes before anything waits on the process.
        grace = time.monotonic() + (3 if _CREATED.search(plain(buf)) else 0)
        while proc and proc.returncode is None and time.monotonic() < grace:
            try:
                os.read(master, 65536)
            except OSError:
                pass
            await asyncio.sleep(0.05)
        if slave >= 0:
            os.close(slave)
        os.close(master)
        if proc and proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                print(f"  [cloud] claude {proc.pid} did not exit", flush=True)


# Added to a task a chat hands over by itself, where the owner didn't write the words.
HANDOFF = """

You are running in the cloud, handed this task by a chat on the owner's Mac. Work on a
new branch and finish with a pull request that says what you tested and what you could
not. Never merge, deploy, or push to the default branch. You have no keys or live
systems: if the task turns out to need them, stop and say so."""


def handoff_block(dir_):
    """Why this checkout can't be handed to the cloud, or None.

    A cloud chat clones the current branch from GitHub, so anything not pushed would
    silently be missing from it.
    """
    try:
        branch = _git(dir_, "branch", "--show-current")
        if not branch:
            return "this checkout is not on a branch"
        remote = _git(dir_, "remote", "get-url", "origin")
        if not re.search(r"(?:@|//|\.)github\.com[:/]", remote):
            return "this repo is not on GitHub"
        if not _git(dir_, "ls-remote", "--heads", "origin", f"refs/heads/{branch}"):
            return f"branch {branch} is not on GitHub"
        _git(dir_, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        ahead = _git(dir_, "rev-list", "--count", f"refs/remotes/origin/{branch}..HEAD")
        if ahead != "0":
            return f"branch {branch} has {ahead} unpushed commit(s)"
    except (CloudError, OSError, subprocess.SubprocessError) as e:
        return f"could not check the repo: {e}"
    return None


async def create(binary, dir_, task, upload=False):
    """Start a cloud chat on the repo at `dir_` and remember it."""
    task = clean_text(task)
    if ID.search(task.split()[0]):
        raise CloudError("start with the task, not a chat link")   # the CLI would attach instead
    try:
        await asyncio.to_thread(_git, dir_, "rev-parse", "--verify", "HEAD")
    except CloudError:
        raise CloudError("cloud chats need a git repo with at least one commit") from None
    # A leading dash is fine: the text is joined to the flag.
    text = await _run_create(binary, dir_, task, upload)
    made, sid = _CREATED.search(text), ID.search(text)
    if not (made and sid):
        said = [ln.strip() for ln in text.splitlines() if ln.strip()]
        raise CloudError((said or ["Claude Code printed nothing"])[-1][:300])
    now = time.time()
    chat = {"id": sid.group(), "title": made.group(1).strip() or task[:60], "dir": dir_,
            "task": task[:300], "created": now, "last": now}
    CHATS.insert(0, chat)
    del CHATS[KEEP:]
    _save()
    return chat


async def send(binary, sid, text):
    """Send a follow-up. Returns once the cloud has taken it, not once it's answered."""
    chat, text = get(sid), clean_text(text)
    if not chat:
        raise CloudError("no such cloud chat")
    if text.startswith("-"):
        text = " " + text               # never let a message read as a flag
    home = str(pathlib.Path.home())
    proc = await asyncio.create_subprocess_exec(
        binary, "-p", text, f"--cloud={sid}", "--output-format", "json",
        cwd=chat["dir"] if os.path.isdir(chat["dir"]) else home, env=_env(),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 60)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise CloudError("no answer from the cloud, check the chat before sending again") from None
    try:
        ok = json.loads(out).get("ok") is True
    except (ValueError, AttributeError):
        ok = False
    if not ok or proc.returncode:
        said = plain(err or out).strip().splitlines()
        raise CloudError((said or ["the message was not sent"])[-1][:300])
    chat["last"] = time.time()
    _save()


def worktree(chat):
    """A checkout of its own for a chat coming back to this Mac.

    Teleport switches branches where it runs, and several chats can share the owner's
    checkout, so it never runs there.
    """
    if not os.path.isdir(chat["dir"]):
        raise CloudError("its folder is no longer on this Mac")
    top = _git(chat["dir"], "rev-parse", "--show-toplevel")
    path = WORKTREES / f"{os.path.basename(top)}-{chat['id'][-8:]}"
    if not path.exists():
        WORKTREES.mkdir(mode=0o700, exist_ok=True)
        _git(top, "worktree", "add", "--detach", str(path), "HEAD")
    return str(path)
