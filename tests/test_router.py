import router as R

# fresh tracks start with last_fire=0.0; use a realistic epoch-scale base so
# now - last_fire is never accidentally inside COOLDOWN in these tests.
NOW0 = 1_000_000.0


def make_row(model="Claude Sonnet 5", effort="low", state="idle", prompt=None,
             prompts=0, ctx=0, work_since=None, provider="claude", sid="s1",
             name="Test"):
    return {
        "state": state, "prompt": prompt, "prompts": prompts, "ctx": ctx,
        "model": model, "effort": effort, "work_since": work_since,
        "provider": provider, "sid": sid, "name": name,
    }


def base_sig(**over):
    sig = {
        "win": [], "errs": 0, "rep_sig": None, "rep_n": 0, "recovered": False,
        "subfail": 0, "bgfail": 0, "apierr_age": None, "ctx": 0, "work_secs": 0,
    }
    sig.update(over)
    return sig


# ── next_rung ────────────────────────────────────────────────────────────────

def test_next_rung_ladder_progression():
    assert R.next_rung(("opus", "low")) == ("opus", "medium")
    assert R.next_rung(("opus", "medium")) == ("opus", "high")
    assert R.next_rung(("opus", "high")) is None


def test_next_rung_off_ladder_tiers():
    assert R.next_rung(("opus", "xhigh")) is None
    assert R.next_rung(("sonnet", "low")) == ("opus", "low")
    assert R.next_rung(("sonnet", "xhigh")) == ("opus", "low")


# ── tier_of ──────────────────────────────────────────────────────────────────

def test_tier_of_detects_opus_and_sonnet_case_insensitively():
    assert R.tier_of(make_row(model="Claude Opus 5.5", effort="high")) == ("opus", "high")
    assert R.tier_of(make_row(model="claude SONNET 5", effort="medium")) == ("sonnet", "medium")


def test_tier_of_unknown_model_is_none():
    assert R.tier_of(make_row(model="Claude Fable 5.1", effort="low")) is None
    assert R.tier_of(make_row(model="", effort="low")) is None


def test_tier_of_unknown_effort_is_none():
    assert R.tier_of(make_row(model="Claude Sonnet 5", effort="extreme")) is None
    assert R.tier_of(make_row(model="Claude Sonnet 5", effort="")) is None


# ── stuck ────────────────────────────────────────────────────────────────────

def test_stuck_thrash():
    assert R.stuck(base_sig(rep_n=3)) == "thrash"


def test_stuck_err_burst():
    assert R.stuck(base_sig(errs=5)) == "err_burst"


def test_stuck_subagent_fail():
    assert R.stuck(base_sig(subfail=2)) == "subagent_fail"


def test_stuck_none_when_nothing_tripped():
    assert R.stuck(base_sig()) is None


def test_stuck_recovered_overrides_everything():
    assert R.stuck(base_sig(rep_n=10, errs=10, subfail=10, recovered=True)) is None


# ── decide: debounce / firing ───────────────────────────────────────────────

def test_decide_confirm_debounce_requires_persistence():
    row = make_row()
    t = R.new_track(0.0, row)
    sig = base_sig(errs=5)

    events = R.decide(t, sig, row, NOW0, "log")
    assert events == []
    assert t["cand"] == "err_burst"
    assert t["episode"] is False

    # still within CONFIRM window
    events = R.decide(t, sig, row, NOW0 + R.CONFIRM - 1, "log")
    assert events == []
    assert t["episode"] is False

    # confirm window elapsed
    events = R.decide(t, sig, row, NOW0 + R.CONFIRM + 1, "log")
    kinds = [e for e, _ in events]
    assert "EPISODE" in kinds
    assert "WOULD" in kinds


