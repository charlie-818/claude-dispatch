"""The orchestrator: one Claude chat that can read and prompt every other chat.

It is an ordinary pane. What makes it the orchestrator is the token it was started
with: the /agent/fleet/* routes answer to that token and to no other pane's. Each one
runs the handler the phone uses for the same thing, so the pane checks, the pins and
the audit log all still apply, and a prompt arrives in the other chat exactly as if the
owner had typed it.

The agent's side is the `dispatch-fleet` command. The board is also put in front of the
orchestrator with every message the owner sends it, by a hook in its own folder.
"""
import asyncio
import json
import os
import pathlib
import re
import secrets
import time

from aiohttp import web

HERE = pathlib.Path(__file__).resolve().parent
FILE = HERE / ".orchestrator.json"
CLOSED_FILE = HERE / ".orchestrator_closed.json"
GUIDE = HERE / "orchestrator.md"
ORCH_MODEL = "claude-fable-5-2"   # pinned in its folder's settings.json; never switch it
HOME = pathlib.Path(os.environ.get("DISPATCH_ORCH_DIR") or "~/.dispatch/orchestrator").expanduser()
NAME = "Orchestrator"
FIRST_PROMPT = ("Brief me: what each chat is doing, what is waiting on me, and which of the "
                "recommended next prompts you would send. Send nothing yet.")
START_GRACE = 30        # s a new pane may take to show up in the fleet
TAKE_GRACE = 20         # s a chat may take to start on a prompt it was sent
BRIEFS_AT_ONCE = 3      # each one is a `claude -p` call
BRIEF_WAIT = 90         # s the board waits for briefs before going out without them
TEXT_MAX = 20_000
TYPE_ROW = re.compile(r"type something", re.I)      # the free-text row of a Claude question
TYPE_OPENS = 0.5        # s that row takes to become a text field
SETTLE = 10             # s an answered question may take to leave the screen
ACT_AGE = 2             # s the fleet picture may be old before something is done to a chat
CLOSED_KEEP = 3 * 86400 # s a closed chat stays on the `closed` list, ready to resume
CLOSED_SHOW = 15        # how many of them `closed` lists

H = None                # hooks from server.py, see register()
SENT = {}               # pane uuid -> {"at", "prompts"}: the last prompt sent there
SHOWN = {}              # pane uuid -> the question the orchestrator last saw there
ANSWERED = {}           # pane uuid -> (the question it answered there, when)
SWITCHING = {}          # pane uuid -> (task, resumes): a chat changing its own model or effort
LIVE = {}               # pane uuid -> what a closed chat is remembered by, for every open chat
CLOSED = {}             # pane uuid -> the same, plus "at": chats that closed, newest kept
_started = 0.0
_acted = 0.0            # when it last did something to a chat
_open_lock = asyncio.Lock()
_brief_sem = asyncio.Semaphore(BRIEFS_AT_ONCE)
_tasks = set()


def _load():
    try:
        d = json.loads(FILE.read_text())
        return {k: d.get(k) for k in ("uuid", "sid", "token")}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"  [orch] could not read {FILE.name}: {type(e).__name__}: {e}", flush=True)
        return {}


STATE = _load()         # {"uuid": its pane, "sid": its chat, "token": what it proves itself with}


def _save():
    tmp = FILE.with_suffix(".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(STATE, f)
        os.replace(tmp, FILE)
    except OSError as e:
        print(f"  [orch] save failed: {e}", flush=True)


def _load_closed():
    try:
        d = json.loads(CLOSED_FILE.read_text())
        return d.get("live") or {}, d.get("closed") or {}
    except (OSError, ValueError, AttributeError):
        return {}, {}


def _save_closed():
    tmp = CLOSED_FILE.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps({"live": LIVE, "closed": CLOSED}))
        os.replace(tmp, CLOSED_FILE)
    except OSError as e:
        print(f"  [orch] could not save closed chats: {e}", flush=True)


