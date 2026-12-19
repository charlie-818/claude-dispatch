"""Every chat row with a prompt shows a subject line."""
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
    assert srv._row_brief("P", 0, "/x/s1.jsonl", None) == {}