def test_decide_fires_once_per_prompt():
    row = make_row(prompts=1)
    t = R.new_track(0.0, row)
    sig = base_sig(errs=5)

    now = NOW0
    R.decide(t, sig, row, now, "log")
    now += R.CONFIRM + 1
    events = R.decide(t, sig, row, now, "log")
    assert any(e == "WOULD" for e, _ in events)
    assert t["armed"] is False

    # same prompt count, same tick again — no refire
    now += 1
    events = R.decide(t, sig, row, now, "log")
    assert events == []

    # a new prompt rearms (advance past COOLDOWN too, so that veto is isolated
    # from this test's concern: re-arming on a fresh prompt)
    row2 = make_row(prompts=2)
    now += R.COOLDOWN + 1
    events = R.decide(t, sig, row2, now, "log")
    assert any(e == "WOULD" for e, _ in events)


# ── vetoes ───────────────────────────────────────────────────────────────────

def _confirmed_track(row, now=NOW0):
    t = R.new_track(now, row)
    sig = base_sig(errs=5)
    R.decide(t, sig, row, now + 1, "log")
    events = R.decide(t, sig, row, now + 1 + R.CONFIRM + 1, "log")
    return t, sig, events


def test_veto_not_claude():
    row = make_row(provider="codex")
    t, sig, events = _confirmed_track(row)
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "not_claude"
    assert "WOULD" not in kinds


def test_veto_tier_unknown():
    row = make_row(model="Claude Fable")
    t, sig, events = _confirmed_track(row)
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "tier_unknown"
    assert "WOULD" not in kinds


def test_veto_needs_input():
    row = make_row(prompt="pick one")
    t, sig, events = _confirmed_track(row)
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "needs_input"
    assert "WOULD" not in kinds


def test_veto_api_error():
    row = make_row()
    t = R.new_track(0.0, row)
    sig = base_sig(errs=5, apierr_age=10.0)
    R.decide(t, sig, row, 1.0, "log")
    events = R.decide(t, sig, row, 1.0 + R.CONFIRM + 1, "log")
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "api_error"


def test_veto_ctx_high():
    row = make_row(ctx=90)
    t = R.new_track(0.0, row)
    sig = base_sig(errs=5, ctx=90)
    R.decide(t, sig, row, 1.0, "log")
    events = R.decide(t, sig, row, 1.0 + R.CONFIRM + 1, "log")
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "ctx_high"


def test_veto_at_ceiling():
    row = make_row(model="Claude Opus 5.5", effort="high")
    t, sig, events = _confirmed_track(row)
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "at_ceiling"


def test_veto_opted_out():
    row = make_row()
    t = R.new_track(0.0, row)
    sig = base_sig(errs=5)
    R.decide(t, sig, row, 1.0, "log")
    events = R.decide(t, sig, row, 1.0 + R.CONFIRM + 1, "log", opted_out=True)
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "opted_out"


def test_veto_manual_lock():
    row = make_row()
    t = R.new_track(0.0, row)
    t["manual_until"] = 10_000.0
    sig = base_sig(errs=5)
    R.decide(t, sig, row, 1.0, "log")
    events = R.decide(t, sig, row, 1.0 + R.CONFIRM + 1, "log")
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "manual_lock"


def test_veto_cooldown():
    row = make_row()
    t = R.new_track(0.0, row)
    t["last_fire"] = 1.0
    sig = base_sig(errs=5)
    R.decide(t, sig, row, 1.0, "log")
    events = R.decide(t, sig, row, 1.0 + R.CONFIRM + 1, "log")
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "cooldown"


def test_veto_auto_cap():
    row = make_row()
    t = R.new_track(0.0, row)
    t["auto_n"] = R.AUTO_CAP
    sig = base_sig(errs=5)
    R.decide(t, sig, row, NOW0, "auto")
    events = R.decide(t, sig, row, NOW0 + R.CONFIRM + 1, "auto")
    kinds = {e: extra for e, extra in events}
    assert kinds["VETO"]["reason"] == "auto_cap"


def test_veto_not_repeated_same_reason():
    row = make_row(provider="codex", prompts=1)
    t = R.new_track(0.0, row)
    sig = base_sig(errs=5)
    R.decide(t, sig, row, 1.0, "log")
    events = R.decide(t, sig, row, 1.0 + R.CONFIRM + 1, "log")
    assert sum(1 for e, _ in events if e == "VETO") == 1
    # armed stays True since we never fired (vetoed), but re-arm by bumping prompts
    # a repeat tick with the same unresolved veto should not emit VETO again
    events2 = R.decide(t, sig, row, 1.0 + R.CONFIRM + 2, "log")
    assert all(e != "VETO" for e, _ in events2)