LIVE, CLOSED = _load_closed()


def _track(rows, now):
    """Remember every open chat by what it would take to bring it back (its session
    and folder) and what it was about, and move the ones that left to CLOSED, so the
    orchestrator can reopen the chat that already holds a task's context rather than
    explain the task again to a new one."""
    live = {r["uuid"]: r for r in rows
            if not r.get("orch") and r.get("state") != "ended" and r.get("sid")}
    changed = False
    for uuid, r in live.items():
        was = LIVE.get(uuid) or {}
        keep = {"sid": r["sid"], "name": r.get("name"), "cwd": r.get("cwd"),
                "provider": r.get("provider") or "claude", "ctx": r.get("ctx"),
                "prompts": r.get("prompts") or 0, "about": was.get("about") or r.get("gist")}
        if keep != was:
            LIVE[uuid], changed = keep, True
    sids = {r["sid"] for r in live.values()}
    for uuid in [u for u in LIVE if u not in live]:
        CLOSED[uuid] = {**LIVE.pop(uuid), "at": now}
        changed = True
    for uuid in [u for u, c in CLOSED.items() if c.get("sid") in sids or now - c.get("at", 0) > CLOSED_KEEP]:
        del CLOSED[uuid]            # reopened (a resume is a new pane), or too old
        changed = True
    if changed:
        _save_closed()


def _about(uuid, text):
    """The brief the board showed, a better memory of a chat than its gist."""
    if text and uuid in LIVE and LIVE[uuid].get("about") != text:
        LIVE[uuid]["about"] = text
        _save_closed()


def mark(rows):
    """Flag the orchestrator's fleet row, and keep hold of its chat when that chat
    moves to another pane (a resume, iTerm restoring its windows) or is cleared."""
    uuid, sid = STATE.get("uuid"), STATE.get("sid")
    if not uuid:
        return
    live = {r["uuid"]: r for r in rows if r.get("state") != "ended"}
    if uuid in live:
        sid = live[uuid].get("sid") or sid
    elif sid:
        uuid = next((u for u, r in live.items() if r.get("sid") == sid), uuid)
    if (uuid, sid) != (STATE["uuid"], STATE.get("sid")):
        STATE.update(uuid=uuid, sid=sid)
        _save()
    if uuid in live:
        live[uuid].update(orch=True, name=NAME)


def token_for(sid):
    """The token a resumed pane must be started with, if this chat is the orchestrator."""
    return STATE.get("token") if sid and STATE.get("sid") == sid else None


# ── starting it (phone side) ───────────────────────────────────────────────
def prepare_home():
    """Its folder: the guide it reads at start, and the hook that shows it the board.
    Written on every start, so an update to either one reaches it."""
    (HOME / ".claude").mkdir(parents=True, exist_ok=True)
    (HOME / "CLAUDE.md").write_text(GUIDE.read_text())
    cmd = f"'{HERE / 'dispatch-fleet'}' board --hook"
    hook = {"type": "command", "command": cmd, "timeout": 20}
    # After a compaction (or a resume, or /clear) the boards it was shown are gone or
    # summarised, and the summary still names chats that have since closed: start it
    # over from a full board, which also resets what the per-message board diffs from.
    fresh = {"type": "command", "command": cmd + " --full", "timeout": 20}
    (HOME / ".claude" / "settings.json").write_text(
        json.dumps({"model": ORCH_MODEL,               # the one chat on Fable; all else is Opus
                    "permissions": {"defaultMode": "bypassPermissions"},
                    "hooks": {"UserPromptSubmit": [{"hooks": [hook]}],
                              "SessionStart": [{"matcher": m, "hooks": [fresh]}
                                               for m in ("compact", "resume", "clear")]}},
                   indent=2))


async def _live_pane():
    uuid = STATE.get("uuid")
    if not uuid or uuid not in await H.sessions():
        return None
    row = next((r for r in await H.rows() if r["uuid"] == uuid), None)
    if row is None:
        return uuid if time.time() - _started < START_GRACE else None
    return uuid if row.get("state") != "ended" else None


