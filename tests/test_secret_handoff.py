"""Secrets reach a command, not the chat: `dispatch-auth run`, grant leases, sweep v3."""
import importlib.machinery
import importlib.util
import os
import plistlib
import sys
import time

import pytest

import sweep_auth as sa
import vault

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_cli():
    path = os.path.join(ROOT, "dispatch-auth")
    loader = importlib.machinery.SourceFileLoader("dispatch_auth_cli", path)
    spec = importlib.util.spec_from_loader("dispatch_auth_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cli = _load_cli()
SECRET = "tok_9f8e7d6c5b4a3210ZYX"


# ── Masker ────────────────────────────────────────────────────────────────────

def test_masker_hides_a_value_split_across_reads():
    m = cli.Masker([("API_KEY", SECRET)])
    b = SECRET.encode()
    out = m.feed(b"before " + b[:5]) + m.feed(b[5:11]) + m.feed(b[11:] + b" after") + m.flush()
    assert SECRET.encode() not in out
    assert out == b"before <concealed by dispatch-auth: API_KEY> after"


def test_masker_passes_plain_output_through_unchanged():
    m = cli.Masker([("API_KEY", SECRET)])
    out = b"".join(m.feed(c) for c in (b"hello ", b"world\n", b"x" * 100)) + m.flush()
    assert out == b"hello world\n" + b"x" * 100


def test_masker_ignores_short_values():
    m = cli.Masker([("PIN", "1234")])
    assert m.feed(b"1234") + m.flush() == b"1234"


# ── dispatch-auth run ─────────────────────────────────────────────────────────

def _fake_broker(monkeypatch, granted):
    monkeypatch.setattr(cli, "TOKEN", "pane-token")
    monkeypatch.setattr(cli, "_await",
                        lambda service, wait=True: (granted[service][0], granted[service][1])
                        if service in granted else (None, 1))


def test_run_injects_into_child_and_masks_its_output(monkeypatch, capfd):
    _fake_broker(monkeypatch, {"GITHUB_TOKEN": ("GITHUB_TOKEN", SECRET)})
    rc = cli.cmd_run(["GITHUB_TOKEN", "--", sys.executable, "-c",
                      "import os,sys; v=os.environ['GITHUB_TOKEN']; "
                      "print('len', len(v)); print(v); sys.stderr.write(v)"])
    out, err = capfd.readouterr()
    assert rc == 0
    assert f"len {len(SECRET)}" in out             # the child really had it
    assert SECRET not in out and SECRET not in err  # the chat never sees it
    assert "<concealed by dispatch-auth: GITHUB_TOKEN>" in out


def test_run_keeps_the_child_exit_status(monkeypatch, capfd):
    _fake_broker(monkeypatch, {})
    assert cli.cmd_run(["--", sys.executable, "-c", "raise SystemExit(7)"]) == 7


def test_run_resolves_env_file_references(monkeypatch, capfd, tmp_path):
    _fake_broker(monkeypatch, {"STRIPE_SECRET_KEY": ("STRIPE_SECRET_KEY", SECRET)})
    f = tmp_path / ".env.dispatch"
    f.write_text("export STRIPE_KEY=dispatch://STRIPE_SECRET_KEY\nMODE='test'\n")
    rc = cli.cmd_run(["--env-file", str(f), "--", sys.executable, "-c",
                      "import os; print(os.environ['MODE'], "
                      "os.environ['STRIPE_KEY'] == %r)" % SECRET])
    out, _ = capfd.readouterr()
    assert rc == 0 and out.strip() == "test True"


def test_run_stops_when_a_key_is_not_granted(monkeypatch, capfd):
    _fake_broker(monkeypatch, {})
    assert cli.cmd_run(["NOPE", "--", "true"]) == 1


def test_run_needs_a_separator(capfd):
    assert cli.cmd_run(["GITHUB_TOKEN", "gh"]) == 2


# ── grant leases ──────────────────────────────────────────────────────────────

@pytest.fixture
def grants(monkeypatch, tmp_path):
    monkeypatch.setattr(vault, "GRANTS_FILE", tmp_path / "grants.json")
    monkeypatch.setattr(vault, "load_vault", lambda: {
        "c1": {"provider": "github", "env_var": "GITHUB_TOKEN", "label": "GitHub",
               "last4": "abcd", "scopes": [], "expires": None}})


def test_grant_is_a_lease_by_default(grants, monkeypatch):
    monkeypatch.setattr(vault, "GRANT_TTL_DEFAULT", 3600)
    vault.add_grant("PANE", "c1")
    (g,) = vault.load_grants()["grants"].values()
    assert 3590 < g["expires"] - time.time() <= 3600


def test_expired_lease_is_not_held(grants, monkeypatch):
    monkeypatch.setattr(vault, "GRANT_TTL_DEFAULT", 3600)
    vault.add_grant("PANE", "c1", expires=time.time() - 1)
    assert vault.find_grant("PANE", "GITHUB_TOKEN") is None
    assert vault.list_grants() == []


def test_ttl_zero_means_grants_never_expire(grants, monkeypatch):
    monkeypatch.setattr(vault, "GRANT_TTL_DEFAULT", None)
    vault.add_grant("PANE", "c1")
    (g,) = vault.load_grants()["grants"].values()
    assert g["expires"] is None


# ── structured-config resolvers ───────────────────────────────────────────────

def test_resolve_toml_and_plist(tmp_path):
    t = tmp_path / "config.toml"
    t.write_text('[mcp_servers.mail.env]\nMAIL_API_TOKEN = "abc123def456"\n')
    assert vault.resolve_source({"kind": "toml", "path": str(t),
                                 "keys": ["mcp_servers", "mail", "env", "MAIL_API_TOKEN"]}) \
        == "abc123def456"
    p = tmp_path / "agent.plist"
    p.write_bytes(plistlib.dumps({"EnvironmentVariables": {"X_API_KEY": "v-123456789"}}))
    assert vault.resolve_source({"kind": "plist", "path": str(p),
                                 "keys": ["EnvironmentVariables", "X_API_KEY"]}) == "v-123456789"


# ── sweep v3 policy ───────────────────────────────────────────────────────────

KEY = "Zq8xL2mN4pR6tV9wB3cD5fG7"


@pytest.mark.parametrize("name,value", [
    ("OPENAI_API_KEY", "sk-proj-" + KEY),
    ("SOME_VAR", "sk-or-v1-" + "a1b2c3d4" * 8),       # value fingerprint alone
    ("HELIUS_API_KEY", KEY),
    ("AWS_ACCESS_KEY_ID", "AKIA" + "ABCDEFGHJK234567"),
    ("PLAID_SECRET", KEY),                             # *_SECRET a service owns
])
def test_is_api_key_accepts(name, value):
    assert sa.is_api_key(name, value)


@pytest.mark.parametrize("name,value", [
    ("DEPLOYER_PRIVATE_KEY", "0x" + "ab" * 32),        # private key by name
    ("SIGNER", "0x" + "cd" * 32),                      # …and by value
    ("TREASURY_ADDRESS", "0x" + "ef" * 20),
    ("SOLANA_KEYPAIR", "[" + ",".join(["12"] * 64) + "]"),
    ("NEXT_PUBLIC_MAPS_API_KEY", KEY),                 # shipped to browsers
    ("DATABASE_URL", "postgres://u:p@h/db"),
    ("ADMIN_PASSWORD", KEY),
    ("JWT_SECRET", KEY),
    ("CRON_SECRET", KEY),                              # app secret, no service
    ("APP_TOKEN", KEY),                                # generic name
    ("STRIPE_WEBHOOK_TOKEN", KEY),
    ("OPENAI_API_KEY", "sk-xxxxxxxxxxxxxxxxxxxxxxxx"),  # placeholder
    ("OPENAI_API_KEY", "your-api-key-here"),
    ("OPENAI_API_KEY", "${OPENAI_KEY}"),
    ("GITHUB_TOKEN", "dispatch://GITHUB_TOKEN"),
    ("DISPATCH_AGENT_TOKEN", KEY),                     # our own pane handle
    ("CLAUDE_API_KEY", KEY),                           # pruned by hand once
])
def test_is_api_key_rejects(name, value):
    assert not sa.is_api_key(name, value)


def test_env_blocks_walks_mcp_configs():
    cfg = {"mcpServers": {"mail": {"command": "x", "env": {"MAIL_API_TOKEN": "t"}}},
           "projects": {"/p": {"mcpServers": {"s": {"env": {"S_KEY": "k", "N": 3}}}}}}
    got = sorted((tuple(k), n) for k, n, _v in sa._env_blocks(cfg))
    assert got == [(("mcpServers", "mail", "env", "MAIL_API_TOKEN"), "MAIL_API_TOKEN"),
                   (("projects", "/p", "mcpServers", "s", "env", "S_KEY"), "S_KEY")]
