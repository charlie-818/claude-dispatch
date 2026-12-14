"""Connection-outage log: timestamped evidence for "the phone stopped responding".

When the phone goes quiet there are three suspects, and each leaves different
fingerprints:

  * the SERVER — process restarted, host slept or panicked, or the event loop
    stalled so nothing was sent;
  * TAILSCALE on the host — backend left the Running state, or the node went
    offline / the CLI stopped answering;
  * the NETWORK between them — the server was alive and Tailscale steady on the
    host, yet the phone could not get through (phone on a bad network, phone-side
    Tailscale, DERP relay, carrier NAT).

The server appends one JSON line per event to conn.log (next to server.py), each
stamped with ISO-8601 local time and epoch seconds. The phone reports each outage
it lived through — when it lost the socket, when it got it back, whether it saw
itself offline and whether a plain HTTP ping got through meanwhile — and
`attribute()` lines that window up against the server's own events.

    python connlog.py               # outages in the last 24h, each attributed
    python connlog.py --hours 72
"""
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG_PATH = HERE / "conn.log"
ALIVE_PATH = HERE / ".conn_alive"
MAX_BYTES = 2 * 1024 * 1024        # rotate to conn.log.1 past this

# A loop that misses its tick by this much has stopped answering sockets for long
# enough that a client watchdog (30s) could notice; anything less is noise.
STALL_BLAME_S = 5.0
# A server_start whose previous alive stamp is older than this means the process
# (or the whole host) was gone, not just a quick SIGHUP re-exec.
DOWN_GAP_S = 30.0


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)) + \
        time.strftime("%z", time.localtime(t))


def log_event(ev, path=None, now=None, **fields):
    """Append one event. Never raises: logging must not take the server down."""
    path = Path(path) if path else LOG_PATH
    t = time.time() if now is None else now
    rec = {"ts": _iso(t), "t": round(t, 3), "ev": ev}
    rec.update({k: v for k, v in fields.items() if v is not None})
    try:
        try:
            if path.stat().st_size > MAX_BYTES:
                os.replace(path, path.with_name(path.name + ".1"))
        except FileNotFoundError:
            pass
        with open(path, "a") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except Exception:
        pass
    return rec


def stamp_alive(path=None, now=None):
    """Record 'the server was up at t'. A restart reads it to measure the gap."""
    path = Path(path) if path else ALIVE_PATH
    try:
        path.write_text(f"{time.time() if now is None else now:.3f}")
    except Exception:
        pass


def read_alive(path=None):
    path = Path(path) if path else ALIVE_PATH
    try:
        return float(path.read_text().strip())
    except Exception:
        return None


def read_events(path=None, since=None):
    """Events from conn.log.1 then conn.log, oldest first, optionally since t."""
    path = Path(path) if path else LOG_PATH
    out = []
    for p in (path.with_name(path.name + ".1"), path):
        try:
            lines = p.read_text().splitlines()
        except FileNotFoundError:
            continue
        for ln in lines:
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if since is None or e.get("t", 0) >= since:
                out.append(e)
    out.sort(key=lambda e: e.get("t", 0))
    return out


def _ts_bad(e):
    """A Tailscale sample that says the host was not reachable on the tailnet."""
    if e.get("ev") == "ts_cli":
        return not e.get("ok", True)
    if e.get("ev") == "ts_state":
        return e.get("state") != "Running" or e.get("online") is False
    return False


