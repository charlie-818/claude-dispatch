"""The recorder behind the settings charts, and the memory split they draw."""
import json
import types

import server as srv
import systrend

NOW = 1_797_700_020          # on a minute


def test_minutes_are_averaged_and_gaps_stay_gaps(tmp_path):
    t = systrend.Trend(str(tmp_path / "t.json"))
    t.add(NOW - 180, cpu=10)
    t.add(NOW - 170, cpu=30, temp=None)
    t.add(NOW, cpu=80, bat=50)
    w = t.window(3600, 60, NOW)
    assert len(w["cpu"]) == 60
    assert w["cpu"][-4:] == [20.0, None, None, 80.0]
    assert w["start"] + 59 * 60 == NOW
    assert w["cpu_stats"] == {"min": 20.0, "max": 80.0, "avg": 50.0}
    assert w["temp"] == [None] * 60 and "temp_stats" not in w


def test_zero_is_a_reading():
    t = systrend.Trend("/nonexistent/x")
    t.add(NOW, cpu=0, charging=False)
    w = t.window(3600, 60, NOW)
    assert w["cpu"][-1] == 0 and w["charging"][-1] == 0


def test_day_points_keep_the_peak_minute():
    t = systrend.Trend("/nonexistent/x")
    base = NOW // 900 * 900
    for i in range(15):
        t.add(base + i * 60, cpu=100 if i == 3 else 0)
    w = t.window(86400, 900, base + 899)
    assert len(w["cpu"]) == 96 and w["cpu"][-1] == 6.7
    assert w["cpu_stats"]["max"] == 100


def test_survives_a_restart_and_forgets_old_minutes(tmp_path):
    p = str(tmp_path / "sub" / "t.json")
    t = systrend.Trend(p)
    t.add(NOW - 90000, cpu=1)
    t.add(NOW, cpu=42)
    assert len(t.minutes) == 1
    t.save()
    assert systrend.Trend(p).load(NOW).window(3600, 60, NOW)["cpu"][-1] == 42
    assert systrend.Trend(p).load(NOW + 90000).minutes == {}


def test_a_damaged_file_starts_empty(tmp_path):
    p = tmp_path / "t.json"
    for bad in ("{", "[]", json.dumps({"1": {"cpu": 3}}), json.dumps({"x": {}})):
        p.write_text(bad)
        assert systrend.Trend(str(p)).load().minutes == {}


def test_memory_parts_add_up(monkeypatch):
    vm = """Mach Virtual Memory Statistics: (page size of 1000 bytes)
Pages free: 10.
Pages active: 400.
Pages wired down: 200.
Pages purgeable: 20.
Anonymous pages: 520.
Pages occupied by compressor: 100.
"""
    monkeypatch.setattr(srv.subprocess, "run", lambda cmd, **k: types.SimpleNamespace(
        stdout="1000000\n" if cmd[0] == "sysctl" else vm))
    assert srv._sysinfo_memory() == {"total": 1_000_000, "used": 800_000, "apps": 500_000,
                                     "wired": 200_000, "compressed": 100_000}
