"""Typing a slash command into a Claude pane: it must land alone, run once, and
never reach a dialog. Screens are shaped like Claude Code 2.1.352's."""
import asyncio

import pytest

import server as srv
from server import composer_row, typed_alone

RULE = "─" * 60
NAMED = "─" * 44 + " my probe chat ─"
FOOT = "  ⏵⏵ auto mode on (shift+tab to cycle)"


def box(row, top=RULE, more=(), below=()):
    return "\n".join(["❯ /status", "  ⎿  Settings dialog dismissed", top, row, *more,
                      RULE, *below, FOOT])


DIALOG = "\n".join(["❯ /mcp", RULE, "  MCP servers", "  ❯ ✔ carta      30 tools",
                    "    ✔ context7   2 tools", "  ↑/↓ to navigate · n to close"])


def test_popup_description_on_caret_row_counts_as_clean():
    assert typed_alone(box("❯ /rewind                                           "
                           "Restore earlier code, conversation, or both"), "/rewind")


def test_popup_below_the_box_is_not_the_box():
    assert typed_alone(box("❯\xa0/release-notes", below=[
        "  ❯ /changelog (release-notes)  View release notes"]), "/release-notes")
    assert not typed_alone(box("❯\xa0fix it /usage", below=[
        "  ❯ /usage   Show limits"]), "/usage")


def test_renamed_chat_still_has_a_box():
    assert composer_row(box("❯\xa0", top=NAMED)) == ""
    assert typed_alone(box("❯\xa0/usage", top=NAMED), "/usage")


def test_dialog_has_no_box():
    assert composer_row(DIALOG) is None


def test_draft_left_in_box_is_rejected():
    for row in ("❯ fix the bug/rewind", "❯ fix the bug /rewind", "❯ /rewindx", "❯ "):
        assert not typed_alone(box(row), "/rewind"), row


class Pane:
    """Claude's box, near enough: a draft or a ghost, ctrl-U, and Enter."""

    def __init__(self, draft="", ghost="", dialog=False, eats_first=False):
        self.lines, self.ghost, self.dialog = draft.split("\n"), ghost, dialog
        self.eats, self.killed, self.ran, self.sent = eats_first, False, [], []

    async def async_send_text(self, text):
        self.sent.append(text)
        if self.dialog:
            return
        if text == "\x15":
            self.killed = self.killed or bool(self.lines[-1])
            self.lines = self.lines[:-1] or [""]
        elif text == "\r":
            if self.eats:
                self.eats = False
            else:
                self.ran.append("\n".join(self.lines))
                self.lines, self.dialog = [""], True
        else:
            self.lines[-1] += text

    def screen(self):
        if self.dialog:
            return DIALOG
        rows = self.lines if self.lines != [""] else [self.ghost]
        return (box("❯\xa0" + rows[0], more=["  " + r for r in rows[1:]])
                + ("\n   ctrl+y to paste deleted text" if self.killed else ""))


@pytest.fixture
def run(monkeypatch):
    async def no_wait(_):
        pass

    async def pane_text(s):
        return s.screen()
    monkeypatch.setattr(srv.asyncio, "sleep", no_wait)
    monkeypatch.setattr(srv, "pane_text", pane_text)
    return lambda pane, cmd: asyncio.run(srv.run_claude_command(pane, cmd))


def test_one_enter_so_the_dialog_is_left_alone(run):
    pane = Pane()
    assert run(pane, "/mcp") == ("", None)
    assert pane.sent == ["/mcp", "\r"]


def test_second_enter_only_when_the_popup_ate_the_first(run):
    pane = Pane(eats_first=True)
    assert run(pane, "/usage") == ("", None)
    assert pane.ran == ["/usage"] and pane.sent.count("\r") == 2


def test_draft_is_cleared_and_handed_back(run):
    pane = Pane(draft="fix the bug")
    assert run(pane, "/usage") == ("fix the bug", None)
    assert pane.ran == ["/usage"]


def test_long_draft_is_cleared_whole(run):
    pane = Pane(draft="one\ntwo\nthree\nfour\nfive")
    draft, error = run(pane, "/usage")
    assert error is None and draft.split() == ["one", "two", "three", "four", "five"]
    assert pane.ran == ["/usage"]


def test_ghost_suggestion_is_not_a_draft(run):
    pane = Pane(ghost="run the tests")
    assert run(pane, "/usage") == ("", None)
    assert pane.ran == ["/usage"]


def test_nothing_is_typed_into_a_dialog(run):
    pane = Pane(dialog=True)
    draft, error = run(pane, "/clear")
    assert draft == "" and "esc" in error and pane.sent == []


@pytest.mark.parametrize("foot", ["Enter to continue · Esc to cancel",
                                  "↑/↓ to navigate · enter to continue · n to cancel"])
def test_rewind_picker_is_read_whatever_the_case_of_its_footer(foot):
    frame = srv.detect_rewind("\n".join([
        RULE, "  Rewind", "",
        "  Restore the code and/or conversation to the point before…", "",
        "    /clear", "    No code changes", "",
        "    Write the numbers 1 to 150", "    No code changes", "",
        "  ❯ (current)", "", "  " + foot]))
    assert [i["label"] for i in frame["items"]] == [
        "/clear", "Write the numbers 1 to 150", "(current)"]