def attribute(events, lost_at, back_at, outage=None, slack=5.0):
    """Blame one outage window on 'server', 'tailscale', 'network' or 'unknown'.

    Returns (verdict, reason). Server evidence wins over Tailscale evidence, and
    Tailscale over network, because each later suspect is only ever inferred
    from the earlier ones being clean."""
    outage = outage or {}
    lo, hi = lost_at - slack, back_at + slack
    win = [e for e in events if lo <= e.get("t", 0) <= hi]

    for e in win:
        if e.get("ev") == "server_start":
            gap = e.get("gap_s")
            if gap is None or gap >= DOWN_GAP_S:
                return "server", (f"server was down: restarted at {e['ts']}"
                                  + (f" after {gap:.0f}s with no alive stamp"
                                     if gap is not None else ""))
            return "server", f"server restarted (re-exec) at {e['ts']}"
    # A server_start AFTER the window whose gap reaches back into it also counts:
    # the host was down for the whole outage and only came back later.
    for e in events:
        if e.get("ev") == "server_start" and e.get("t", 0) > hi \
                and e.get("gap_s") is not None \
                and e["t"] - e["gap_s"] <= back_at:
            return "server", (f"server was down from ~{_iso(e['t'] - e['gap_s'])} "
                              f"until {e['ts']}")
    stalls = [e for e in win if e.get("ev") == "loop_stall"
              and e.get("lag_s", 0) >= STALL_BLAME_S]
    if stalls:
        worst = max(stalls, key=lambda e: e["lag_s"])
        return "server", f"server event loop stalled {worst['lag_s']:.1f}s at {worst['ts']}"

    bad_ts = [e for e in win if _ts_bad(e)]
    if bad_ts:
        e = bad_ts[0]
        what = (f"CLI failed ({e.get('err', '?')})" if e["ev"] == "ts_cli"
                else f"state {e.get('state')} online={e.get('online')}")
        return "tailscale", f"Tailscale on the host: {what} at {e['ts']}"

    if outage.get("offline"):
        return "network", "phone reported itself offline (no network on the phone)"
    if outage.get("ping_ok"):
        # HTTP got through while the socket did not: the host and the path were
        # fine, the socket itself was the casualty (stale after a network switch).
        return "network", ("server answered HTTP during the outage — the socket "
                           "went stale (phone network change / NAT rebinding)")
    if outage.get("ping_fail"):
        return "network", ("server alive and Tailscale steady on the host, but the "
                           "phone could not reach it — phone network or phone-side "
                           "Tailscale")
    return "unknown", "no server, Tailscale or phone-side evidence in the window"


def report(events, now=None, hours=24.0):
    """Human-readable lines: host gaps, Tailscale changes, attributed outages."""
    now = time.time() if now is None else now
    since = now - hours * 3600
    evs = [e for e in events if e.get("t", 0) >= since]
    lines = []
    for e in evs:
        ev = e.get("ev")
        if ev == "server_start" and (e.get("gap_s") or 0) >= DOWN_GAP_S:
            lines.append(f"{e['ts']}  SERVER  back after {e['gap_s']:.0f}s down")
        elif ev == "loop_stall" and e.get("lag_s", 0) >= STALL_BLAME_S:
            lines.append(f"{e['ts']}  SERVER  event loop stalled {e['lag_s']:.1f}s")
        elif ev in ("ts_state", "ts_cli"):
            lines.append(f"{e['ts']}  TS      " + (
                f"state {e.get('prev_state')}→{e.get('state')} "
                f"online {e.get('prev_online')}→{e.get('online')}"
                if ev == "ts_state" else
                f"CLI {'ok' if e.get('ok') else 'FAILED: ' + str(e.get('err'))}"))
        elif ev == "client_outage":
            v, why = attribute(events, e["lost_at"], e["back_at"], e)
            lines.append(f"{_iso(e['lost_at'])}  OUTAGE  {e.get('ch', '?')} "
                         f"{e['back_at'] - e['lost_at']:.0f}s "
                         f"({e.get('cause', '?')}) → {v.upper()}: {why}")
    return lines


def main(argv):
    hours = 24.0
    if "--hours" in argv:
        hours = float(argv[argv.index("--hours") + 1])
    lines = report(read_events(), hours=hours)
    print("\n".join(lines) if lines else f"no connection events in the last {hours:g}h")


if __name__ == "__main__":
    main(sys.argv[1:])
