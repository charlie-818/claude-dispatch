import json
import os

import pytest

import server as srv


def _write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")


@pytest.fixture(autouse=True)
def _isolate_ops():
    srv._OPS.clear()
    yield
    srv._OPS.clear()


def _tool_use(tid, name="Bash", inp=None, ts="2026-11-20T00:00:00Z"):
    return {"type": "assistant", "timestamp": ts,
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": tid, "name": name,
                 "input": inp or {"command": "ls"}}]}}


def _tool_result(tid, text="ok", is_error=False, ts="2026-11-20T00:00:01Z"):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "is_error": is_error,
                 "content": [{"type": "text", "text": text}]}]}}


def test_ok_result_classified(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_use("t1"), _tool_result("t1", text="done", is_error=False)])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert len(st["res"]) == 1
    assert st["res"][0]["cls"] == "ok"
    assert st["res"][0]["tool"] == "Bash"


def test_err_result_classified(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_use("t1"), _tool_result("t1", text="boom", is_error=True)])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert st["res"][0]["cls"] == "err"


def test_user_declined_classified(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_use("t1"), _tool_result(
        "t1", text="The user doesn't want to proceed with this tool use.",
        is_error=True)])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert st["res"][0]["cls"] == "user"


def test_user_interrupted_classified(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_use("t1"), _tool_result(
        "t1", text="Request interrupted by user", is_error=True)])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert st["res"][0]["cls"] == "user"


def test_env_classified(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_use("t1"), _tool_result(
        "t1", text="getaddrinfo ENOTFOUND", is_error=True)])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert st["res"][0]["cls"] == "env"


def test_result_without_matching_pend_is_skipped(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_result("no-such-id", text="orphan")])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert st["res"] == []


def test_res_capped_at_24(tmp_path):
    p = tmp_path / "sess.jsonl"
    rows = []
    for i in range(30):
        tid = f"t{i}"
        rows.append(_tool_use(tid))
        rows.append(_tool_result(tid, text=f"result-{i}"))
    _write(p, rows)
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert len(st["res"]) == 24
    assert st["res"][0]["arg"] or st["res"][0]["tool"] == "Bash"
    # oldest 6 (t0..t5) truncated, last entry is the most recent (t29)
    seen_tools = [r["tool"] for r in st["res"]]
    assert seen_tools == ["Bash"] * 24


def test_pend_capped_at_64(tmp_path):
    p = tmp_path / "sess.jsonl"
    rows = [_tool_use(f"t{i}") for i in range(80)]
    _write(p, rows)
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert len(st["pend"]) == 64
    assert "t0" not in st["pend"]
    assert "t79" in st["pend"]


def test_incremental_accumulates_across_calls(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_use("t1"), _tool_result("t1", text="ok1")])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert len(st["res"]) == 1

    with open(p, "a") as fh:
        fh.write(json.dumps(_tool_use("t2"), separators=(",", ":")) + "\n")
        fh.write(json.dumps(_tool_result("t2", text="ok2"), separators=(",", ":")) + "\n")
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert len(st["res"]) == 2


def test_api_error_message_sets_apierr(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [{"type": "assistant", "timestamp": "2026-11-20T00:00:00Z",
                "isApiErrorMessage": True,
                "message": {"role": "assistant", "content": []}}])
    srv.session_ops(str(p))
    st = srv._OPS[str(p)]
    assert st["apierr"] > 0


def test_return_value_shape_unchanged(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write(p, [_tool_use("t1"), _tool_result("t1", text="ok")])
    result = srv.session_ops(str(p))
    assert isinstance(result, tuple) and len(result) == 2
    fn, pn = result
    assert isinstance(fn, int) and isinstance(pn, int)
