import json
import subprocess

import server as srv


def _reset_cache(monkeypatch):
    monkeypatch.setattr(srv, "_claude_accounts_cache", {"at": 0, "data": []})


def test_whitelist_drops_unknown_fields(monkeypatch):
    _reset_cache(monkeypatch)
    raw = {
        "accounts": [{
            "number": 1, "email": "a@example.com", "active": True,
            "usageStatus": "ok", "secretToken": "sekrit",
            "credentials": {"token": "nope"},
            "plan": {"label": "Max 5x", "expired": False},
            "loginExpiresAt": "2027-01-04T01:02:23Z",
            "usage": {"fiveHour": {"pct": 3.0, "resetsAt": "2026-12-07T01:19:59+00:00"},
                       "sevenDay": {"pct": 0.0, "resetsAt": "2026-12-14T00:00:00+00:00"}},
        }]
    }
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=json.dumps(raw)))
    monkeypatch.setattr(srv.shutil, "which", lambda name: "/usr/bin/cswap")

    out = srv._claude_accounts()
    assert len(out) == 1
    acc = out[0]
    assert acc["email"] == "a@example.com"
    assert acc["active"] is True
    assert acc["plan"] == "Max 5x"
    assert "secretToken" not in acc and "credentials" not in acc
    assert set(acc) == {"number", "email", "active", "usage_status", "plan",
                         "login_expires_at", "five_hour", "seven_day"}
    assert acc["five_hour"]["used_percentage"] == 3.0
    assert isinstance(acc["five_hour"]["resets_at"], float)


def test_null_pct(monkeypatch):
    _reset_cache(monkeypatch)
    raw = {"accounts": [{
        "number": 2, "email": "b@example.com", "active": False,
        "usageStatus": "ok", "plan": {"label": "Max"},
        "usage": {"fiveHour": {"pct": None, "resetsAt": None}},
    }]}
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=json.dumps(raw)))
    monkeypatch.setattr(srv.shutil, "which", lambda name: "/usr/bin/cswap")

    out = srv._claude_accounts()
    assert out[0]["five_hour"] == {"used_percentage": None, "resets_at": None}
    assert out[0]["seven_day"] == {"used_percentage": None, "resets_at": None}


def test_missing_cswap_returns_empty(monkeypatch, tmp_path):
    _reset_cache(monkeypatch)
    monkeypatch.setattr(srv.shutil, "which", lambda name: None)
    monkeypatch.setattr(srv.os.path, "isfile", lambda p: False)
    assert srv._claude_accounts() == []


def test_iso_to_epoch(monkeypatch):
    _reset_cache(monkeypatch)
    raw = {"accounts": [{
        "number": 1, "email": "a@example.com", "active": True,
        "usageStatus": "ok", "plan": {"label": "Max"},
        "loginExpiresAt": "2027-01-04T01:02:23Z",
        "usage": {},
    }]}
    monkeypatch.setattr(subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=json.dumps(raw)))
    monkeypatch.setattr(srv.shutil, "which", lambda name: "/usr/bin/cswap")

    out = srv._claude_accounts()
    import datetime
    expected = datetime.datetime.fromisoformat(
        "2027-01-04T01:02:23+00:00").timestamp()
    assert out[0]["login_expires_at"] == expected
