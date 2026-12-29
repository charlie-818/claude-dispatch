"""Usage suggestions — surfaces spare Claude usage + "what to spend it on"
ideas in the fleet UI.

The separate `manage-usage` CLI (may not be installed yet) owns
~/.manage-usage/suggestions.json: it scans for spare 5h/7d/weekly capacity
across cswap accounts and proposes items (failing CI, stale PRs, etc).
Dispatch only ever READS that file and shells out to the CLI's own `mark`
subcommand to change an item's status — it never writes the json itself.
"""
import asyncio
import json
import os
import pathlib
import re
import shutil
import subprocess
import time

from aiohttp import web

HERE = pathlib.Path(__file__).parent

MANAGE_USAGE_HOME = os.environ.get("MANAGE_USAGE_HOME") or os.path.expanduser(
    "~/.manage-usage")
SUGGESTIONS_FILE = os.path.join(MANAGE_USAGE_HOME, "suggestions.json")
NOTIFIED_FILE = HERE / ".usage_notified.json"

MAX_ITEMS = 12
MAX_RUN_ITEMS = 12        # ideas already run, newest first; they don't use up MAX_ITEMS
SCAN_SCORE_MIN = 60
SPARE_PCT_MIN = 30
NOTIFY_COOLDOWN_S = 6 * 3600
LOOP_INTERVAL_S = 20 * 60

# Wired up by setup(); kept as module globals so the pure helpers below stay
# testable without a real aiohttp app.
SPAWN = None
FLEET = None
ACCOUNTS = None
PUSH = None
HISTORY = None

_cache = {"path": None, "mtime": None, "data": None}
_scan_proc = None
_notified_ids = set()
_last_notify_at = 0.0


def _manage_usage_bin():
    exe = shutil.which("manage-usage")
    if exe:
        return exe
    fallback = os.path.expanduser("~/.local/bin/manage-usage")
    return fallback if os.path.isfile(fallback) else None


def cli_installed():
    return _manage_usage_bin() is not None


def read_suggestions(path=None):
    """Load suggestions.json with an mtime cache. ({}, None) if missing/bad."""
    path = path or SUGGESTIONS_FILE
    try:
        st = os.stat(path)
    except OSError:
        return {}, None
    if _cache["path"] == path and _cache["mtime"] == st.st_mtime_ns:
        return _cache["data"], st.st_mtime_ns
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}, None
    _cache["path"], _cache["mtime"], _cache["data"] = path, st.st_mtime_ns, data
    return data, st.st_mtime_ns


def _fleet_pane_state(uuid, fleet_rows):
    """working | idle | needs-input | gone, joined on the fleet row by uuid."""
    if not uuid:
        return "gone"
    for row in fleet_rows or []:
        if row.get("uuid") == uuid:
            if row.get("prompt"):
                return "needs-input"
            st = row.get("state")
            if st == "working":
                return "working"
            if st == "idle":
                return "idle"
            return "gone"              # "ended" — pane closed/died
    return "gone"


_PASTE_TAG = re.compile(r"</?pasted_content\b[^>]*>")
_KEY_LEN = 200               # history keeps ~300 characters of a chat's first prompt
_BUCKET = 24


def _prompt_key(text):
    return " ".join(_PASTE_TAG.sub("", text or "").split())[:_KEY_LEN]


def index_chats(history):
    """History entries bucketed by how their first prompt starts."""
    idx = {}
    for e in history or []:
        key = _prompt_key(e.get("search"))
        if len(key) >= _BUCKET and e.get("session_id"):
            idx.setdefault(key[:_BUCKET], []).append((key, e))
    return idx


