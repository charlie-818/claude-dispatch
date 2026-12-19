"""Per-chat timeline: live branch only, edit size, tokens, reply gist."""
import asyncio
import json

from aiohttp.test_utils import make_mocked_request

import server as srv


def _w(path, recs):
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\n")


def _user(uid, parent, text, ts="2026-12-01T10:00:00Z"):
    return {"type": "user", "uuid": uid, "parentUuid": parent, "timestamp": ts,
            "message": {"role": "user", "content": text}}


def _asst(uid, parent, mid, content, out=10, ts="2026-12-01T10:00:05Z"):
    return {"type": "assistant", "uuid": uid, "parentUuid": parent, "timestamp": ts,
            "message": {"id": mid, "role": "assistant", "content": content,
                        "usage": {"input_tokens": 1, "output_tokens": out,
                                  "cache_read_input_tokens": 100}}}


def _edit_result(uid, parent, fp, lines):
    return {"type": "user", "uuid": uid, "parentUuid": parent,
            "timestamp": "2026-12-01T10:00:03Z",
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
            "toolUseResult": {"filePath": fp, "structuredPatch": [{"lines": lines}]}}


def test_timeline_counts_edits_tokens_and_reply(tmp_path):
    p = tmp_path / "t.jsonl"
    _w(p, [
        _user("u1", None, "fix the bug"),
        _asst("a1", "u1", "m1", [{"type": "tool_use", "id": "t1", "name": "Edit",
                                  "input": {}}], out=5),
        _edit_result("r1", "a1", "/x/app.py", ["+new", "-old", " ctx", "+more"]),
        _asst("a2", "r1", "m2", [{"type": "text", "text": "**Fixed** the bug.\n\nDetails…"}],
              out=7, ts="2026-12-01T10:00:20Z"),
    ])
    (row,) = srv._claude_timeline(str(p))
    assert row["id"] == "u1" and row["prompt"] == "fix the bug"
    assert (row["add"], row["del"], row["files"], row["nfiles"]) == (2, 1, ["app.py"], 1)
    assert row["out"] == 12 and row["total"] == 12 + 2 + 200
    assert row["tools"] == 1 and row["secs"] == 20
    assert row["reply"] == "Fixed the bug."


def test_timeline_skips_rewound_branch(tmp_path):
    p = tmp_path / "t.jsonl"
    _w(p, [
        _user("u1", None, "first"),
        _asst("a1", "u1", "m1", [{"type": "text", "text": "one"}]),
        _user("u2", "a1", "abandoned"),
        _asst("a2", "u2", "m2", [{"type": "text", "text": "two"}]),
        _user("u3", "a1", "second try"),           # rewound back to a1
        _asst("a3", "u3", "m3", [{"type": "text", "text": "three"}]),
    ])
    assert [r["prompt"] for r in srv._claude_timeline(str(p))] == ["first", "second try"]


def test_timeline_walks_through_compaction_with_rewritten_uuid(tmp_path):
    p = tmp_path / "t.jsonl"
    _w(p, [
        _user("u1", None, "before compact"),
        _asst("a1", "u1", "m1", [{"type": "text", "text": "ok"}]),
        {"type": "system", "subtype": "compact_boundary", "uuid": "b1",
         "parentUuid": None, "logicalParentUuid": "a1"},
        _asst("a1", "b1", "m1", [{"type": "text", "text": "ok"}]),   # rewritten copy
        _user("u2", "a1", "after compact"),
        _asst("a2", "u2", "m2", [{"type": "text", "text": "done"}]),
    ])
    assert [r["prompt"] for r in srv._claude_timeline(str(p))] == [
        "before compact", "after compact"]


def _get(monkeypatch, projects, query, fleet=None):
    monkeypatch.setattr(srv, "authed", lambda r: True)
    monkeypatch.setattr(srv, "_PROJECTS_DIR", str(projects))
    monkeypatch.setattr(srv, "read_fleet_files", lambda: fleet or {})
    r = asyncio.run(srv.api_timeline(make_mocked_request("GET", "/api/timeline?" + query)))
    return r.status, json.loads(r.body)


SID = "0b8ad6c3-7a52-4f0e-9d53-2f1f4f3f9a11"


def test_timeline_by_session_id_reads_a_closed_chat(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    _w(tmp_path / "proj" / f"{SID}.jsonl", [_user("u1", None, "hello")])
    status, d = _get(monkeypatch, tmp_path, "sid=" + SID)
    assert status == 200 and d["supported"] and not d["running"]
    assert [t["prompt"] for t in d["turns"]] == ["hello"]
    _, d = _get(monkeypatch, tmp_path, "sid=" + SID, {"P": {"sid": SID, "state": "working"}})
    assert d["running"]


def test_timeline_refuses_a_session_id_that_is_not_one(tmp_path, monkeypatch):
    for bad in ("..%2F..%2Fetc", "*", SID + "%2F.."):
        assert _get(monkeypatch, tmp_path, "sid=" + bad)[0] == 400
    assert _get(monkeypatch, tmp_path, "sid=" + SID)[1] == {"turns": [], "supported": False}
