"""Usage suggestions: file read + filtering/sorting, fleet join, and the
notify loop's pure decision logic."""
import json
import time

import usage_suggest as us


def _write(path, data):
    path.write_text(json.dumps(data))


def test_read_suggestions_missing_file(tmp_path):
    data, mtime = us.read_suggestions(str(tmp_path / "nope.json"))
    assert data == {}
    assert mtime is None


def test_read_suggestions_bad_json(tmp_path):
    p = tmp_path / "suggestions.json"
    p.write_text("not json")
    data, mtime = us.read_suggestions(str(p))
    assert data == {}
    assert mtime is None


def test_read_suggestions_caches_on_mtime(tmp_path):
    p = tmp_path / "suggestions.json"
    _write(p, {"usage": {"spare_pct": 1}})
    data, mtime = us.read_suggestions(str(p))
    assert data["usage"]["spare_pct"] == 1
    # even if we rewrite with the same mtime second-resolution, cache key is
    # (path, mtime_ns) so a real change is always picked up
    _write(p, {"usage": {"spare_pct": 2}})
    data2, mtime2 = us.read_suggestions(str(p))
    assert data2["usage"]["spare_pct"] == 2


def test_visible_items_filters_and_sorts():
    items = [
        {"id": "a", "status": "new", "score": 10, "title": "low"},
        {"id": "b", "status": "new", "score": 90, "title": "high"},
        {"id": "c", "status": "dismissed", "score": 99, "title": "hidden"},
        {"id": "d", "status": "done", "score": 99, "title": "hidden2"},
        {"id": "e", "status": "spawned", "score": 50, "title": "mid",
         "pane_uuid": "UUID-1"},
    ]
    fleet_rows = [{"uuid": "UUID-1", "state": "working", "prompt": None}]
    out = us.visible_items(items, fleet_rows)
    ids = [i["id"] for i in out]
    assert ids == ["b", "a", "e"]            # to run by score, then already run
    spawned = next(i for i in out if i["id"] == "e")
    assert spawned["pane_state"] == "working"


def test_visible_items_drops_spawned_with_gone_pane():
    items = [
        {"id": "a", "status": "new", "score": 10, "title": "fresh"},
        {"id": "b", "status": "spawned", "score": 90, "pane_uuid": "DEAD"},
        {"id": "c", "status": "spawned", "score": 80, "pane_uuid": None},
    ]
    assert [i["id"] for i in us.visible_items(items, [])] == ["a"]


PROMPT = "Trace why the cost total drops when a chat goes idle, then fix it."


def _chat(sid, prompt, **kw):
    return {"session_id": sid, "provider": "claude", "project": "app", "cwd": "/app",
            "first": 1000, "last": 2000, "search": prompt, **kw}


def _ran(**kw):
    return {"id": "a", "status": "spawned", "score": 90, "pane_uuid": "P1",
            "prompt": PROMPT, "spawned_at": 1000, "repo_path": "/app", **kw}


def test_closed_chat_can_be_resumed():
    [row] = us.visible_items([_ran()], [], history=[_chat("S1", PROMPT + " more")])
    assert row["pane_state"] == "gone" and row["open_uuid"] is None
    assert row["chat"] == {"session_id": "S1", "provider": "claude", "project": "app"}


def test_resumed_chat_opens_in_its_new_pane():
    rows = [{"uuid": "P2", "sid": "S1", "state": "working"}]
    [row] = us.visible_items([_ran()], rows, history=[_chat("S1", PROMPT)])
    assert (row["open_uuid"], row["pane_state"]) == ("P2", "working")


def test_pane_that_moved_on_is_not_the_ideas_chat():
    rows = [{"uuid": "P1", "sid": "OTHER", "state": "idle"}]
    [row] = us.visible_items([_ran()], rows, history=[_chat("S1", PROMPT)])
    assert row["open_uuid"] is None and row["chat"]["session_id"] == "S1"


def test_prompt_matches_inside_a_paste_tag():
    e = _chat("S1", f'<pasted_content id="4212"> {PROMPT} </pasted_content>')
    assert us.chat_for(_ran(), us.index_chats([e])) is e


