"""Pinned chats.

A pinned chat stays at the top of the main page, and nothing on the phone can end
it until it is unpinned: not the trash, the ✕, the "end old sessions" button, a
typed /exit, or the ^C and ^D keys (Claude quits on the second press of either).
The checks live on the server, so a page loaded before the pin cannot get past them.

A pin belongs to a pane. It remembers which chat is in there, so a chat that loses
its pane (a reboot, a tab closed on the Mac) is still pinned once it is resumed.
"""
import json
import os
import pathlib
import re
import time

FILE = pathlib.Path(__file__).parent / ".pins.json"
REFUSED = "this chat is pinned, unpin it first"
EXIT_WORDS = {"/exit", "/quit", "exit", "quit", ":q", ":q!", ":wq", ":wq!"}
CTRL_C_GAP = 3.0            # a second ^C this soon could be the one that quits
_AGAIN = re.compile(r"\bagain to (?:exit|quit)\b", re.I)
_last_ctrl_c = {}           # pane uuid -> when the phone last sent ^C


def _load():
    try:
        return {str(u).upper(): {"sid": p.get("sid")}
                for u, p in json.loads(FILE.read_text()).items()}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"  [pins] could not read {FILE.name}: {type(e).__name__}: {e}", flush=True)
        return {}


PINS = _load()              # pane uuid -> {"sid": the chat last seen in it}


def _save():
    tmp = FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(PINS, f, indent=1)
    os.replace(tmp, FILE)


def has(uuid):
    return (uuid or "").upper() in PINS


def put(uuid, on):
    """Pin or unpin a pane. Raises OSError, and changes nothing, if it can't be saved."""
    uuid, before = uuid.upper(), dict(PINS)
    if on:
        PINS.setdefault(uuid, {"sid": None})
    else:
        PINS.pop(uuid, None)
    try:
        _save()
    except OSError:
        PINS.clear()
        PINS.update(before)
        raise


def mark(rows):
    """Set `pinned` on every fleet row, and keep each pin with its chat."""
    live = {r["uuid"]: r for r in rows if r.get("state") != "ended"}
    changed = False
    for uuid, pin in list(PINS.items()):
        sid = pin["sid"]
        if uuid in live:
            now = live[uuid].get("sid")
            if now and now != sid:          # first sight, or a /clear
                pin["sid"], changed = now, True
            continue
        home = next((u for u, r in live.items()
                     if sid and r.get("sid") == sid and u not in PINS), None)
        if home:
            PINS[home] = PINS.pop(uuid)
            changed = True
    for r in rows:
        r["pinned"] = r["uuid"] in PINS
    if changed:
        try:
            _save()
        except OSError as e:
            print(f"  [pins] save failed: {e}", flush=True)


def text_refused(uuid, text):
    """Why this typed text may not be sent to this pane, or None."""
    return REFUSED if has(uuid) and text.strip().lower() in EXIT_WORDS else None


def key_refused(uuid, key, screen):
    """Why this key may not be sent to this pane, or None. Call right before sending."""
    if key not in ("^C", "^D") or not has(uuid):
        return None
    if key == "^D":
        return "this chat is pinned, and ^D could close it"
    bottom = "\n".join([ln for ln in (screen or "").splitlines() if ln.strip()][-6:])
    now = time.monotonic()
    if now - _last_ctrl_c.get(uuid, -CTRL_C_GAP) < CTRL_C_GAP or _AGAIN.search(bottom):
        return "this chat is pinned, and another ^C now could close it"
    _last_ctrl_c[uuid] = now
    return None
