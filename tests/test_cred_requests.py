"""Credential requests: the agent names one key, the owner only says yes or no."""
import asyncio
import json

import pytest

import server as srv
import vault

TOKEN, UUID = "test-pane-token", "PANE-UUID"


def cred(provider, env_var, label, **kw):
    return {"provider": provider, "env_var": env_var, "label": label,
            "last4": "1234", "scopes": [], "expires": None, **kw}


class Req:
    """Stand-in for an aiohttp request, loopback by default."""

    def __init__(self, body=None, rid=None):
        self.headers, self.remote, self.query = {}, "127.0.0.1", {}
        self._body, self._state, self.match_info = body or {}, {}, {"id": rid}

    async def json(self):
        return self._body

    def __setitem__(self, key, value):
        self._state[key] = value

    def get(self, key, default=None):
        return self._state.get(key, default)


@pytest.fixture
def broker(monkeypatch, tmp_path):
    creds = {
        "cf": cred("cloudflare", "CLOUDFLARE_TOKEN", "Cloudflare"),
        "r2id": cred("cloudflare", "R2_ACCESS_KEY_ID", "Cloudflare R2"),
        "r2sec": cred("cloudflare", "R2_SECRET_ACCESS_KEY", "Cloudflare R2"),
        "maps": cred("googlemaps", "GOOGLE_MAPS_API_KEY", "Google Maps"),
        "work": cred("github", "GITHUB_TOKEN", "Work"),
        "home": cred("github", "GITHUB_TOKEN", "Home"),
        "old": cred("npm", "NPM_TOKEN", "npm", expires="2001-01-01"),
    }
    monkeypatch.setattr(vault, "GRANTS_FILE", tmp_path / "grants.json")
    monkeypatch.setattr(vault, "load_vault", lambda: creds)
    monkeypatch.setattr(vault, "secret_of", lambda c: "secret-" + c["env_var"])
    monkeypatch.setattr(srv, "PANE_TOKENS", {TOKEN: UUID})
    monkeypatch.setattr(srv.auth, "audit", lambda *a, **k: None)
    # The owner's side sits behind the passkey gate; these tests start unlocked.
    monkeypatch.setattr(srv.auth, "same_origin", lambda r: True)
    monkeypatch.setattr(srv.auth, "unlocked", lambda r: object())
    monkeypatch.setattr(srv, "note_activity", lambda *a, **k: None)
    return creds


def call(handler, body=None, rid=None):
    resp = asyncio.run(handler(Req(body, rid)))
    return resp.status, json.loads(resp.body)


def ask(service):
    return call(srv.agent_request, {"token": TOKEN, "service": service})


def fetch(service):
    return call(srv.agent_fetch, {"token": TOKEN, "service": service})


def ids(service):
    return [cid for cid, _ in vault.match_creds(service)]


@pytest.mark.parametrize("name", ["google-maps", "Google Maps", "google_maps",
                                  "GOOGLE_MAPS_API_KEY", "googlemaps"])
def test_spelling_of_a_name_does_not_matter(broker, name):
    assert ids(name) == ["maps"]


@pytest.mark.parametrize("name", ["", "--", None, "goog"])
def test_blank_or_partial_names_match_nothing(broker, name):
    assert ids(name) == []


def test_expired_credential_is_not_offered(broker):
    assert ids("npm") == []


def test_ambiguous_ask_goes_back_to_the_agent_not_the_owner(broker):
    for handler in (ask, fetch):
        status, d = handler("cloudflare-r2")
        assert status == 409
        assert d["options"] == ["R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]
        assert "secret-" not in json.dumps(d)
    assert vault.pending_requests() == []


def test_same_env_var_twice_is_the_owners_choice(broker):
    assert ask("github")[0] == 200
    assert ids("github") == ["work", "home"]


def test_approval_releases_only_the_named_key(broker):
    _, d = ask("R2_ACCESS_KEY_ID")
    reqs = call(srv.api_requests)[1]["requests"]
    assert [r["matches"] for r in reqs] == [["r2id"]]
    assert fetch("R2_ACCESS_KEY_ID")[0] == 202
    vault.add_grant(UUID, "r2id", service="R2_ACCESS_KEY_ID")
    assert fetch("R2_ACCESS_KEY_ID")[1]["secret"] == "secret-R2_ACCESS_KEY_ID"
    assert fetch("R2_SECRET_ACCESS_KEY")[0] == 202


def test_credential_picked_under_another_name_still_reaches_the_agent(broker):
    # The old loop: approved, but the names differed, so the agent asked forever.
    rid = ask("object-storage")[1]["req"]
    status, _ = call(srv.api_request_approve, {"cred_id": "cf"}, rid)
    assert status == 200
    assert fetch("object-storage")[1]["env_var"] == "CLOUDFLARE_TOKEN"


def test_grant_for_this_ask_beats_one_matching_by_name(broker):
    vault.add_grant(UUID, "work")
    vault.add_grant(UUID, "home", service="github")
    assert vault.find_grant(UUID, "github")[1]["cred_id"] == "home"


def test_grant_stays_with_its_pane(broker):
    vault.add_grant("OTHER-PANE", "maps", service="google-maps")
    assert vault.find_grant(UUID, "google-maps") is None
