import asyncio
import json
import os

import pytest

import server as srv

UUID = "PANE-UUID"


class BgaRequest:
    def __init__(self, query=None):
        self.query = query or {}


@pytest.fixture
def bga_env(tmp_path, monkeypatch):
    """A fake ~/.claude/projects/<proj>/<sid>.jsonl session with one background
    subagent transcript + sidecar meta, wired up through read_fleet_files()."""
    projects = tmp_path / "projects"
    proj_dir = projects / "enc-proj"
    proj_dir.mkdir(parents=True)
    sid = "session1"
    transcript = proj_dir / f"{sid}.jsonl"
    transcript.write_text("")
    sdir = proj_dir / f"{sid}/subagents"
    sdir.mkdir(parents=True)

    monkeypatch.setattr(srv, "_PROJECTS_DIR", str(projects))
    monkeypatch.setattr(srv, "authed", lambda request: True)
    monkeypatch.setattr(srv, "read_fleet_files", lambda: {
        UUID: {"provider": "claude", "transcript": str(transcript)}})
    monkeypatch.setattr(srv, "_BGA_NOTE", {})
    monkeypatch.setattr(srv, "_BGA_LOG", {})
    return {"transcript": transcript, "sdir": sdir}


def _write_agent(sdir, agent_id, lines, meta):
    (sdir / f"agent-{agent_id}.jsonl").write_text("\n".join(lines) + "\n")
    (sdir / f"agent-{agent_id}.meta.json").write_text(json.dumps(meta))


def _assistant_line(mid, text=None, tool=None, tool_id=None, ts="2026-01-01T00:00:01Z"):
    content = []
    if text is not None:
        content.append({"type": "text", "text": text})
    if tool is not None:
        content.append({"type": "tool_use", "id": tool_id, "name": tool, "input": {}})
    return json.dumps({
        "type": "assistant", "timestamp": ts,
        "message": {"id": mid, "model": "claude-x", "content": content,
                     "usage": {"input_tokens": 10, "output_tokens": 5,
                                "cache_creation_input_tokens": 0,
                                "cache_read_input_tokens": 0}},
    })


def _tool_use_line(mid, name, tool_input, tool_id, ts="2026-01-01T00:00:01Z"):
    return json.dumps({
        "type": "assistant", "timestamp": ts,
        "message": {"id": mid, "model": "claude-x",
                     "content": [{"type": "tool_use", "id": tool_id, "name": name,
                                   "input": tool_input}],
                     "usage": {"input_tokens": 1, "output_tokens": 1}},
    })


def _tool_result_line(tool_id, is_error=False, text="ok", ts="2026-01-01T00:00:02Z",
                       tool_use_result=None):
    o = {
        "type": "user", "timestamp": ts,
        "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id,
                                   "is_error": is_error,
                                   "content": [{"type": "text", "text": text}]}]},
    }
    if tool_use_result is not None:
        o["toolUseResult"] = tool_use_result
    return json.dumps(o)


def _notification_line(task_id, status, result="done", tokens=100, tools=1,
                        dur_ms=500, ts="2026-01-01T00:00:03Z"):
    body = (f"<task-notification><task-id>{task_id}</task-id>"
            f"<status>{status}</status><result>{result}</result>"
            f"<usage><subagent_tokens>{tokens}</subagent_tokens>"
            f"<tool_uses>{tools}</tool_uses>"
            f"<duration_ms>{dur_ms}</duration_ms></usage></task-notification>")
    return json.dumps({"type": "queue-operation", "timestamp": ts, "text": body})


# ── notification parsing ────────────────────────────────────────────────────

def test_notes_parse_queue_operation_and_user_lines(bga_env, tmp_path):
    transcript = bga_env["transcript"]
    transcript.write_text(
        _notification_line("task-1", "completed") + "\n"
        + json.dumps({"type": "user", "timestamp": "2026-01-01T00:00:04Z",
                       "text": _notification_line("task-2", "failed", result="boom")})
        + "\n")
    notes = srv._bga_notes(str(transcript))
    assert notes["task-1"]["status"] == "completed"
    assert notes["task-1"]["tokens"] == 100
    assert "task-2" in notes
    assert notes["task-2"]["status"] == "failed"


