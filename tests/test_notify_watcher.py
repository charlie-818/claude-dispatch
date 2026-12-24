import asyncio

import pytest

import server as srv

UUID = "PANE-UUID"


def row(state="idle", bg=0, prompt=None, name="Test Session", subs=None):
    return {"uuid": UUID, "state": state, "bg": bg, "prompt": prompt, "name": name,
            "subs": subs or []}


@pytest.fixture(autouse=True)
def clean_state(monkeypatch, tmp_path):
    srv._notify_state.clear()
    pushes = []

    async def fake_push(payload):
        pushes.append(payload)

    # the notifier hands off to _push_attention, which fetches the brief in a
    # background task — record the decision synchronously instead
    def fake_attention(uuid, name, tag, question=None):
        pushes.append({"title": f"{name} needs you", "tag": tag,
                       "body": question or "", "uuid": uuid})

    monkeypatch.setattr(srv, "_push_all", fake_push)
    monkeypatch.setattr(srv, "_push_attention", fake_attention)
    monkeypatch.setattr(srv, "_NOTIFY_LOG", tmp_path / "notify.log")
    return pushes


def tick(r, now):
    asyncio.run(srv._notify_eval(UUID, r, now))


# ── seeding ──────────────────────────────────────────────────────────────────

def test_first_sighting_never_fires(clean_state):
    tick(row(state="working"), 1000.0)
    assert clean_state == []
    assert UUID in srv._notify_state


# ── plain working -> idle, no background work ───────────────────────────────

def test_fires_done_after_confirmed_idle_with_no_bg(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)             # confirm "working"
    now += 1
    tick(row(state="idle", bg=0), now)           # raw flips, clock restarts
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0), now)           # confirmed idle -> fires
    assert len(clean_state) == 1
    assert clean_state[0]["title"] == "Test Session needs you"


def test_does_not_fire_before_confirm_window(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0), now)
    now += 1                                     # well under _CONFIRM_SECS
    tick(row(state="idle", bg=0), now)
    assert clean_state == []


def test_never_fires_on_idle_with_no_prior_working(clean_state):
    now = 1000.0
    tick(row(state="idle"), now)                  # seed
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle"), now)                  # confirmed==raw already, no edge
    assert clean_state == []


# ── the bug this session fixed: bg agent spawn shouldn't chime ─────────────

def test_holds_done_while_background_agent_is_alive(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    # Main pane hands control back right after spawning a background agent —
    # bg=1 means that agent is still running.
    tick(row(state="idle", bg=1), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=1), now)
    assert clean_state == [], "must not chime while a spawned agent is still running"
    assert srv._notify_state[UUID]["bg_wait"] is True


def test_releases_held_done_once_background_agent_returns(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=1), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=1), now)            # held
    assert clean_state == []
    now += 1
    tick(row(state="idle", bg=0), now)            # agent finished
    assert len(clean_state) == 1
    assert clean_state[0]["title"] == "Test Session needs you"


def test_holds_done_while_a_spawned_subagent_is_alive(clean_state):
    """A spawned Agent/Task subagent never touches the "bg" shell counter —
    it only shows up in "subs". This is the exact miss that let the chime
    fire right after Agent-tool spawns before this fix."""
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0, subs=["scout"]), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0, subs=["scout"]), now)
    assert clean_state == [], "must not chime while a spawned subagent is still alive"
    assert srv._notify_state[UUID]["bg_wait"] is True

    now += 1
    tick(row(state="idle", bg=0, subs=[]), now)   # subagent returned
    assert len(clean_state) == 1
    assert clean_state[0]["title"] == "Test Session needs you"


def test_new_work_while_bg_wait_held_clears_the_hold(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=1), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=1), now)            # held, bg_wait=True
    assert srv._notify_state[UUID]["bg_wait"] is True
    now += 1
    tick(row(state="working", bg=1), now)          # user sends another prompt
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working", bg=1), now)
    assert srv._notify_state[UUID]["bg_wait"] is False
    assert clean_state == [], "no stale chime should fire for the old work cycle"


# ── one chime per work cycle / cooldown ─────────────────────────────────────