def test_reworded_prompt_matches_only_by_repo_and_time():
    item = _ran(prompt="Repo at /app/somewhere/long has 121 uncommitted changes")
    old = "Repo at /app/somewhere/long has 116 uncommitted changes"
    hit = _chat("S1", old, first=1001)
    others = [_chat("S2", old, first=9000), _chat("S3", old, cwd="/other")]
    assert us.chat_for(item, us.index_chats([*others, hit])) is hit
    assert us.chat_for(item, us.index_chats(others)) is None


def test_idea_run_by_hand_counts_as_run():
    new = _ran(status="new", pane_uuid=None, spawned_at=None)
    [row] = us.visible_items([new], [], history=[_chat("S1", PROMPT)])
    assert row["status"] == "spawned" and row["chat"]["session_id"] == "S1"


def test_visible_items_caps_at_limit():
    items = [{"id": str(i), "status": "new", "score": i} for i in range(20)]
    out = us.visible_items(items, [])
    assert len(out) == us.MAX_ITEMS
    assert out[0]["id"] == "19"              # highest score first


def test_fleet_pane_state_needs_input():
    rows = [{"uuid": "U1", "state": "idle", "prompt": {"text": "approve?"}}]
    assert us._fleet_pane_state("U1", rows) == "needs-input"


def test_fleet_pane_state_idle_working_gone():
    rows = [{"uuid": "U1", "state": "working", "prompt": None},
             {"uuid": "U2", "state": "idle", "prompt": None},
             {"uuid": "U3", "state": "ended", "prompt": None}]
    assert us._fleet_pane_state("U1", rows) == "working"
    assert us._fleet_pane_state("U2", rows) == "idle"
    assert us._fleet_pane_state("U3", rows) == "gone"      # pane closed
    assert us._fleet_pane_state("U-missing", rows) == "gone"
    assert us._fleet_pane_state(None, rows) == "gone"


def test_eligible_for_notify_requires_spare_capacity():
    usage = {"spare_pct": 10, "recommend_spawn": 2}
    items = [{"id": "a", "status": "new", "score": 80}]
    assert us.eligible_for_notify(usage, items, set()) == []


def test_eligible_for_notify_requires_recommend_spawn():
    usage = {"spare_pct": 50, "recommend_spawn": 0}
    items = [{"id": "a", "status": "new", "score": 80}]
    assert us.eligible_for_notify(usage, items, set()) == []


def test_eligible_for_notify_filters_status_score_and_dedupe():
    usage = {"spare_pct": 50, "recommend_spawn": 1}
    items = [
        {"id": "a", "status": "new", "score": 80},
        {"id": "b", "status": "new", "score": 40},      # below threshold
        {"id": "c", "status": "spawned", "score": 90},  # wrong status
        {"id": "d", "status": "new", "score": 70},       # already notified
    ]
    out = us.eligible_for_notify(usage, items, {"d"})
    assert [i["id"] for i in out] == ["a"]


def test_notify_decision_cooldown():
    usage = {"spare_pct": 50, "recommend_spawn": 1}
    items = [{"id": "a", "status": "new", "score": 80, "title": "fix CI"}]
    now = time.time()
    should, eligible = us.notify_decision(usage, items, set(), now - 3600, now)
    assert should is False                   # within 6h cooldown
    assert eligible == []

    should2, eligible2 = us.notify_decision(usage, items, set(), now - 7 * 3600, now)
    assert should2 is True
    assert [i["id"] for i in eligible2] == ["a"]


def test_notify_decision_nothing_eligible():
    usage = {"spare_pct": 50, "recommend_spawn": 1}
    should, eligible = us.notify_decision(usage, [], set(), 0, time.time())
    assert should is False
    assert eligible == []


def test_notify_body_with_account_and_more():
    usage = {"best_account": 1, "spare_pct": 69.6}
    items = [{"id": "a", "title": "Fix failing CI on vaulto-app#41"},
             {"id": "b", "title": "other"},
             {"id": "c", "title": "other2"}]
    body = us.notify_body(usage, items)
    assert body.startswith("acct 1: ~70% of week unused")
    assert "Fix failing CI on vaulto-app#41" in body
    assert "(+2 more)" in body


def test_notify_body_falls_back_to_headline_without_account():
    usage = {"headline": "Plenty of headroom this week"}
    items = [{"id": "a", "title": "only one"}]
    body = us.notify_body(usage, items)
    assert body == "Plenty of headroom this week · only one"


