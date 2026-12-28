"""Claude Code's live turn line + checklist (newer CLI UI)."""
import server as srv

# Real screen tail, captured from a running pane (\xa0 as Claude paints it).
SCREEN = (
    "⏺ Bash(cat > grab.py <<'EOF'\n"
    "  ⎿ \xa0Running…\n"
    "· Parsing spinner + checklist… (34s · ↓ 3.5k tokens)\n"
    "  ⎿ \xa0◼ Parse new spinner line + checklist\n"
    "     ◻ Wire live stats into fleet row\n"
    "     ◻ Show tokens/time/checklist on phone\n"
    "     ◻ Tests + commit\n"
    "──────────────────────────────────────────\n"
    "❯\n"
    "──────────────────────────────────────────\n"
    "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt · ctrl+t to hide tasks\n"
)


def test_parses_real_screen():
    lv = srv.parse_claude_live(SCREEN)
    assert lv["verb"] == "Parsing spinner + checklist"
    assert lv["elapsed"] == 34
    assert lv["tokens"] == 3500
    assert lv["thought"] is None
    assert [t["st"] for t in lv["tasks"]] == ["in_progress", "pending", "pending", "pending"]
    assert (lv["done"], lv["total"]) == (0, 4)
    assert lv["step"] == "Parse new spinner line + checklist"


def test_full_parenthesis_wrapped_task_and_hidden_rows():
    lv = srv.parse_claude_live(
        "· Pulling Helius bill and usage… (1h 4m 42s · ↓ 22.6k tokens · thought for 2s)\n"
        "  ⎿  ✔ Get real Helius bill + usage\n"
        "     ◼ Map every Helius consumer and call pattern that is\n"
        "       very long\n"
        "     ◻ Price Helius plans and alternatives\n"
        "     … +2 pending\n")
    assert lv["elapsed"] == 3882 and lv["tokens"] == 22600 and lv["thought"] == 2
    assert lv["step"] == "Map every Helius consumer and call pattern that is very long"
    assert (lv["done"], lv["total"]) == (1, 5)
    assert len(lv["tasks"]) == 3


def test_parenthesis_wrapped_onto_next_row():
    lv = srv.parse_claude_live("✻ Thinking… (2m 5s · ↓\n1.2M tokens)\n")
    assert lv["elapsed"] == 125 and lv["tokens"] == 1_200_000 and lv["tasks"] == []


def test_no_live_turn():
    assert srv.parse_claude_live("⏺ Done.\n✻ Worked for 1m 3s\n❯\n") is None
    assert srv.parse_claude_live("") is None
    # an ellipsis in prose is not a spinner
    assert srv.parse_claude_live("· Loading… (see below)\n") is None


def test_checklist_is_not_a_prompt():
    assert srv.detect_prompt(SCREEN, "claude") is None


def test_is_spinner_new_and_old_format():
    assert srv._is_spinner("· Pulling Helius bill and usage… (4m 42s · ↓ 22.6k tokens · thought for 2s)")
    assert srv._is_spinner("✶ Seasoning… (2m 52s)")
    assert not srv._is_spinner("✻ Worked for 1m 3s")


def test_hook_status_first_and_summary_row():
    # pasted from a live pane: hook status ahead of the elapsed time, and a
    # "N/M tasks done" summary row with the list flush left under it
    lv = srv.parse_claude_live(
        "· Cutting bank-p3 duplicate reads… (running Stop hooks… 0/4 · 8s · ↓ 391 tokens · thought for 3s)\n"
        "0/3 tasks done · 2 in progress\n"
        "◼ bank-p3: stop duplicate watcher reads\n"
        "◻ Slim signer feed streams\n"
        "◼ Dashboard: fix wasted Helius re-reads (keep 5 min)\n"
        "──────────────────────────────────────────\n"
        "──⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt\n")
    assert lv["verb"] == "Cutting bank-p3 duplicate reads"
    assert (lv["elapsed"], lv["tokens"], lv["thought"]) == (8, 391, 3)
    assert [t["st"] for t in lv["tasks"]] == ["in_progress", "pending", "in_progress"]
    assert (lv["done"], lv["total"]) == (0, 3)
    assert lv["step"] == "bank-p3: stop duplicate watcher reads"


def test_tasks_more_row_with_state_in_parens():
    screen = (
        "✻ Signing batch… (2m 3s · ↓ 1.2k tokens)\n"
        "  ⎿ \xa010/11 tasks done · 1 in progress\n"
        "     ◼ Batch 1 executed; #113 blocked\n"
        "     ✔ Rebase stage-2 kit\n"
        "     ✔ Rebase watcher stage-2 rules\n"
        "     ✔ Independent review of both\n"
        "     ✔ Batch 1 create Sign card\n"
        "     … +6 tasks (done)\n"
        "──────────────────────────────────────────\n"
        "❯\n"
    )
    lv = srv.parse_claude_live(screen)
    assert len(lv["tasks"]) == 5
    assert (lv["done"], lv["total"]) == (10, 11)
    mixed = screen.replace("+6 tasks (done)", "+6 tasks (4 done, 2 open)")
    lv = srv.parse_claude_live(mixed)
    assert (lv["done"], lv["total"]) == (10, 11)