# ── MANUAL vs APPLIED ───────────────────────────────────────────────────────

def test_applied_when_tier_matches_pending_target():
    row = make_row(model="Claude Sonnet 5", effort="low")
    t = R.new_track(0.0, row)
    t["pending"] = {"target": ("sonnet", "medium"), "ts": 0.0}
    row2 = make_row(model="Claude Sonnet 5", effort="medium")
    events = R.decide(t, base_sig(), row2, 1.0, "log")
    kinds = [e for e, _ in events]
    assert "APPLIED" in kinds
    assert "MANUAL" not in kinds
    assert t["pending"] is None
    assert t["tier"] == ("sonnet", "medium")


def test_manual_when_tier_changes_without_matching_pending():
    row = make_row(model="Claude Sonnet 5", effort="low")
    t = R.new_track(0.0, row)
    row2 = make_row(model="Claude Opus 5.5", effort="high")
    events = R.decide(t, base_sig(), row2, 1.0, "log")
    kinds = [e for e, _ in events]
    assert "MANUAL" in kinds
    assert t["manual_until"] == 1.0 + R.MANUAL_LOCK
    assert t["tier"] == ("opus", "high")


# ── AUTO_LOST ────────────────────────────────────────────────────────────────

def test_auto_lost_after_pending_ttl():
    row = make_row()
    t = R.new_track(0.0, row)
    t["pending"] = {"target": ("sonnet", "medium"), "ts": 0.0}
    events = R.decide(t, base_sig(), row, R.PENDING_TTL + 1, "log")
    kinds = [e for e, _ in events]
    assert "AUTO_LOST" in kinds
    assert t["pending"] is None


# ── sid reset ────────────────────────────────────────────────────────────────

def test_sid_change_resets_auto_n_and_armed():
    row = make_row(sid="s1")
    t = R.new_track(0.0, row)
    t["auto_n"] = R.AUTO_CAP
    t["armed"] = False
    row2 = make_row(sid="s2")
    R.decide(t, base_sig(), row2, 1.0, "log")
    assert t["auto_n"] == 0
    assert t["armed"] is True
    assert t["sid"] == "s2"


# ── auto cap blocks second AUTO within a sid ────────────────────────────────

def test_auto_cap_blocks_second_auto_fire():
    row = make_row()
    t = R.new_track(0.0, row)
    sig = base_sig(errs=5)

    # first AUTO fires
    R.decide(t, sig, row, NOW0, "auto")
    events = R.decide(t, sig, row, NOW0 + R.CONFIRM + 1, "auto")
    assert any(e == "AUTO" for e, _ in events)
    assert t["auto_n"] == 1

    # isolate the auto_cap veto without waiting out COOLDOWN: bump auto_n to
    # the cap, clear cooldown/manual_lock state and re-arm via a new prompt.
    t["auto_n"] = R.AUTO_CAP
    t["last_fire"] = NOW0 - R.COOLDOWN - 1
    t["manual_until"] = 0.0
    t["armed"] = True
    t["vetoed"] = None
    row2 = make_row(prompts=1)
    events2 = R.decide(t, sig, row2, NOW0 + R.CONFIRM + 2, "auto")
    kinds = {e: extra for e, extra in events2}
    assert kinds.get("VETO", {}).get("reason") == "auto_cap"
    assert "AUTO" not in kinds


def test_undated_failed_note_is_ignored_not_a_crash():
    import router
    notes = {"a": {"status": "failed", "ts": None, "tokens": 5, "tools": 1},
             "b": {"status": "failed", "ts": 990.0, "tokens": 5, "tools": 1}}
    sig = router.signals([], 0.0, notes, {}, 1000.0)
    assert sig["subfail"] == 1 and sig["bgfail"] == 0
