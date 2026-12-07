"""The /rewind open path must accept Claude's command popup on the caret row."""
from server import _REWIND_TYPED, read_input_box

RULE = "─" * 60


def box(row):
    return "\n".join([RULE, row, RULE])


def test_popup_description_on_caret_row_counts_as_clean():
    typed = read_input_box(box(
        "❯ /rewind                                           "
        "Restore earlier code, conversation, or both"))[1]
    assert _REWIND_TYPED.match(typed)


def test_bare_command_counts_as_clean():
    assert _REWIND_TYPED.match(read_input_box(box("❯ /rewind"))[1])


def test_draft_left_in_box_is_rejected():
    for row in ("❯ fix the bug/rewind", "❯ fix the bug /rewind", "❯ /rewindx"):
        assert not _REWIND_TYPED.match(read_input_box(box(row))[1]), row