def test_notes_newest_notification_wins_on_resume(bga_env, tmp_path):
    transcript = bga_env["transcript"]
    transcript.write_text(
        _notification_line("task-1", "completed", ts="2026-01-01T00:00:03Z") + "\n")
    first = srv._bga_notes(str(transcript))
    assert first["task-1"]["status"] == "completed"
    with open(transcript, "a") as fh:
        fh.write(_notification_line("task-1", "failed",
                                     ts="2026-01-01T01:00:00Z") + "\n")
    second = srv._bga_notes(str(transcript))
    assert second["task-1"]["status"] == "failed"


# ── resume detection ─────────────────────────────────────────────────────────

def test_status_running_again_after_notification_if_mtime_newer(bga_env):
    meta = {"stoppedByUser": False}
    notif = {"status": "completed", "ts": 1000.0}
    assert srv._bga_status(meta, notif, mtime=1010.0, now=1011.0) == "running"
    assert srv._bga_status(meta, notif, mtime=1002.0, now=1011.0) == "completed"


def test_status_stale_when_never_notified_and_old(bga_env):
    meta = {}
    now = 10_000.0
    assert srv._bga_status(meta, None, mtime=now - 1801, now=now) == "stale"
    assert srv._bga_status(meta, None, mtime=now - 10, now=now) == "running"


def test_status_stopped_by_user_overrides_stale_guess(bga_env):
    meta = {"stoppedByUser": True}
    now = 10_000.0
    assert srv._bga_status(meta, None, mtime=now - 5, now=now) == "stopped"


# ── since/stable cursor ──────────────────────────────────────────────────────

def test_log_since_and_stable_cursor(bga_env):
    sdir = bga_env["sdir"]
    lines = [
        json.dumps({"type": "user", "timestamp": "2026-01-01T00:00:00Z",
                     "message": {"content": "do the thing"}}),
        _assistant_line("m1", text="working on it"),
        _assistant_line("m2", tool="Bash", tool_id="t1"),
    ]
    _write_agent(sdir, "abc123", lines,
                 {"agentType": "general", "description": "d", "toolUseId": "tu1",
                  "requestShape": "background"})
    resp = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "abc123",
                                                     "since": "1"})))
    body = json.loads(resp.text)
    assert body["from"] == 1
    assert len(body["events"]) == 1
    # tool_use has no result yet -> stable stops at its index
    assert body["stable"] == 1

    # resolve the pending tool call; stable should now reach the end
    with open(sdir / "agent-abc123.jsonl", "a") as fh:
        fh.write(_tool_result_line("t1") + "\n")
    resp2 = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "abc123"})))
    body2 = json.loads(resp2.text)
    assert body2["stable"] == len(body2["events"])
    assert body2["events"][-1]["ok"] is True


# ── traversal rejection ──────────────────────────────────────────────────────

def test_log_rejects_path_traversal_id(bga_env):
    resp = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "../x"})))
    assert resp.status == 403


def test_log_rejects_unknown_id(bga_env):
    resp = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "doesnotexist"})))
    assert resp.status == 403


# ── "finished" flag in the sidecar meta ─────────────────────────────────────

def test_status_finished_meta_is_done_without_notification(bga_env):
    now = 10_000.0
    meta = {"finished": True}
    assert srv._bga_status(meta, None, mtime=now - 5, now=now, meta_mtime=now - 4) == "completed"
    # written after the meta was stamped finished → resumed, running again
    assert srv._bga_status(meta, None, mtime=now - 1, now=now, meta_mtime=now - 60) == "running"