def test_does_not_refire_done_without_a_new_working_cycle(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0), now)
    assert len(clean_state) == 1
    # stays idle for a long time — must not chime again
    now += 500
    tick(row(state="idle", bg=0), now)
    assert len(clean_state) == 1


def test_rearms_after_a_fresh_working_cycle(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0), now)
    assert len(clean_state) == 1

    # cooldown must clear before the next legitimate "done"
    now += srv._DONE_COOLDOWN + 1
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0), now)
    assert len(clean_state) == 2


def test_cooldown_blocks_a_second_fire_inside_the_window(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0), now)
    assert len(clean_state) == 1

    # flap back to working and idle again inside the cooldown window
    now += 1
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0), now)
    assert len(clean_state) == 1, "cooldown should still be active"


# ── flapping raw state doesn't fire ──────────────────────────────────────────

def test_flapping_idle_working_never_confirms(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    for _ in range(10):
        now += 1
        tick(row(state="idle", bg=0), now)
        now += 1
        tick(row(state="working"), now)
    assert clean_state == []


# ── needs-input prompts ──────────────────────────────────────────────────────

def test_fires_needs_you_after_confirmed_prompt(clean_state):
    now = 1000.0
    tick(row(state="idle", prompt=None), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt={"question": "proceed?"}), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt={"question": "proceed?"}), now)
    assert len(clean_state) == 1
    assert clean_state[0]["title"] == "Test Session needs you"
    assert clean_state[0]["body"] == "proceed?"


def test_prompt_does_not_refire_while_still_blocking(clean_state):
    now = 1000.0
    tick(row(state="idle", prompt=None), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt={"question": "proceed?"}), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt={"question": "proceed?"}), now)
    assert len(clean_state) == 1
    now += 50
    tick(row(state="idle", prompt={"question": "proceed?"}), now)
    assert len(clean_state) == 1


def test_prompt_rearms_after_clearing(clean_state):
    now = 1000.0
    tick(row(state="idle", prompt=None), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt={"question": "proceed?"}), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt={"question": "proceed?"}), now)
    assert len(clean_state) == 1

    now += 1
    tick(row(state="idle", prompt=None), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt=None), now)       # confirmed clear

    now += 1
    tick(row(state="idle", prompt={"question": "again?"}), now)
    now += srv._PROMPT_CONFIRM + 1
    tick(row(state="idle", prompt={"question": "again?"}), now)
    assert len(clean_state) == 2


# ── logging correlates chime decisions to the session ───────────────────────

def test_fire_is_logged_with_uuid_and_reason(clean_state, tmp_path):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=0), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=0), now)

    text = srv._NOTIFY_LOG.read_text()
    assert "FIRE" in text
    assert f"uuid={UUID}" in text
    assert "reason=idle_clean" in text


def test_hold_and_release_are_logged(clean_state):
    now = 1000.0
    tick(row(state="working"), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="working"), now)
    now += 1
    tick(row(state="idle", bg=1), now)
    now += srv._CONFIRM_SECS + 1
    tick(row(state="idle", bg=1), now)
    now += 1
    tick(row(state="idle", bg=0), now)

    text = srv._NOTIFY_LOG.read_text()
    assert "HOLD" in text and "reason=bg_running" in text
    assert "FIRE" in text and "reason=bg_released" in text


# ── drop-grace sweep (watcher-level, not per-row) ───────────────────────────

def test_watcher_drops_stale_uuid_after_grace_but_not_before():
    srv._notify_state.clear()
    now = 1000.0
    srv._notify_state[UUID] = srv._new_track(now, "idle", False)
    srv._notify_state[UUID]["seen"] = now

    later = now + srv._DROP_GRACE - 1
    live = set()
    stale = [u for u, t in srv._notify_state.items()
             if u not in live and later - t["seen"] > srv._DROP_GRACE]
    assert stale == []

    later = now + srv._DROP_GRACE + 1
    stale = [u for u, t in srv._notify_state.items()
             if u not in live and later - t["seen"] > srv._DROP_GRACE]
    assert stale == [UUID]
