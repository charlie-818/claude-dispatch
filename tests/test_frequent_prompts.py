"""Frequent per-repo prompts surfaced on the new-chat welcome."""
import json

import frequent_prompts as fp

NOW = 1_800_000_000.0


def _write(tmp_path, rows):
    p = tmp_path / "history.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return str(p)


def _row(text, project="/repo/a", days_ago=1, pasted=None):
    return {"display": text, "project": project, "pastedContents": pasted or {},
            "timestamp": int((NOW - days_ago * 86400) * 1000)}


def test_ranks_repeats_for_cwd_only(tmp_path):
    path = _write(tmp_path, [
        _row("run the tests please"), _row("Run the tests please."),
        _row("run the tests please"),
        _row("push and deploy now"), _row("push and deploy now"),
        _row("one off question here"),                      # sent once
        _row("other repo prompt x", project="/repo/b"),
        _row("other repo prompt x", project="/repo/b"),
    ])
    got = fp.frequent("/repo/a", path=path, now=NOW)
    assert [g["text"] for g in got] == ["run the tests please", "push and deploy now"]
    assert got[0]["count"] == 3


def test_skips_slash_short_and_pastes(tmp_path):
    path = _write(tmp_path, [
        _row("/clear"), _row("/clear"), _row("yes"), _row("yes"),
        _row("look at [Pasted text #1 +40 lines]"),
        _row("look at [Pasted text #1 +40 lines]"),
        _row("fix this thing", pasted={"1": {"content": "x"}}),
        _row("fix this thing", pasted={"1": {"content": "x"}}),
    ])
    assert fp.frequent("/repo/a", path=path, now=NOW) == []


def test_recency_beats_old_bulk(tmp_path):
    rows = [_row("old habit prompt here", days_ago=200)] * 5
    rows += [_row("fresh habit prompt here", days_ago=1)] * 2
    path = _write(tmp_path, rows)
    got = fp.frequent("/repo/a", path=path, now=NOW)
    assert got[0]["text"] == "fresh habit prompt here"


def test_missing_history_and_empty_cwd(tmp_path):
    assert fp.frequent("/repo/a", path=str(tmp_path / "nope"), now=NOW) == []
    assert fp.frequent("", path=str(tmp_path / "nope"), now=NOW) == []
