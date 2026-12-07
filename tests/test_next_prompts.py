import asyncio

import server as srv


class _Proc:
    def __init__(self, out):
        self.out = out

    async def communicate(self):
        return self.out.encode(), b""


def _run(monkeypatch, out, running=False):
    seen = {}

    async def fake_exec(*cmd, **kw):
        seen["ask"] = cmd[-1]
        return _Proc(out)

    monkeypatch.setattr(srv.asyncio, "create_subprocess_exec", fake_exec)
    res = asyncio.run(srv._provider_summary("claude", "user: hi", running))
    return res, seen["ask"]


def test_next_lines_parsed_capped_and_deduped(monkeypatch):
    out = ("SUMMARY: Did a thing\nGIST: Did a thing\nSUCCESS: NONE\nNEED: NONE\n"
           "NEXT: Commit and push it\nNEXT: \"Add a test for the parser\"\n"
           "NEXT: commit and push it\nNEXT: Deploy to the Mac Mini\nNEXT: Fourth one\n")
    (summary, success, gist, need, nxt), ask = _run(monkeypatch, out)
    assert summary == "Did a thing" and need is None
    assert nxt == ["Commit and push it", "Add a test for the parser", "Deploy to the Mac Mini"]
    assert "NEXT:" in ask
    assert srv._is_labeler(ask)          # still filtered out of transcripts


def test_no_next_requested_while_running(monkeypatch):
    out = "SUMMARY: Working\nGIST: Working\nSUCCESS: Tests pass\nNEED: NONE\n"
    (_, _, _, _, nxt), ask = _run(monkeypatch, out, running=True)
    assert nxt == [] and "NEXT:" not in ask


def test_none_next_dropped(monkeypatch):
    out = "SUMMARY: x\nGIST: x\nSUCCESS: NONE\nNEED: NONE\nNEXT: NONE\n"
    (_, _, _, _, nxt), _ = _run(monkeypatch, out)
    assert nxt == []