async def api_open(request):
    """Open the orchestrator: the running one, else its last chat resumed, else a new one."""
    global _started
    async with _open_lock:                      # two taps must not make two of them
        uuid = await _live_pane()
        if uuid:
            return web.json_response({"uuid": uuid, "how": "open"})
        try:
            prepare_home()
        except OSError as e:
            return web.json_response({"error": f"could not write {HOME}: {e.strerror or e}"}, status=500)
        how, sid = "resumed", STATE.get("sid")
        if sid and STATE.get("token") and H.resumable(sid):
            uuid, err = await H.resume(sid, str(HOME))
            if err:
                return web.json_response({"error": err}, status=409)
        else:
            how = "new"
            request["_body"] = {"dir": str(HOME), "provider": "claude", "initial_prompt": FIRST_PROMPT}
            res = await H.spawn(request)
            if res.status != 200:
                return res
            uuid = json.loads(res.text)["uuid"]
            STATE.update(sid=None, token=H.token_of(uuid))
        STATE["uuid"], _started = uuid, time.time()
        _save()
        try:
            H.pin(uuid)
        except OSError as e:
            print(f"  [orch] could not pin it: {e}", flush=True)
        print(f"  [orch] {how} in pane {uuid}", flush=True)
        return web.json_response({"uuid": uuid, "how": how})


# ── what it can do (agent side) ────────────────────────────────────────────
class Refuse(Exception):
    def __init__(self, msg, status=400, **extra):
        super().__init__(msg)
        self.status, self.body = status, {"error": msg, **extra}


def switching(uuid, task, resumes):
    """A chat asked for another model or effort. It ends its turn for that, and with
    `resumes` its task is then typed in again: until then it only looks finished."""
    SWITCHING[uuid] = (task, resumes)


async def _rows(age=10):
    """The fleet, never from before the last thing the orchestrator did to it, and
    without a question it just answered that is still on the screen."""
    now = time.time()
    rows = await H.rows(min(age, now - _acted))
    _track(rows, now)
    out = []
    for r in rows:
        key, at = ANSWERED.get(r["uuid"], (None, 0))
        if r.get("prompt") and now - at < SETTLE and _ask_key(r["prompt"]) == key:
            r = {**r, "prompt": None, "state": "working"}
        task, resumes = SWITCHING.get(r["uuid"], (None, False))
        if task and not task.done() and r.get("state") == "idle" and not r.get("prompt"):
            r = {**r, "state": "working"}
            if resumes:
                SENT[r["uuid"]] = {"at": now, "prompts": r.get("prompts") or 0}
        out.append(r)
    return out


async def _act(request, what, body):
    """Run one of the phone's own handlers; its refusal becomes ours."""
    global _acted
    try:
        res = await H.act(request, what, body)
    finally:
        _acted = time.time()
    out = json.loads(res.text)
    if res.status >= 400:
        raise Refuse(out.get("error") or "failed", res.status)
    return out


def _ask(prompt):
    """A question on a chat's screen, in the shape the CLI prints."""
    if not prompt:
        return None
    return {"question": prompt.get("question") or "", "multi": bool(prompt.get("multi")),
            "warning": prompt.get("explain") or prompt.get("warning") or None,
            "options": [{"n": i + 1, "label": o.get("label") or "", "desc": o.get("desc") or "",
                         "checked": bool(o.get("checked"))}
                        for i, o in enumerate(prompt.get("options") or [])]}


def _ask_key(prompt):
    return json.dumps([prompt.get("question"), [o.get("label") for o in prompt.get("options") or []]])


def _shown(uuid, prompt):
    if prompt:
        SHOWN[uuid] = _ask_key(prompt)
    return _ask(prompt)


