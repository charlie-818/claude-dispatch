"""Prompts the user keeps sending in a given repo, for the new-chat welcome.

Claude Code appends every submitted prompt to ~/.claude/history.jsonl as
{"display", "timestamp" (ms), "project", ...}. For one cwd we count repeats
(case/whitespace-folded) over recent history, weight by recency, and return
the top few that were sent at least twice. Slash commands, pastes and
one-word replies ("yes", "continue") are skipped: they make poor chips.
"""
import json
import math
import os
import re
import time

HISTORY = os.path.expanduser("~/.claude/history.jsonl")
TAIL_BYTES = 4 << 20          # last ~4 MB of history is plenty and keeps it cheap
HALF_LIFE_DAYS = 21
MIN_COUNT = 2
MAX_LEN = 300

_cache = {"key": None, "lines": []}


def _norm(text):
    return re.sub(r"\s+", " ", text).strip().lower().rstrip(".!?")


def _usable(text):
    t = text.strip()
    if not t or t.startswith(("/", "!", "#")) or len(t) > MAX_LEN:
        return False
    if "[Pasted text" in t or "[Image" in t:
        return False
    return len(t.split()) >= 3


def _tail_lines(path):
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_mtime_ns, st.st_size)
    if _cache["key"] == key:
        return _cache["lines"]
    with open(path, "rb") as f:
        if st.st_size > TAIL_BYTES:
            f.seek(st.st_size - TAIL_BYTES)
            f.readline()                        # drop the partial first line
        lines = f.read().decode("utf-8", "replace").splitlines()
    _cache.update(key=key, lines=lines)
    return lines


def frequent(cwd, limit=4, path=HISTORY, now=None):
    """[{"text", "count"}] most-sent prompts for cwd, best first."""
    if not cwd:
        return []
    cwd = os.path.realpath(os.path.expanduser(cwd)).rstrip("/")
    now = now if now is not None else time.time()
    stats = {}
    for raw in _tail_lines(path):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        proj = rec.get("project") or ""
        if proj.rstrip("/") != cwd and os.path.realpath(proj).rstrip("/") != cwd:
            continue
        text = rec.get("display") or ""
        if rec.get("pastedContents") or not _usable(text):
            continue
        age_days = max(0.0, now - (rec.get("timestamp") or 0) / 1000) / 86400
        w = math.pow(0.5, age_days / HALF_LIFE_DAYS)
        k = _norm(text)
        s = stats.setdefault(k, {"text": text.strip(), "count": 0, "score": 0.0, "ts": 0})
        s["count"] += 1
        s["score"] += w
        if (rec.get("timestamp") or 0) >= s["ts"]:   # show the latest wording
            s["ts"] = rec.get("timestamp") or 0
            s["text"] = text.strip()
    picks = [s for s in stats.values() if s["count"] >= MIN_COUNT]
    picks.sort(key=lambda s: (-s["score"], -s["ts"]))
    return [{"text": s["text"], "count": s["count"]} for s in picks[:limit]]