def chat_for(item, idx):
    """The history entry of the chat that ran this idea, or None.

    The CLI only records the pane, and a pane closes or moves on to other chats.
    What stays is the chat's first prompt: the idea's own. A later scan can
    reword an idea that was already run ("has 116 uncommitted changes" becomes
    121), so a chat that began in that repo right as the idea was run also
    counts if its prompt starts the same way."""
    want = _prompt_key(item.get("prompt"))
    if len(want) < _BUCKET:
        return None
    near = idx.get(want[:_BUCKET], [])
    hits = [e for key, e in near if key.startswith(want)]
    ran_at = item.get("spawned_at")
    if not hits and ran_at:
        hits = [e for _, e in near
                if e.get("cwd") == item.get("repo_path")
                and abs((e.get("first") or 0) - ran_at) <= 120]
    return max(hits, key=lambda e: e.get("last") or 0, default=None)


def _run_item(item, chat, fleet_rows):
    """An executed idea plus the way back to its chat: `open_uuid` while the
    chat is in a pane, `chat` to resume it. None if there is no way back."""
    row = dict(item, status="spawned", open_uuid=None, chat=None)
    if chat:
        sid = chat["session_id"]
        row["chat"] = {"session_id": sid, "provider": chat.get("provider") or "claude",
                       "project": chat.get("project") or ""}
        uuid = next((r.get("uuid") for r in fleet_rows or [] if r.get("sid") == sid), None)
    else:                    # too new for history, so the pane is still the chat
        uuid = item.get("pane_uuid")
    row["pane_state"] = _fleet_pane_state(uuid, fleet_rows)
    if row["pane_state"] != "gone":
        row["open_uuid"] = uuid
    return row if row["open_uuid"] or chat else None


def visible_items(items, fleet_rows, limit=MAX_ITEMS, history=()):
    """Ideas to run (best score first, capped at `limit`), then ideas already
    run (newest first). One already run shows only if its chat can be opened
    or resumed."""
    idx = index_chats(history)
    fresh, ran = [], []
    for it in items or []:
        status = it.get("status")
        if status not in ("new", "spawned"):
            continue
        chat = chat_for(it, idx)
        if status == "new" and not chat:
            fresh.append(dict(it))
            continue
        row = _run_item(it, chat, fleet_rows)
        if row:
            ran.append(row)
    fresh.sort(key=lambda i: -(i.get("score") or 0))
    ran.sort(key=lambda i: -(i.get("spawned_at") or 0))
    return fresh[:limit] + ran[:MAX_RUN_ITEMS]


def repo_ideas(items, cwd, limit=5, history=()):
    """Ideas still to run whose repo holds `cwd`, best score first: the
    starters a fresh chat there offers. Not capped by the other repos' ideas
    the way visible_items is."""
    cwd = (cwd or "").rstrip("/")
    if not cwd:
        return []
    idx = index_chats(history)
    out = [dict(it) for it in items or []
           if it.get("status") == "new" and it.get("prompt") and it.get("repo_path")
           and (cwd == it["repo_path"] or cwd.startswith(it["repo_path"].rstrip("/") + "/"))
           and not chat_for(it, idx)]
    out.sort(key=lambda i: -(i.get("score") or 0))
    return out[:limit]


def eligible_for_notify(usage, items, notified_ids):
    """new, high-score items nobody has been pushed about yet — before the
    spare-capacity gate and the cooldown are even considered."""
    if (usage.get("spare_pct") or 0) < SPARE_PCT_MIN:
        return []
    if (usage.get("recommend_spawn") or 0) < 1:
        return []
    return [i for i in (items or [])
            if i.get("status") == "new"
            and (i.get("score") or 0) >= SCAN_SCORE_MIN
            and i.get("id") not in notified_ids]


def notify_decision(usage, items, notified_ids, last_notify_at, now):
    """Pure (should_send, eligible_items) for the 20-min loop: thresholds,
    permanent per-id dedupe, and a 6h cooldown between any two pushes."""
    eligible = eligible_for_notify(usage, items, notified_ids)
    if not eligible:
        return False, []
    if now - last_notify_at < NOTIFY_COOLDOWN_S:
        return False, []
    return True, eligible