def _pick(rows, chat):
    """The one row a chat id (or its exact name) means."""
    want = str(chat or "").strip()
    if not want:
        raise Refuse("which chat? give its id from the board")
    hits = [r for r in rows if len(want) >= 4 and r["uuid"].startswith(want.upper())] \
        or [r for r in rows if (r.get("name") or "").lower() == want.lower()]
    if not hits:
        raise Refuse(f"no chat {want!r} on the board", 404)
    if len(hits) > 1:
        raise Refuse(f"{want!r} is {len(hits)} chats, use the id: "
                     + ", ".join(r["uuid"][:8] for r in hits), 409)
    if hits[0].get("orch"):
        raise Refuse("that is you")
    return hits[0]


def _unstarted(row, now):
    """True while a prompt we sent has not shown up in the chat's transcript."""
    sent = SENT.get(row["uuid"])
    return bool(sent) and (row.get("prompts") or 0) <= sent["prompts"]


def busy(row, now):
    """Is this chat still on something? Background agents count: a turn that handed
    work to them looks finished but is not. So does a prompt it has yet to pick up."""
    if row.get("prompt") or row.get("state") == "ended":
        return False
    if row.get("state") == "working" or row.get("subs") or row.get("bga"):
        return True
    return _unstarted(row, now) and \
        now - max(SENT[row["uuid"]]["at"], row.get("work_since") or 0) < TAKE_GRACE


def _state(row):
    return "asking" if row.get("prompt") else row.get("state") or "idle"


async def _brief(row, fresh):
    uuid = row["uuid"]
    if not fresh:
        return await H.brief(uuid, False)
    async with _brief_sem:
        return await H.brief(uuid, True)