def test_bg_agents_running_counts_only_unfinished_background(bga_env):
    sdir, transcript = bga_env["sdir"], bga_env["transcript"]
    line = _assistant_line("m1", text="hi")
    _write_agent(sdir, "run1", [line], {"requestShape": "background"})
    _write_agent(sdir, "done1", [line], {"requestShape": "background", "finished": True})
    _write_agent(sdir, "fg1", [line], {"requestShape": "foreground"})
    _write_agent(sdir, "note1", [line], {"requestShape": "background"})
    note = json.loads(_notification_line("note1", "completed", ts="2999-01-01T00:00:00Z"))
    transcript.write_text(json.dumps(note, separators=(",", ":")) + "\n")
    now = os.path.getmtime(sdir / "agent-run1.jsonl") + 1
    srv._BGA_RUN.clear()
    assert srv.bg_agents_running(str(transcript), now) == 1
    # the running one finishes: Claude rewrites its meta
    (sdir / "agent-run1.meta.json").write_text(
        json.dumps({"requestShape": "background", "finished": True}))
    assert srv.bg_agents_running(str(transcript), now) == 0


# ── checklist: TaskCreate / TaskUpdate / TodoWrite ──────────────────────────

def test_task_create_update_tracks_checklist(bga_env):
    sdir = bga_env["sdir"]
    lines = [
        _tool_use_line("m1", "TaskCreate", {"subject": "write code",
                                             "description": "d", "activeForm": "Writing code"},
                       "t1", ts="2026-01-01T00:00:01Z"),
        _tool_result_line("t1", text="created",
                           tool_use_result={"task": {"id": "7"}},
                           ts="2026-01-01T00:00:02Z"),
        _tool_use_line("m2", "TaskCreate", {"subject": "run tests",
                                             "activeForm": "Running tests"},
                       "t2", ts="2026-01-01T00:00:03Z"),
        _tool_result_line("t2", text="created",
                           tool_use_result={"task": {"id": "8"}},
                           ts="2026-01-01T00:00:04Z"),
        _tool_use_line("m3", "TaskUpdate", {"taskId": "7", "status": "in_progress"},
                       "t3", ts="2026-01-01T00:00:05Z"),
    ]
    _write_agent(sdir, "chk1", lines, {"requestShape": "background", "agentType": "impl"})
    resp = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "chk1"})))
    body = json.loads(resp.text)
    assert body["total"] == 2 and body["done"] == 0
    assert body["step"] == "Writing code"
    assert [t["st"] for t in body["tasks"]] == ["in_progress", "pending"]

    with open(sdir / "agent-chk1.jsonl", "a") as fh:
        fh.write(_tool_use_line("m4", "TaskUpdate",
                                 {"taskId": "7", "status": "completed"},
                                 "t4", ts="2026-01-01T00:00:06Z") + "\n")
    resp2 = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "chk1"})))
    body2 = json.loads(resp2.text)
    assert body2["done"] == 1 and body2["total"] == 2


def test_task_update_deleted_removes_task(bga_env):
    sdir = bga_env["sdir"]
    lines = [
        _tool_use_line("m1", "TaskCreate", {"subject": "a", "activeForm": "A"},
                       "t1", ts="2026-01-01T00:00:01Z"),
        _tool_result_line("t1", tool_use_result={"task": {"id": "1"}}),
        _tool_use_line("m2", "TaskCreate", {"subject": "b", "activeForm": "B"},
                       "t2", ts="2026-01-01T00:00:02Z"),
        _tool_result_line("t2", tool_use_result={"task": {"id": "2"}}),
        _tool_use_line("m3", "TaskUpdate", {"taskId": "1", "status": "deleted"},
                       "t3", ts="2026-01-01T00:00:03Z"),
    ]
    _write_agent(sdir, "del1", lines, {"requestShape": "background"})
    resp = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "del1"})))
    body = json.loads(resp.text)
    assert body["total"] == 1
    assert body["tasks"][0]["s"] == "b"


def test_todo_write_replaces_checklist(bga_env):
    sdir = bga_env["sdir"]
    todos = [{"content": "one", "activeForm": "Doing one", "status": "completed"},
              {"content": "two", "activeForm": "Doing two", "status": "in_progress"},
              {"content": "three", "activeForm": "Doing three", "status": "pending"}]
    lines = [_tool_use_line("m1", "TodoWrite", {"todos": todos}, "t1")]
    _write_agent(sdir, "todo1", lines, {"requestShape": "background"})
    resp = asyncio.run(srv.api_bga_log(BgaRequest({"uuid": UUID, "id": "todo1"})))
    body = json.loads(resp.text)
    assert body["done"] == 1 and body["total"] == 3
    assert body["step"] == "Doing two"