def grouped_repos(data, fleet_rows, limit=6, history=()):
    """Nest `visible_items` under their repo (data["repos"], ordered by
    rank), capped at `limit` repos; unmatched items trail in an "other"
    group. Repos with no visible items and no thesis are dropped."""
    repos_meta = data.get("repos") or []
    all_items = visible_items(data.get("items") or [], fleet_rows, history=history)
    known_keys = {r.get("key") for r in repos_meta}
    by_key = {}
    for it in all_items:
        by_key.setdefault(it.get("repo_key"), []).append(it)
    groups = []
    for r in repos_meta:
        items = by_key.get(r.get("key"), [])
        if not items and r.get("thesis") is None:
            continue
        g = dict(r)
        g["items"] = items
        groups.append(g)
        if len(groups) >= limit:
            break
    other_items = [it for it in all_items if it.get("repo_key") not in known_keys]
    if other_items:
        groups.append({"repo_name": "other", "thesis": None, "items": other_items})
    return groups


def notify_body(usage, eligible_items, repos=None):
    top_repo = repos[0] if repos else None
    if top_repo and top_repo.get("next"):
        n = len(eligible_items)
        return (f"{top_repo.get('repo_name')}: {top_repo.get('next')}"
                f" · {n} idea{'' if n == 1 else 's'}")
    top = eligible_items[0]
    rest = len(eligible_items) - 1
    acct = usage.get("best_account")
    spare = usage.get("spare_pct")
    if acct is not None and spare is not None:
        lead = f"acct {acct}: ~{round(spare)}% of week unused"
    else:
        lead = usage.get("headline") or "Spare Claude usage available"
    tail = f" (+{rest} more)" if rest > 0 else ""
    return f"{lead} · {top.get('title', '')}{tail}"


def _load_notified():
    global _notified_ids
    try:
        _notified_ids = set(json.loads(NOTIFIED_FILE.read_text()))
    except Exception:
        _notified_ids = set()


def _save_notified():
    try:
        NOTIFIED_FILE.write_text(json.dumps(sorted(_notified_ids)))
    except Exception:
        pass


async def _mark(item_id, *args):
    exe = _manage_usage_bin()
    if not exe:
        return False, "manage-usage not installed"
    try:
        await asyncio.to_thread(
            subprocess.run, [exe, "mark", item_id, *args],
            capture_output=True, text=True, timeout=15, check=True)
        return True, None
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def _initial_prompt_max():
    try:
        import server
        return server.INITIAL_PROMPT_MAX
    except Exception:
        return 2000


# ── routes ───────────────────────────────────────────────────────────────
async def api_suggestions(request):
    data, _ = read_suggestions()
    usage = data.get("usage") or {}
    fleet_rows = ((FLEET() if FLEET else None) or {}).get("rows") or []
    history = await HISTORY() if HISTORY else []
    cwd = request.query.get("cwd")
    if cwd:              # a fresh chat's starters: just this repo's ideas
        return web.json_response(
            {"items": repo_ideas(data.get("items") or [], cwd, history=history)})
    items = visible_items(data.get("items") or [], fleet_rows, history=history)
    repos = grouped_repos(data, fleet_rows, history=history)
    return web.json_response({
        "usage": usage,
        "items": items,
        "repos": repos,
        "generated_at": data.get("generated_at"),
        "cli_installed": cli_installed(),
        "scanning": _scan_proc is not None and _scan_proc.poll() is None,
    })


