import json
import os
import time

import server as srv


def _write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def _entry(entrypoint="cli", cwd="/tmp/proj"):
    return {"type": "attachment", "entrypoint": entrypoint, "cwd": cwd,
            "sessionId": "x"}


def _user(text="hi", sidechain=False):
    return {"type": "user", "isSidechain": sidechain,
            "message": {"role": "user", "content": text}}


def _assistant(stop_reason="end_turn", sidechain=False):
    return {"type": "assistant", "isSidechain": sidechain,
            "message": {"role": "assistant", "stop_reason": stop_reason,
                        "content": [{"type": "text", "text": "ok"}]}}


# ── _resume_candidate_info ───────────────────────────────────────────────────

def test_cli_session_idle_after_end_turn(tmp_path):
    p = tmp_path / "s1.jsonl"
    _write(p, [_entry(), _user(), _assistant("end_turn")])
    info = srv._resume_candidate_info(str(p))
    assert info == {"mid_task": False}


def test_cli_session_mid_task_on_tool_use(tmp_path):
    p = tmp_path / "s2.jsonl"
    _write(p, [_entry(), _user(), _assistant("tool_use")])
    info = srv._resume_candidate_info(str(p))
    assert info == {"mid_task": True}


def test_cli_session_mid_task_when_last_record_is_user(tmp_path):
    p = tmp_path / "s3.jsonl"
    _write(p, [_entry(), _assistant("end_turn"), _user("continue please")])
    info = srv._resume_candidate_info(str(p))
    assert info == {"mid_task": True}


def test_headless_sdk_session_is_skipped(tmp_path):
    p = tmp_path / "s4.jsonl"
    _write(p, [_entry(entrypoint="sdk-cli"), _user(), _assistant("tool_use")])
    assert srv._resume_candidate_info(str(p)) is None


def test_missing_entrypoint_record_is_skipped(tmp_path):
    p = tmp_path / "s5.jsonl"
    _write(p, [_user(), _assistant("end_turn")])
    assert srv._resume_candidate_info(str(p)) is None


def test_sidechain_records_are_ignored_for_last_turn(tmp_path):
    p = tmp_path / "s6.jsonl"
    # the real last turn ended idle; a trailing sidechain tool_use record
    # (a subagent) must not flip this to mid-task
    _write(p, [_entry(), _assistant("end_turn"),
               _assistant("tool_use", sidechain=True)])
    info = srv._resume_candidate_info(str(p))
    assert info == {"mid_task": False}


# ── _scan_resume_recent ──────────────────────────────────────────────────────

def test_scan_skips_old_files_and_live_sessions(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    fresh = proj / "11111111-1111-1111-1111-111111111111.jsonl"
    stale = proj / "22222222-2222-2222-2222-222222222222.jsonl"
    live = proj / "33333333-3333-3333-3333-333333333333.jsonl"
    _write(fresh, [_entry(cwd=str(tmp_path)), _assistant("tool_use")])
    _write(stale, [_entry(cwd=str(tmp_path)), _assistant("tool_use")])
    _write(live, [_entry(cwd=str(tmp_path)), _assistant("tool_use")])
    now = time.time()
    os.utime(fresh, (now, now))
    os.utime(stale, (now - 3600, now - 3600))
    os.utime(live, (now, now))

    monkeypatch.setattr(srv, "_PROJECTS_DIR", str(tmp_path))
    monkeypatch.setattr(srv, "_live_claude_session_ids",
                        lambda: {os.path.basename(str(live))[:-6].upper()})
    monkeypatch.setattr(srv, "_claude_hist_cached",
                        lambda path: {"cwd": str(tmp_path), "title": "t"})

    out, skipped = srv._scan_resume_recent(15)

    out_ids = {c["session_id"] for c in out}
    assert out_ids == {os.path.basename(str(fresh))[:-6]}
    skip_reasons = {s["session_id"]: s["reason"] for s in skipped}
    assert skip_reasons[os.path.basename(str(live))[:-6]] == "already open"
    assert os.path.basename(str(stale))[:-6] not in skip_reasons
    assert os.path.basename(str(stale))[:-6] not in out_ids


def test_scan_reports_mid_task_flag(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    midp = proj / "44444444-4444-4444-4444-444444444444.jsonl"
    idlep = proj / "55555555-5555-5555-5555-555555555555.jsonl"
    _write(midp, [_entry(cwd=str(tmp_path)), _assistant("tool_use")])
    _write(idlep, [_entry(cwd=str(tmp_path)), _assistant("end_turn")])
    now = time.time()
    os.utime(midp, (now, now)); os.utime(idlep, (now, now))

    monkeypatch.setattr(srv, "_PROJECTS_DIR", str(tmp_path))
    monkeypatch.setattr(srv, "_live_claude_session_ids", lambda: set())
    monkeypatch.setattr(srv, "_claude_hist_cached",
                        lambda path: {"cwd": str(tmp_path), "title": "t"})

    out, skipped = srv._scan_resume_recent(15)
    by_id = {c["session_id"]: c["mid_task"] for c in out}
    assert by_id[os.path.basename(str(midp))[:-6]] is True
    assert by_id[os.path.basename(str(idlep))[:-6]] is False


def test_preview_counts_and_resume_takes_only_the_listed_chats(monkeypatch):
    import asyncio
    from aiohttp.test_utils import make_mocked_request
    now = time.time()
    rows = [{"session_id": s, "cwd": "/x/proj", "last": now - a, "title": "t", "mid_task": m}
            for s, a, m in (("aaaaaaaa", 60, True), ("bbbbbbbb", 7200, False))]
    seen = []
    monkeypatch.setattr(srv, "authed", lambda r: True)
    monkeypatch.setattr(srv, "_scan_resume_recent", lambda m: (seen.append(m), (list(rows), []))[1])
    r = asyncio.run(srv.api_resume_recent_preview(make_mocked_request("GET", "/")))
    d = json.loads(r.body)
    assert seen == [max(srv.RESUME_RECENT_PERIODS)] and max(d["periods"]) <= srv.RESUME_RECENT_MAX_MINUTES
    assert [(c["project"], c["mid_task"]) for c in d["chats"]] == [("proj", True), ("proj", False)]

    opened = []

    async def fake_open(sid, provider, cwd):
        opened.append(sid)
        return None, "stub", 500
    monkeypatch.setattr(srv, "_open_resume_pane", fake_open)
    req = make_mocked_request("POST", "/")
    req["_body"] = {"minutes": 240, "sids": ["bbbbbbbb"]}
    asyncio.run(srv.api_resume_recent.write[1](req))
    assert opened == ["bbbbbbbb"]
