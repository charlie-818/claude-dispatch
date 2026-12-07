"""Deliverable picking: newest work wins, shell-built files count, noise doesn't."""
import json, os, time, datetime

import server as srv


def _ts(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _bash(cmd, cwd, t, id_="t1"):
    return {"type": "assistant", "cwd": cwd, "timestamp": _ts(t),
            "message": {"content": [{"type": "tool_use", "id": id_, "name": "Bash",
                                     "input": {"command": cmd}}]}}


def _result(id_, text, t):
    return {"type": "user", "timestamp": _ts(t),
            "message": {"content": [{"type": "tool_result", "tool_use_id": id_, "content": text}]}}


def _say(text, t):
    return {"type": "assistant", "timestamp": _ts(t),
            "message": {"content": [{"type": "text", "text": text}]}}


def _scan(tmp_path, rows):
    tp = tmp_path / "t.jsonl"
    tp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    srv._DELIV.pop(str(tp), None)
    return srv._deliv_scan(str(tp))


def test_health_probe_is_not_the_page():
    assert srv._page_excluded("https://as-live-production.up.railway.app/heartbeat")
    assert srv._page_excluded("https://x.vercel.app/healthz")
    assert not srv._page_excluded("https://x.vercel.app/pricing")


def test_script_built_pdf_is_picked(tmp_path):
    now = time.time()
    out = tmp_path / "out"; out.mkdir()
    pdf = out / "Deck.pdf"; pdf.write_bytes(b"%PDF")
    dv = _scan(tmp_path, [_bash(f"cd {tmp_path}; python3 build.py && pdfinfo out/Deck.pdf",
                                str(tmp_path), now)])
    assert dv and dv["kind"] == "file" and dv["path"] == str(pdf)


def test_old_input_file_is_not_picked(tmp_path):
    now = time.time()
    f = tmp_path / "notes.md"; f.write_text("x")
    os.utime(f, (now - 7200, now - 7200))           # untouched for two hours
    assert _scan(tmp_path, [_bash(f"cat {f}", str(tmp_path), now)]) is None


def test_newest_work_beats_an_earlier_page(tmp_path):
    now = time.time()
    pdf = tmp_path / "Brief.pdf"; pdf.write_bytes(b"%PDF")
    dv = _scan(tmp_path, [
        _say("Deployed: https://brief.vercel.app/", now - 30),
        _bash(f"python3 make.py && open {pdf}", str(tmp_path), now, "t2"),
    ])
    assert dv["kind"] == "file" and dv["label"] == "Brief.pdf"


def test_pr_only_from_own_command_or_reply(tmp_path):
    now = time.time()
    url = "https://github.com/o/r/pull/9"
    assert _scan(tmp_path, [_bash("cat notes.txt", str(tmp_path), now, "a"),
                            _result("a", f"see {url}", now)]) is None
    dv = _scan(tmp_path, [_bash("gh pr create --fill", str(tmp_path), now, "b"),
                          _result("b", url, now)])
    assert dv == {"kind": "pr", "label": "PR #9", "url": url}
