"""Every chat row with a prompt shows a subject line."""
import asyncio
import json

import pytest

import server as srv


@pytest.fixture
def saved(monkeypatch):
    d = {"P": {"prompts": 2, "running": False, "gist": "Fixed login", "need": "Say go",
               "sid": "s1", "at": 1}}
    monkeypatch.setattr(srv, "_summaries", d)
    return d


def test_current_brief_has_gist_and_need(saved):
    assert srv._row_brief("P", 2, "/x/s1.jsonl", "hi") == {"gist": "Fixed login", "need": "Say go"}


def test_stale_brief_keeps_gist_but_drops_need(saved):
    assert srv._row_brief("P", 3, "/x/s1.jsonl", "hi") == {"gist": "Fixed login"}


def test_resumed_chat_finds_brief_from_old_pane(saved):
    assert srv._row_brief("NEW", 3, "/x/s1.jsonl", "hi") == {"gist": "Fixed login"}


def test_other_session_in_same_pane_falls_back_to_prompt(saved):
    assert srv._row_brief("P", 2, "/x/s2.jsonl", "add dark mode") == {"gist": "add dark mode"}


def test_no_summary_falls_back_to_prompt(saved):
    saved["P"]["gist"] = "No summary to display"
    assert srv._row_brief("P", 2, "/x/s1.jsonl", "hi")["gist"] == "hi"


def test_unprompted_chat_stays_empty(saved):
    assert srv._row_brief("OTHER", 0, "/x/s9.jsonl", None) == {}


def test_long_history_after_restart_keeps_its_subject(tmp_path, saved, monkeypatch):
    """The only prompt sits before the tail the server reads on first sight."""
    monkeypatch.setattr(srv, "_OPS", {})
    path = tmp_path / "s1.jsonl"
    prompt = {"type": "user", "uuid": "u1", "message": {"role": "user", "content": "fix login"}}
    filler = json.dumps({"type": "assistant", "message": {
        "role": "assistant", "content": [{"type": "text", "text": "x" * 1000}]}})
    path.write_text(json.dumps(prompt, separators=(",", ":")) + "\n")
    assert srv.session_ops(str(path))[1] == 1           # seen while the file is short
    with path.open("a") as fh:
        fh.write((filler + "\n") * 4200)
    assert path.stat().st_size > 4_000_000
    srv._OPS.clear()                                    # the restart
    prompts = srv.session_ops(str(path))[1]
    assert prompts == 0
    assert srv._row_brief("P", prompts, str(path), None) == {"gist": "Fixed login"}
    assert srv._row_brief("NEW-PANE", prompts, str(path), None) == {"gist": "Fixed login"}


def test_new_chat_in_a_reused_pane_shows_no_old_subject(saved):
    assert srv._row_brief("P", 0, "/x/new.jsonl", None) == {}
    del saved["P"]["sid"]                               # saved before sids were kept
    assert srv._row_brief("P", 0, "/x/new.jsonl", None) == {}


@pytest.mark.parametrize("keep_sid", [True, False])
def test_summary_fetch_never_returns_the_panes_previous_chat(tmp_path, saved, keep_sid):
    if not keep_sid:
        del saved["P"]["sid"]
    path = tmp_path / "new.jsonl"
    path.write_text("")
    assert asyncio.run(srv._ensure_summary("P", str(path), 0, False)) is None