def test_cli_installed_false_when_missing(monkeypatch):
    monkeypatch.setattr(us.shutil, "which", lambda name: None)
    monkeypatch.setattr(us.os.path, "isfile", lambda path: False)
    assert us.cli_installed() is False


def test_grouped_repos_nests_items_by_rank():
    data = {
        "repos": [
            {"key": "r1", "repo_name": "repo-one", "thesis": "do the thing",
             "next": "ship it"},
            {"key": "r2", "repo_name": "repo-two", "thesis": None, "next": None},
        ],
        "items": [
            {"id": "a", "status": "new", "score": 50, "repo_key": "r1"},
            {"id": "b", "status": "new", "score": 10, "repo_key": "r2"},
        ],
    }
    groups = us.grouped_repos(data, [])
    assert [g["repo_name"] for g in groups] == ["repo-one", "repo-two"]
    assert [i["id"] for i in groups[0]["items"]] == ["a"]
    assert [i["id"] for i in groups[1]["items"]] == ["b"]


def test_grouped_repos_drops_empty_thesisless_repo():
    data = {
        "repos": [{"key": "r1", "repo_name": "empty", "thesis": None}],
        "items": [],
    }
    assert us.grouped_repos(data, []) == []


def test_grouped_repos_keeps_repo_with_thesis_but_no_items():
    data = {
        "repos": [{"key": "r1", "repo_name": "quiet", "thesis": "steady state"}],
        "items": [],
    }
    groups = us.grouped_repos(data, [])
    assert len(groups) == 1
    assert groups[0]["items"] == []


def test_grouped_repos_caps_at_limit():
    data = {
        "repos": [{"key": f"r{i}", "repo_name": f"repo{i}", "thesis": "x"}
                  for i in range(8)],
        "items": [],
    }
    groups = us.grouped_repos(data, [], limit=6)
    assert len(groups) == 6


def test_grouped_repos_other_group_for_unknown_repo_key():
    data = {
        "repos": [{"key": "r1", "repo_name": "known", "thesis": "x"}],
        "items": [
            {"id": "a", "status": "new", "score": 10, "repo_key": "r1"},
            {"id": "b", "status": "new", "score": 20, "repo_key": "unknown"},
            {"id": "c", "status": "new", "score": 30},   # no repo_key at all
        ],
    }
    groups = us.grouped_repos(data, [])
    other = next(g for g in groups if g["repo_name"] == "other")
    assert other["thesis"] is None
    assert {i["id"] for i in other["items"]} == {"b", "c"}


def test_grouped_repos_no_repos_key_falls_back_to_other():
    groups = us.grouped_repos({"items": [{"id": "a", "status": "new"}]}, [])
    assert len(groups) == 1
    assert groups[0]["repo_name"] == "other"


def test_notify_body_leads_with_top_repo_next():
    usage = {"spare_pct": 50}
    items = [{"id": "a", "title": "x"}, {"id": "b", "title": "y"},
              {"id": "c", "title": "z"}]
    repos = [{"repo_name": "tokenized-staking", "next": "wire up slashing"}]
    body = us.notify_body(usage, items, repos)
    assert body == "tokenized-staking: wire up slashing · 3 ideas"


def test_notify_body_falls_back_when_no_next():
    usage = {"best_account": 1, "spare_pct": 69.6}
    items = [{"id": "a", "title": "Fix failing CI on vaulto-app#41"}]
    repos = [{"repo_name": "tokenized-staking", "next": None}]
    body = us.notify_body(usage, items, repos)
    assert body.startswith("acct 1: ~70% of week unused")


def test_repo_ideas_only_this_repo_new_best_first():
    items = [
        {"id": "a", "status": "new", "prompt": "do a", "repo_path": "/r", "score": 50},
        {"id": "b", "status": "new", "prompt": "do b", "repo_path": "/r", "score": 90},
        {"id": "c", "status": "new", "prompt": "do c", "repo_path": "/other", "score": 99},
        {"id": "d", "status": "dismissed", "prompt": "do d", "repo_path": "/r", "score": 99},
        {"id": "e", "status": "new", "prompt": "do e", "repo_path": "/rx", "score": 99},
    ]
    assert [i["id"] for i in us.repo_ideas(items, "/r/sub/")] == ["b", "a"]
    assert us.repo_ideas(items, "") == []