async def api_suggestions_spawn(request):
    if not cli_installed():
        return web.json_response({"error": "manage-usage not installed"}, status=503)
    body = request.get("_body") or {}
    item_id = body.get("id")
    if not item_id:
        return web.json_response({"error": "id required"}, status=400)
    data, _ = read_suggestions()
    items = {i.get("id"): i for i in (data.get("items") or [])}
    item = items.get(item_id)
    if not item or item.get("status") != "new":
        return web.json_response({"error": "suggestion not found"}, status=404)
    repo_path = item.get("repo_path") or ""
    if not repo_path or not os.path.isdir(repo_path):
        return web.json_response({"error": "repo_path is not a directory"}, status=400)
    prompt = item.get("prompt") or ""
    max_len = _initial_prompt_max()
    if len(prompt) > max_len:
        prompt = prompt[:max_len]
    provider = (body.get("provider") or "claude").strip().lower()
    request["_body"] = {"provider": provider, "dir": repo_path, "initial_prompt": prompt}
    resp = await SPAWN(request)
    if resp.status != 200:
        return resp
    try:
        payload = json.loads(resp.body.decode()) if resp.body else {}
    except Exception:
        payload = {}
    uuid = payload.get("uuid")
    account = None
    try:
        accts = ACCOUNTS() if ACCOUNTS else []
        active = next((a for a in (accts or []) if a.get("active")), None)
        account = active.get("number") if active else None
    except Exception:
        account = None
    mark_args = ["spawned"]
    if uuid:
        mark_args += ["--pane", uuid]
    if account is not None:
        mark_args += ["--account", str(account)]
    await _mark(item_id, *mark_args)
    payload["id"] = item_id
    return web.json_response(payload)


async def api_suggestions_dismiss(request):
    if not cli_installed():
        return web.json_response({"error": "manage-usage not installed"}, status=503)
    body = request.get("_body") or {}
    item_id = body.get("id")
    if not item_id:
        return web.json_response({"error": "id required"}, status=400)
    ok, err = await _mark(item_id, "dismissed")
    if not ok:
        return web.json_response({"error": err}, status=500)
    return web.json_response({"ok": True})


async def api_suggestions_scan(request):
    global _scan_proc
    exe = _manage_usage_bin()
    if not exe:
        return web.json_response({"error": "manage-usage not installed"}, status=503)
    if _scan_proc is None or _scan_proc.poll() is not None:
        try:
            _scan_proc = subprocess.Popen(
                [exe, "scan", "--more"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            return web.json_response(
                {"error": f"{type(e).__name__}: {e}"}, status=500)
    return web.json_response({"scanning": True})


def setup(app, spawn, guard, writes, fleet, accounts, push, history=None):
    """Wire the suggestion endpoints into the running aiohttp app."""
    global SPAWN, FLEET, ACCOUNTS, PUSH, HISTORY
    SPAWN, FLEET, ACCOUNTS, PUSH, HISTORY = spawn, fleet, accounts, push, history
    app.router.add_get("/api/suggestions", guard(api_suggestions))
    app.router.add_post("/api/suggestions/spawn", writes("suggest_spawn")(api_suggestions_spawn))
    app.router.add_post("/api/suggestions/dismiss", writes("suggest_dismiss")(api_suggestions_dismiss))
    app.router.add_post("/api/suggestions/scan", writes("suggest_scan")(api_suggestions_scan))


async def notify_loop():
    """Every 20 min: at most one push per 6h, only for new high-score items
    nobody has already been notified about."""
    global _last_notify_at
    _load_notified()
    while True:
        await asyncio.sleep(LOOP_INTERVAL_S)
        try:
            data, _ = read_suggestions()
            usage = data.get("usage") or {}
            items = data.get("items") or []
            repos = data.get("repos") or []
            should, eligible = notify_decision(
                usage, items, _notified_ids, _last_notify_at, time.time())
            if should and PUSH:
                body = notify_body(usage, eligible, repos)
                await PUSH({"title": "Spare Claude usage", "body": body[:180],
                            "tag": "usage-suggest"})
                _last_notify_at = time.time()
                _notified_ids.update(i["id"] for i in eligible if i.get("id"))
                _save_notified()
        except Exception as e:
            print(f"  [usage-suggest] notify loop error: {type(e).__name__}: {e}",
                  flush=True)
