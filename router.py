"""Pure escalation-decision logic for Claude Dispatch's auto-tier router.

No server import, no I/O — takes data, returns (event, extra) tuples and
mutates the caller-owned per-pane tracking dict. Stdlib only.
"""

import time
from collections import Counter

CONFIRM = 8.0
COOLDOWN = 600.0
MANUAL_LOCK = 900.0
PENDING_TTL = 360.0
AUTO_CAP = 2
WIN = 12

MODEL_RANK = {"sonnet": 0, "opus": 1}
EFFORT_RANK = {"low": 0, "medium": 1, "high": 2, "xhigh": 3}

# opus/xhigh is deliberately absent — never auto-selected, it's the "someone
# did this on purpose" tier.
LADDER = [("opus", "low"), ("opus", "medium"), ("opus", "high")]


def tier_of(row):
    model = (row.get("model") or "").lower()
    if "opus" in model:
        family = "opus"
    elif "sonnet" in model:
        family = "sonnet"
    else:
        return None
    effort = (row.get("effort") or "").lower()
    if effort not in EFFORT_RANK:
        return None
    return (family, effort)


def _rank(tier):
    model, effort = tier
    return (MODEL_RANK[model], EFFORT_RANK[effort])


def next_rung(tier):
    cur = _rank(tier)
    for rung in LADDER:
        if _rank(rung) > cur:
            return rung
    return None


def signals(res, apierr_ts, notes, row, now):
    filtered = [r for r in res if r.get("cls") in ("ok", "err")]
    win = filtered[-WIN:]
    errs = sum(1 for r in win if r.get("cls") == "err")

    err_sigs = [f"{r.get('tool')}:{r.get('arg')}" for r in win if r.get("cls") == "err"]
    if err_sigs:
        rep_sig, rep_n = Counter(err_sigs).most_common(1)[0]
    else:
        rep_sig, rep_n = None, 0

    recovered = len(win) >= 4 and all(r.get("cls") == "ok" for r in win[-4:])

    subfail = 0
    bgfail = 0
    for n in notes.values():
        if n.get("status") not in ("failed", "killed"):
            continue
        if (n.get("ts") or 0) < now - 900:  # ts is None when undated
            continue
        if n.get("tokens", 0) > 0 or n.get("tools", 0) > 0:
            subfail += 1
        else:
            bgfail += 1

    apierr_age = (now - apierr_ts) if apierr_ts else None

    work_secs = 0
    if row.get("state") == "working" and row.get("work_since"):
        work_secs = now - row["work_since"]

    return {
        "win": win,
        "errs": errs,
        "rep_sig": rep_sig,
        "rep_n": rep_n,
        "recovered": recovered,
        "subfail": subfail,
        "bgfail": bgfail,
        "apierr_age": apierr_age,
        "ctx": row.get("ctx"),
        "work_secs": work_secs,
    }


def stuck(sig):
    # a clean run of 4 forgives whatever came before it — don't keep an
    # episode alive on stale evidence.
    if sig["recovered"]:
        return None
    if sig["rep_n"] >= 3:
        return "thrash"
    if sig["errs"] >= 5:
        return "err_burst"
    if sig["subfail"] >= 2:
        return "subagent_fail"
    return None


def new_track(now, row):
    return {
        "seen": now,
        "tier": tier_of(row),
        "sid": row.get("sid"),
        "cand": None,
        "cand_since": 0.0,
        "episode": False,
        "armed": True,
        "prompts_at_fire": -1,
        "last_fire": 0.0,
        "auto_n": 0,
        "pending": None,
        "manual_until": 0.0,
        "vetoed": None,
    }


def decide(t, sig, row, now, mode, opted_out=False):
    events = []
    t["seen"] = now

    # /clear or new session — forgive past auto-escalations against this pane.
    if row.get("sid") != t["sid"]:
        t["auto_n"] = 0
        t["armed"] = True
        t["sid"] = row.get("sid")

    cur = tier_of(row)
    if cur != t["tier"]:
        if t["pending"] and cur == t["pending"]["target"]:
            events.append(("APPLIED", {"tier": cur}))
            t["pending"] = None
        else:
            events.append(("MANUAL", {"from": t["tier"], "to": cur}))
            t["manual_until"] = now + MANUAL_LOCK
        t["tier"] = cur

    if t["pending"] and now - t["pending"]["ts"] > PENDING_TTL:
        events.append(("AUTO_LOST", {"target": t["pending"]["target"]}))
        t["pending"] = None

    # a fresh prompt means the pane did something new — allow firing again.
    if (row.get("prompts") or 0) > t["prompts_at_fire"]:
        t["armed"] = True

    r = stuck(sig)
    if r is None:
        if t["episode"]:
            events.append(("RECOVERED", {}))
        t["episode"] = False
        t["cand"] = None
        t["vetoed"] = None
        return events

    if r != t["cand"]:
        t["cand"] = r
        t["cand_since"] = now
        return events

    if now - t["cand_since"] < CONFIRM:
        return events

    if not t["episode"]:
        events.append(("EPISODE", {"reason": r}))
        t["episode"] = True

    if not t["armed"]:
        return events

    veto = None
    if row.get("provider") != "claude":
        veto = "not_claude"
    elif cur is None:
        veto = "tier_unknown"
    elif row.get("prompt"):
        veto = "needs_input"
    elif sig.get("apierr_age") is not None and sig["apierr_age"] < 120:
        veto = "api_error"
    elif (sig.get("ctx") or 0) >= 85:
        veto = "ctx_high"
    elif next_rung(cur) is None:
        veto = "at_ceiling"
    elif opted_out:
        veto = "opted_out"
    elif now < t["manual_until"]:
        veto = "manual_lock"
    elif now - t["last_fire"] < COOLDOWN:
        veto = "cooldown"
    elif mode == "auto" and t["auto_n"] >= AUTO_CAP:
        veto = "auto_cap"

    if veto is not None:
        if t["vetoed"] != veto:
            events.append(("VETO", {"reason": veto}))
        t["vetoed"] = veto
        return events

    target = next_rung(cur)
    if mode == "log":
        events.append(("WOULD", {"reason": r, "target": target}))
    elif mode == "suggest":
        events.append(("SUGGEST", {"reason": r, "target": target}))
    elif mode == "auto":
        events.append(("AUTO", {"reason": r, "target": target}))

    if mode == "auto":
        t["pending"] = {"target": target, "ts": now}
        t["auto_n"] += 1

    t["armed"] = False
    t["last_fire"] = now
    t["prompts_at_fire"] = row.get("prompts") or 0

    return events


def format_line(event, uuid, row, sig, extra, now):
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    return (
        f"{ts} {event} uuid={uuid} name={row.get('name')!r} tier={tier_of(row)} "
        f"reason={extra.get('reason', '')} target={extra.get('target', '')} "
        f"errs={sig.get('errs', 0)} rep={sig.get('rep_sig', '')}×{sig.get('rep_n', 0)} "
        f"subfail={sig.get('subfail', 0)} bgfail={sig.get('bgfail', 0)} "
        f"apierr_age={sig.get('apierr_age')} ctx={sig.get('ctx')} "
        f"work={int(sig.get('work_secs', 0))}s"
    )