# ── phase guess ──────────────────────────────────────────────────────────────

def test_phase_from_last_tool():
    events = [{"k": "tool", "n": "Read", "a": "foo.py"},
              {"k": "tool", "n": "Bash", "a": "npm test"}]
    assert srv._bga_phase(events) == "Testing"
    events2 = [{"k": "tool", "n": "Edit", "a": "foo.py"}]
    assert srv._bga_phase(events2) == "Editing"
    events3 = [{"k": "tool", "n": "Bash", "a": "ls -la"}]
    assert srv._bga_phase(events3) == "Running commands"
    assert srv._bga_phase([]) == ""


# ── ETA ──────────────────────────────────────────────────────────────────────

def test_eta_steps_basis_uses_completion_gaps(bga_env):
    tasks = [
        {"s": "a", "a": "A", "st": "completed", "ts_started": 0, "ts_done": 100},
        {"s": "b", "a": "B", "st": "completed", "ts_started": 100, "ts_done": 200},
        {"s": "c", "a": "C", "st": "pending", "ts_started": None, "ts_done": None},
    ]
    eta = srv._bga_eta(started=0, now=250, tasks=tasks, done=2, total=3,
                        agent_type="impl")
    assert eta["basis"] == "steps"
    assert eta["sec"] > 0


def test_eta_typical_basis(bga_env, monkeypatch):
    monkeypatch.setattr(srv, "_bga_typical", lambda t: (300, 600, 10))
    eta = srv._bga_eta(started=0, now=100, tasks=[], done=0, total=0,
                        agent_type="impl")
    assert eta["basis"] == "typical"
    assert eta["sec"] == 200  # p50 - elapsed
    assert eta["p50"] == 300 and eta["p90"] == 600

    past_p90 = srv._bga_eta(started=0, now=700, tasks=[], done=0, total=0,
                             agent_type="impl")
    assert past_p90["sec"] is None and past_p90["basis"] == "typical"


def test_eta_none_when_no_checklist_and_no_typical(bga_env, monkeypatch):
    monkeypatch.setattr(srv, "_bga_typical", lambda t: None)
    eta = srv._bga_eta(started=0, now=100, tasks=[], done=0, total=0,
                        agent_type="impl")
    assert eta == {"sec": None, "basis": None, "p50": None, "p90": None}


def test_bga_typical_build_from_fixture_metas(tmp_path, monkeypatch):
    import time as _time
    from datetime import datetime, timezone
    proj = tmp_path / "projects" / "p1" / "s1" / "subagents"
    proj.mkdir(parents=True)
    real_now = _time.time()
    for i in range(6):
        meta_path = proj / f"agent-{i}.meta.json"
        jsonl_path = proj / f"agent-{i}.jsonl"
        meta_path.write_text(json.dumps({"agentType": "impl"}))
        mtime = real_now - 2000 - i
        start_ts = datetime.fromtimestamp(
            mtime - (100 + i * 10), tz=timezone.utc).isoformat().replace("+00:00", "Z")
        jsonl_path.write_text(
            json.dumps({"type": "user", "timestamp": start_ts},
                        separators=(",", ":")) + "\n")
        os.utime(jsonl_path, (mtime, mtime))
    monkeypatch.setattr(srv, "_BGA_TYPICAL_CACHE", {})
    monkeypatch.setattr(srv, "_BGA_TYPICAL_FILE", str(tmp_path / "typical.json"))
    with monkeypatch.context() as m:
        m.setattr("glob.glob", lambda pat: [str(p) for p in proj.glob("agent-*.meta.json")])
        srv._bga_typical_build()
    assert "impl" in srv._BGA_TYPICAL_CACHE
    assert srv._BGA_TYPICAL_CACHE["impl"]["n"] == 6