def _keep(coro):
    t = asyncio.ensure_future(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


async def board(b, _request):
    """Every other chat: what it is, what it did, what it needs, what to send next.
    `cached` answers at once with the saved briefs and refreshes the rest behind it."""
    rows = [r for r in await _rows() if not r.get("orch") and r.get("state") != "ended"]
    briefs = {r["uuid"]: await _brief(r, False) for r in rows}
    # A chat in the middle of a turn has nothing settled to describe yet.
    stale = {r["uuid"]: _keep(_brief(r, True)) for r in rows
             if briefs[r["uuid"]].get("stale") and r.get("state") == "idle"}
    if stale and not b.get("cached"):
        await asyncio.wait(stale.values(), timeout=BRIEF_WAIT)
        for uuid, t in stale.items():
            if t.done() and not t.cancelled() and not t.exception():
                briefs[uuid] = t.result()
    out = []
    for r in rows:
        br, uuid = briefs[r["uuid"]], r["uuid"]
        _about(uuid, br.get("summary"))
        out.append({
            "id": uuid[:8], "name": r.get("name"), "state": _state(r), "provider": r.get("provider"),
            "model": r.get("model"), "effort": r.get("effort"), "ctx": r.get("ctx"),
            "cwd": r.get("cwd"), "pinned": bool(r.get("pinned")), "since": r.get("work_since"),
            "asked": H.asked(uuid), "about": br.get("summary") or r.get("gist"),
            "stale": bool(br.get("stale")), "need": None if br.get("stale") else br.get("need"),
            "next": [] if br.get("stale") else br.get("next") or [],
            "action": r.get("action") if r.get("state") == "working" else None,
            "agents": max(len(r.get("subs") or []), r.get("bga") or 0),
            "asks": _shown(uuid, r.get("prompt"))})
    rank = {"asking": 0, "working": 2}
    out.sort(key=lambda c: (rank.get(c["state"], 1), not c["need"], -(c["since"] or 0)))
    return {"host": H.host(), "chats": out}


async def read(b, _request):
    """The conversation in one chat: its first prompt, then the newest part."""
    row = _pick(await _rows(), b.get("chat"))
    try:
        chars = max(500, min(60_000, int(b.get("chars") or 6000)))
    except (TypeError, ValueError):
        raise Refuse("chars must be a number")
    text = await asyncio.to_thread(H.transcript, row["uuid"], chars)
    return {"id": row["uuid"][:8], "name": row["name"], "state": _state(row), "text": text,
            "asks": _shown(row["uuid"], row.get("prompt"))}


async def state(b, _request):
    """What `dispatch-fleet wait` polls."""
    row, now = _pick(await _rows(), b.get("chat")), time.time()
    return {"id": row["uuid"][:8], "name": row["name"], "state": _state(row), "busy": busy(row, now),
            "unstarted": _unstarted(row, now), "asks": _shown(row["uuid"], row.get("prompt"))}


async def send(b, request):
    """Prompt a chat. `next` sends the recommended prompt with that number instead."""
    row = _pick(await _rows(ACT_AGE), b.get("chat"))
    uuid, text, nxt = row["uuid"], b.get("text"), b.get("next")
    if row.get("state") == "ended":
        raise Refuse("that chat has ended", 409)
    task, _resumes = SWITCHING.get(uuid, (None, False))
    if task and not task.done():
        raise Refuse("it is switching its own model or effort, try again in a few seconds", 409)
    if nxt is not None:
        saved = await _brief(row, False)
        options = [] if saved.get("stale") else saved.get("next") or []
        if type(nxt) is not int or not 1 <= nxt <= len(options):
            raise Refuse("no such recommended prompt now, look at the board again", 409)
        text = options[nxt - 1]
    if not isinstance(text, str) or not text.strip():
        raise Refuse("nothing to send")
    if len(text) > TEXT_MAX:
        raise Refuse(f"over {TEXT_MAX} characters: put it in a file and send the path")
    # Typed into an open question, a prompt would pick options at random.
    prompt = await H.prompt(uuid)
    if prompt:
        raise Refuse("it is asking something, answer that first", 409, asks=_shown(uuid, prompt))
    before = {"at": time.time(), "prompts": row.get("prompts") or 0}
    out = await _act(request, "send", {"uuid": uuid, "text": text.strip(), "submit": True})
    SENT[uuid] = before
    return {**out, "id": uuid[:8], "name": row["name"], "sent": text.strip(), "queued": row.get("state") == "working"}


async def answer(b, request):
    """Choose an option in the question a chat is asking, or give `text` as the answer
    through its "Type something" row."""
    row = _pick(await _rows(ACT_AGE), b.get("chat"))
    uuid, want = row["uuid"], b.get("options")
    prompt = await H.prompt(uuid)
    if not prompt:
        raise Refuse("it is not asking anything", 409)
    if prompt.get("warning"):
        raise Refuse("this is a safety warning, only the owner answers those: tell them", 403,
                     asks=_shown(uuid, prompt))
    if SHOWN.get(uuid) != _ask_key(prompt):     # it moved on since the board was read
        raise Refuse("the question has changed, check it and answer again", 409, asks=_shown(uuid, prompt))
    opts, text = prompt.get("options") or [], (b.get("text") or "").strip()
    typed = next((i for i, o in enumerate(opts, 1) if TYPE_ROW.match(o.get("label") or "")), None)
    if text:
        if not typed or prompt.get("multi") or row.get("provider") != "claude":
            raise Refuse("this question takes only its options", asks=_ask(prompt))
        want = [typed]
    elif want == [typed]:
        raise Refuse("give the answer itself: answer <chat> --text \"...\"", asks=_ask(prompt))
    if not isinstance(want, list) or not want or \
            any(type(n) is not int or not 1 <= n <= len(opts) for n in want):
        raise Refuse(f"pick from 1 to {len(opts)}", asks=_ask(prompt))
    if len(want) > 1 and not prompt.get("multi"):
        raise Refuse("only one option can be chosen here", asks=_ask(prompt))
    if row.get("provider") in ("codex", "grok"):
        await _act(request, "prompt", {"uuid": uuid, "prompt_id": prompt.get("id"), "action": "choose",
                                        "option_index": want[0] - 1})
    elif prompt.get("multi"):
        await _act(request, "select", {"uuid": uuid, "indices": [n - 1 for n in want], "submit": True})
    else:
        await _act(request, "key", {"uuid": uuid, "key": opts[want[0] - 1].get("key") or str(want[0])})
        if text:
            await asyncio.sleep(TYPE_OPENS)
            await _act(request, "send", {"uuid": uuid, "text": text, "submit": True})
    SHOWN.pop(uuid, None)
    SENT.pop(uuid, None)
    ANSWERED[uuid] = (_ask_key(prompt), time.time())
    return {"id": uuid[:8], "name": row["name"], "question": prompt.get("question"),
            "answered": [text] if text else [opts[n - 1].get("label") for n in want]}


async def stop(b, request):
    """Interrupt the turn a chat is on. The chat stays open."""
    row = _pick(await _rows(ACT_AGE), b.get("chat"))
    await _act(request, "key", {"uuid": row["uuid"], "key": "esc"})
    SENT.pop(row["uuid"], None)
    return {"id": row["uuid"][:8], "name": row["name"]}


async def end(b, request):
    """Quit a chat and close its pane. Pinned chats are refused by the kill itself."""
    row = _pick(await _rows(ACT_AGE), b.get("chat"))
    if row.get("state") == "working" and not b.get("force"):
        raise Refuse("it is in the middle of something, use --force to end it anyway", 409)
    await _act(request, "kill", {"uuid": row["uuid"]})
    return {"id": row["uuid"][:8], "name": row["name"]}


async def tier(b, request):
    """Change a chat's model, effort, or both."""
    row = _pick(await _rows(ACT_AGE), b.get("chat"))
    model, effort = b.get("model"), b.get("effort")
    if not model and not effort:
        raise Refuse("give a model, an effort, or both")
    if row.get("state") == "working" or row.get("prompt"):
        raise Refuse("it is busy, do this once its turn has ended", 409)
    if model:
        await _act(request, "model", {"uuid": row["uuid"], "model": model})
    if effort:
        await _act(request, "effort", {"uuid": row["uuid"], "level": effort})
    return {"id": row["uuid"][:8], "name": row["name"], "model": model, "effort": effort}


async def new(b, request):
    """Open a chat in a folder and give it its first prompt."""
    where, text = str(b.get("dir") or "").strip(), b.get("text")
    if not where:
        raise Refuse("which folder?")
    out = await _act(request, "spawn", {"dir": where, "provider": b.get("provider") or "claude",
                                         "initial_prompt": text})
    SENT[out["uuid"]] = {"at": time.time() + START_GRACE, "prompts": 0}
    return {"id": out["uuid"][:8], "dir": out["dir"], "provider": out["provider"]}


def _closed_view(uuid, c, now):
    return {"id": uuid[:8], "name": c.get("name"), "cwd": c.get("cwd"), "ctx": c.get("ctx"),
            "about": c.get("about"), "ago": round(now - c.get("at", now)), "provider": c.get("provider")}


async def closed(b, _request):
    """Chats that closed in the last few days, newest first, each one resumable."""
    await _rows()
    now = time.time()
    newest = sorted(CLOSED.items(), key=lambda kv: -kv[1].get("at", 0))[:CLOSED_SHOW]
    return {"chats": [_closed_view(u, c, now) for u, c in newest]}


def _pick_closed(chat):
    want = str(chat or "").strip()
    if not want:
        raise Refuse("which chat? give its id from `dispatch-fleet closed`")
    hits = [(u, c) for u, c in CLOSED.items() if len(want) >= 4 and u.startswith(want.upper())] \
        or [(u, c) for u, c in CLOSED.items() if (c.get("name") or "").lower() == want.lower()]
    if len(hits) > 1:
        hits.sort(key=lambda kv: -kv[1].get("at", 0))
        raise Refuse(f"{want!r} is {len(hits)} closed chats, use the id: "
                     + ", ".join(u[:8] for u, _c in hits), 409)
    return hits[0] if hits else (None, None)


async def resume(b, request):
    """Reopen a closed chat with its whole conversation, then send it `text`.
    Takes an id from `closed` (or a closed board), or a session id from history."""
    rows = await _rows(ACT_AGE)
    chat, text = b.get("chat"), b.get("text")
    if text is not None and (not isinstance(text, str) or len(text) > TEXT_MAX):
        raise Refuse(f"the prompt must be text of at most {TEXT_MAX} characters")
    uuid, c = _pick_closed(chat)
    sid = c["sid"] if c else str(chat or "").strip()
    if not c:
        try:
            live = _pick(rows, chat)            # closed, then opened again by hand
        except Refuse:
            live = None
        if live:
            raise Refuse(f"it is open again as {live['uuid'][:8]}: send to that", 409)
        rec = await H.history(sid) if len(sid) >= 32 else None
        if not rec:
            raise Refuse(f"no closed chat {chat!r}: `dispatch-fleet closed` lists them", 404)
        c = {"sid": rec["session_id"], "name": rec.get("project"), "provider": rec.get("provider") or "claude"}
    open_now = next((r for r in rows if r.get("sid") and r["sid"].upper() == c["sid"].upper()
                     and r.get("state") != "ended"), None)
    if open_now:
        raise Refuse(f"it is open again as {open_now['uuid'][:8]}: send to that", 409)
    out = await _act(request, "resume", {"session_id": c["sid"], "provider": c.get("provider")})
    new_uuid = out["uuid"]
    if uuid:
        CLOSED.pop(uuid, None)
        _save_closed()
    res = {"id": new_uuid[:8], "name": c.get("name"), "was": uuid[:8] if uuid else None, "sent": None}
    if text and text.strip():
        if not await H.ready(new_uuid, c.get("provider") or "claude"):
            return {**res, "error": "it reopened but never showed its prompt box: nothing was sent"}
        await _act(request, "send", {"uuid": new_uuid, "text": text.strip(), "submit": True})
        # its transcript already holds the old prompts: wait counts from there
        SENT[new_uuid] = {"at": time.time() + START_GRACE, "prompts": c.get("prompts") or 0}
        res["sent"] = text.strip()
    return res


VERBS = {f.__name__: f for f in (board, read, state, send, answer, stop, end, tier, new, closed, resume)}


async def agent_fleet(request):
    """POST /agent/fleet/{verb}: loopback only, and only with the orchestrator's token."""
    got, err = await H.local_agent(request)
    if err:
        return err
    b = got[1]
    if not STATE.get("token") or not secrets.compare_digest(str(b.get("token") or ""), STATE["token"]):
        return web.json_response({"error": "only the orchestrator chat can do this"}, status=403)
    verb = VERBS.get(request.match_info["verb"])
    if not verb:
        return web.json_response({"error": "unknown command"}, status=404)
    try:
        return web.json_response(await verb(b, request))
    except Refuse as e:
        return web.json_response(e.body, status=e.status)


def register(app, hooks, writes):
    """Add the routes. `hooks` supplies: sessions() and rows(max_age) for the fleet, act(request,
    what, body) to run one of the phone's handlers, prompt(uuid) for the question on a
    pane right now, brief(uuid, compute), asked(uuid), transcript(uuid, chars), spawn(request),
    resume(sid, cwd), resumable(sid), history(sid), ready(uuid, provider), token_of(uuid),
    adopt(token, uuid), pin(uuid), local_agent(request) and host()."""
    global H
    H = hooks
    if STATE.get("token") and STATE.get("uuid"):
        H.adopt(STATE["token"], STATE["uuid"])  # a server restart must not lock it out
    app.router.add_post("/api/orchestrator", writes("orch.open")(api_open))
    app.router.add_post("/agent/fleet/{verb}", agent_fleet)
