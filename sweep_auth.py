#!/usr/bin/env python3
"""Border sweep v3 — find every API key on this Mac that the vault lacks.

The old version walked a fixed list of ~27 CLIs. That misses everything that
isn't a CLI login — Resend, SendGrid, OpenAI, a raw DB URL in a project `.env`,
any `*_API_KEY`. This version is a *finder*: it enumerates every place a secret
can hide on this Mac, then identifies each one two ways —

  1. by VALUE fingerprint  (`re_…` = Resend, `sk-ant-…` = Anthropic, `xoxb-…` = Slack)
  2. by NAME               (`RESEND_API_KEY`, `*_TOKEN`, `*_API_KEY`)

Anything it can name → registered as a live reference (pointer only, never the
value). Anything secret-shaped but unrecognised → listed as UNKNOWN so you can
label it. New providers get a real logo automatically (vault registry carries
each one's domain; the UI paints the favicon).

v3 widens where it looks and narrows what it keeps:

  * Where: live env, shell profiles, every .env/.envrc/.dev.vars under $HOME (not
    just two levels down), MCP server `env` blocks (Claude Code, Claude Desktop,
    Cursor, Codex, Gemini, VS Code, opencode, any project .mcp.json), LaunchAgent
    EnvironmentVariables, and the CLI logins.
  * What: API keys and tokens only. The value rules follow gitleaks and
    trufflehog. The buckets prune_vault.py removed stay out: wallet and private
    keys, passwords, app/session secrets, public client vars, database URLs and
    same-value duplicates under another name.
  * Already included = same env var name, or same value under any name.

Dry run by default; `--apply` registers. Files become live references (a pointer,
resolved at grant time); a value seen only in this process's environment is
stored encrypted, since the LaunchAgent daemon never sees an interactive shell.

    cd ~/claude-dispatch && .venv/bin/python3 sweep_auth.py [--apply]

No secret VALUE is ever printed: only names, lengths and file paths. Not even
the last 4, since this output often lands in an AI chat.
"""
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import vault

HOME = Path.home()


def sh(argv, timeout=8):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:
        return 127, "", f"{type(e).__name__}: {e}"


def have(cmd):
    return shutil.which(cmd) is not None


def mask(v):
    v = v or ""
    return f"len {len(v)}, …{v[-4:]}" if len(v) >= 4 else f"len {len(v)}"


# ── VALUE fingerprints — how a secret's own text identifies its issuer ────────
# (provider, compiled regex). Matched against values; values never printed.
SIGS = [
    ("resend",      r"^re_[A-Za-z0-9]{16,}$"),
    ("anthropic",   r"^sk-ant-[A-Za-z0-9_\-]{20,}$"),
    ("openrouter",  r"^sk-or-v1-[a-f0-9]{64}$"),
    ("openai",      r"^sk-(proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}$"),
    ("github",      r"^gh[pousr]_[A-Za-z0-9]{20,}$"),
    ("github",      r"^github_pat_[A-Za-z0-9_]{50,}$"),
    ("gitlab",      r"^glpat-[A-Za-z0-9_\-]{20,}$"),
    ("xai",         r"^xai-[A-Za-z0-9]{40,}$"),
    ("digitalocean", r"^do[opr]_v1_[a-f0-9]{64}$"),
    ("npm",         r"^npm_[A-Za-z0-9]{36}$"),
    ("pulumi",      r"^pul-[a-f0-9]{40}$"),
    ("sentry",      r"^sntr[ysu]_[A-Za-z0-9_=+/\-]{20,}$"),
    ("databricks",  r"^dapi[a-f0-9]{32}(-\d)?$"),
    ("shopify",     r"^shp(at|ca|pa|ss)_[a-fA-F0-9]{32}$"),
    ("mailgun",     r"^key-[a-f0-9]{32}$"),
    ("supabase",    r"^(sbp_[a-f0-9]{40}|sb_secret_[A-Za-z0-9_\-]{20,})$"),
    ("neon",        r"^napi_[a-z0-9]{60,}$"),
    ("figma",       r"^figd_[A-Za-z0-9_\-]{30,}$"),
    ("airtable",    r"^pat[A-Za-z0-9]{14}\.[a-f0-9]{64}$"),
    ("postman",     r"^PMAK-[a-f0-9]{24}-[a-f0-9]{34}$"),
    ("grafana",     r"^gl(sa|c)_[A-Za-z0-9_=+/\-]{30,}$"),
    ("tailscale",   r"^tskey-[a-z]+-[A-Za-z0-9\-]{20,}$"),
    ("pinecone",    r"^pcsk_[A-Za-z0-9_]{40,}$"),
    ("langsmith",   r"^lsv2_(pt|sk)_[a-f0-9]{32}_[a-f0-9]{10}$"),
    ("tavily",      r"^tvly-[A-Za-z0-9\-]{20,}$"),
    ("firecrawl",   r"^fc-[a-f0-9]{32}$"),
    ("cerebras",    r"^csk-[a-z0-9]{40,}$"),
    ("fireworks",   r"^fw_[A-Za-z0-9]{20,}$"),
    ("mapbox",      r"^sk\.eyJ[A-Za-z0-9_\-\.]{50,}$"),
    ("telegram",    r"^\d{8,10}:AA[A-Za-z0-9_\-]{33}$"),
    ("stripe",      r"^(sk|rk|pk)_(live|test)_[A-Za-z0-9]{16,}$"),
    ("sendgrid",    r"^SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}$"),
    ("slack",       r"^xox[baprs]-[A-Za-z0-9\-]{10,}$"),
    ("google",      r"^AIza[A-Za-z0-9_\-]{30,}$"),
    ("aws",         r"^(AKIA|ASIA)[A-Z0-9]{16}$"),
    ("linear",      r"^lin_api_[A-Za-z0-9]{20,}$"),
    ("notion",      r"^(secret_|ntn_)[A-Za-z0-9]{20,}$"),
    ("huggingface", r"^hf_[A-Za-z0-9]{20,}$"),
    ("fly",         r"^(FlyV1|fo1_)[A-Za-z0-9_\-\.]{10,}$"),
    ("planetscale", r"^pscale_tkn_[A-Za-z0-9_\-]{20,}$"),
    ("groq",        r"^gsk_[A-Za-z0-9]{20,}$"),
    ("perplexity",  r"^pplx-[A-Za-z0-9]{20,}$"),
    ("elevenlabs",  r"^sk_[a-f0-9]{40,}$"),
    ("replicate",   r"^r8_[A-Za-z0-9]{20,}$"),
    ("posthog",     r"^ph[cx]_[A-Za-z0-9]{20,}$"),
    ("twilio",      r"^SK[0-9a-f]{32}$"),
    ("ngrok",       r"^[0-9][A-Za-z0-9]{20,}_[A-Za-z0-9]{20,}$"),
    ("doppler",     r"^dp\.pt\.[A-Za-z0-9]{20,}$"),
]
SIGS = [(p, re.compile(rx)) for p, rx in SIGS]

# env-var name → provider (built from the vault registry, so it tracks _EXTRA).
ENV2PROV = {}
for _prov, _meta in vault.PROVIDERS.items():
    ev = _meta.get("env_var")
    if ev:
        ENV2PROV.setdefault(ev, _prov)

# loose NAME hints — when the exact env var differs but the word is in there.
NAME_HINTS = [(re.compile(r, re.I), p) for r, p in [
    (r"resend", "resend"), (r"sendgrid|SG_", "sendgrid"), (r"postmark", "postmark"),
    (r"perplexity|pplx", "perplexity"), (r"mistral", "mistral"), (r"cohere", "cohere"),
    (r"elevenlabs|eleven_labs", "elevenlabs"), (r"replicate", "replicate"),
    (r"mailgun", "mailgun"), (r"loops", "loops"), (r"twilio", "twilio"),
    (r"openai", "openai"), (r"anthropic|claude", "anthropic"), (r"groq", "groq"),
    (r"stripe", "stripe"), (r"slack", "slack"), (r"linear", "linear"),
    (r"notion", "notion"), (r"cloudflare|^CF_", "cloudflare"), (r"fly[_-]?io|^FLY_", "fly"),
    (r"heroku", "heroku"), (r"digitalocean|^DO_", "digitalocean"), (r"vercel", "vercel"),
    (r"netlify", "netlify"), (r"railway", "railway"), (r"supabase", "supabase"),
    (r"github|^GH_", "github"), (r"gitlab", "gitlab"), (r"sentry", "sentry"),
    (r"ngrok", "ngrok"), (r"neon", "neon"), (r"planetscale|pscale", "planetscale"),
    (r"turso", "turso"), (r"upstash", "upstash"), (r"huggingface|^HF_", "huggingface"),
    (r"datadog|^DD_", "datadog"), (r"mongodb|mongo_atlas", "mongodb"),
    (r"posthog", "posthog"), (r"expo|^EAS_", "expo"), (r"firebase", "firebase"),
    (r"circleci", "circleci"), (r"npm", "npm"),
    (r"pulumi", "pulumi"), (r"databricks", "databricks"), (r"shopify", "shopify"),
    (r"figma", "figma"), (r"airtable", "airtable"), (r"postman", "postman"),
    (r"grafana", "grafana"), (r"tailscale|^TS_AUTHKEY", "tailscale"),
    (r"pinecone", "pinecone"), (r"langsmith|langchain", "langsmith"),
    (r"tavily", "tavily"), (r"firecrawl", "firecrawl"), (r"cerebras", "cerebras"),
    (r"fireworks", "fireworks"), (r"together", "together"), (r"deepseek", "deepseek"),
    (r"^EXA_", "exa"), (r"^BRAVE", "brave"), (r"serpapi|^SERP_", "serpapi"),
    (r"deepgram", "deepgram"), (r"assemblyai", "assemblyai"),
    (r"browserbase", "browserbase"), (r"^E2B_", "e2b"), (r"^MODAL_", "modal"),
    (r"^CLERK_", "clerk"), (r"algolia", "algolia"), (r"helius", "helius"),
    (r"birdeye", "birdeye"), (r"^JUP(ITER)?_", "jupiter"), (r"hyperliquid", "hyperliquid"),
    (r"^GEMINI_|^GOOGLE_AI_|^GOOGLE_GENERATIVE", "googleai"),
    (r"^BLOB_READ_WRITE|^AI_GATEWAY", "vercel"), (r"mailtrap", "mailtrap"),
    (r"^MASSIVE_", "massive"), (r"^TMDB_", "tmdb"),
]]

# a value looks secret-shaped (for surfacing UNKNOWNs worth labelling)
SECRETY_NAME = re.compile(r"(TOKEN|API[_-]?KEY|APIKEY|SECRET|ACCESS[_-]?KEY|AUTH|"
                          r"CLIENT[_-]?SECRET|PASSWORD|PASSWD|PRIVATE[_-]?KEY|"
                          r"_KEY$|^KEY_|BEARER|CREDENTIAL|WEBHOOK|SIGNING|"
                          r"DATABASE_URL|_DSN|CONNECTION[_-]?STRING)", re.I)
# obviously-not-a-secret names, even if they contain a hint word (env noise, paths)
NOT_SECRET = re.compile(r"^(NODE_ENV|ENV|ENVIRONMENT|PORT|HOST|HOSTNAME|URL|BASE_URL|"
                        r"PUBLIC_URL|LOG_LEVEL|DEBUG|REGION|VERSION|NAME|EMAIL|"
                        r"USERNAME|USER|LOGNAME|TIMEOUT|LOCALE|TZ|PATH|HOME|SHELL|"
                        r"LANG|PWD|OLDPWD|SHLVL|TERM|TERM_.*|TERMCAP|COLORTERM|"
                        r"COLORFGBG|LSCOLORS|LS_COLORS|SSH_AUTH_SOCK|SSH_.*_SOCK|"
                        r"__CF.*|XPC_.*|SECURITYSESSIONID|DISPLAY|EDITOR|PAGER|"
                        r"MANPATH|INFOPATH|CONDA_.*|VIRTUAL_ENV|npm_.*)$", re.I)
_CONN = re.compile(r"^[a-zA-Z][\w+.\-]*://[^/\s]*:[^/\s@]+@", re.S)   # creds inside a URL
_TOKENISH = re.compile(r"^[A-Za-z0-9_\-\.=/+]{16,}$")
# values that are plainly not secrets: filesystem paths, sockets, bare URLs
_NONSECRET_VAL = re.compile(r"^(/|~|\./|\.\./|[a-z]:\\)|\.sock$", re.I)


def looks_secret(name, value):
    """True when (name, value) is worth registering. Value inspected, never printed."""
    name = name or ""
    if not value or NOT_SECRET.match(name):
        return False
    if any(rx.match(value) for _, rx in SIGS):          # known key fingerprint
        return True
    if _CONN.match(value):                              # user:pass@host connection string
        return True
    # reject filesystem paths / sockets / bare URLs (no embedded creds)
    if _NONSECRET_VAL.search(value) or value.startswith(("http://", "https://")):
        return False
    if SECRETY_NAME.search(name):                       # secret-ish name + non-trivial value
        return " " not in value and len(value) >= 8
    # unnamed but high-entropy tokenish value (mixed alnum, no spaces, long)
    return (_TOKENISH.match(value) and len(value) >= 24
            and bool(re.search(r"\d", value)) and bool(re.search(r"[A-Za-z]", value)))


def classify(name, value):
    """(provider or None) for a discovered secret. Value inspected, never printed."""
    for prov, rx in SIGS:
        if value and rx.match(value):
            return prov
    if name in ENV2PROV:
        return ENV2PROV[name]
    for rx, prov in NAME_HINTS:
        if rx.search(name):
            return prov
    got = vault.infer_provider(name)     # real service from the var name
    return got[0] if got else None


# ── CLI-login tools: config-file / command sources (not env-var backed) ───────
#   provider, label, cli, probe, source
CLI_CATALOG = [
    ("github",   "gh",       ("cmd", ["gh", "auth", "status"]),
        {"kind": "cmd", "argv": ["gh", "auth", "token"]}),
    ("vercel",   "vercel",   ("file", "~/Library/Application Support/com.vercel.cli/auth.json"),
        {"kind": "json", "path": "~/Library/Application Support/com.vercel.cli/auth.json", "keys": ["token"]}),
    ("netlify",  "netlify",  ("file", "~/Library/Preferences/netlify/config.json"),
        {"kind": "json_user", "path": "~/Library/Preferences/netlify/config.json"}),
    ("railway",  "railway",  ("file", "~/.railway/config.json"),
        {"kind": "json", "path": "~/.railway/config.json", "keys": ["user", "token"]}),
    ("supabase", "supabase", ("file", "~/.supabase/access-token"),
        {"kind": "file", "path": "~/.supabase/access-token"}),
    ("gcloud",   "gcloud",   ("cmd", ["gcloud", "auth", "list", "--format=value(account)"]),
        {"kind": "cmd", "argv": ["gcloud", "auth", "print-access-token"]}),
    ("fly",      "flyctl",   ("cmd", ["flyctl", "auth", "token"]),
        {"kind": "cmd", "argv": ["flyctl", "auth", "token"]}),
    ("heroku",   "heroku",   ("netrc", "api.heroku.com"),
        {"kind": "netrc", "machine": "api.heroku.com"}),
    ("doctl",    "doctl",    ("file", "~/Library/Application Support/doctl/config.yaml"),
        {"kind": "yaml", "path": "~/Library/Application Support/doctl/config.yaml", "keys": ["access-token"]}),
    ("npm",      "npm",      ("npmrc", "~/.npmrc"),
        {"kind": "npmrc", "path": "~/.npmrc"}),
    ("firebase", "firebase", ("file", "~/.config/configstore/firebase-tools.json"),
        {"kind": "json", "path": "~/.config/configstore/firebase-tools.json", "keys": ["tokens", "refresh_token"]}),
    ("huggingface", "huggingface-cli", ("file", "~/.cache/huggingface/token"),
        {"kind": "file", "path": "~/.cache/huggingface/token"}),
    ("neon",     "neonctl",  ("file", "~/.config/neonctl/credentials.json"),
        {"kind": "json", "path": "~/.config/neonctl/credentials.json", "keys": ["access_token"]}),
    ("turso",    "turso",    ("file", "~/.config/turso/settings.json"),
        {"kind": "json", "path": "~/.config/turso/settings.json", "keys": ["token"]}),
    ("expo",     "eas",      ("file", "~/.expo/state.json"),
        {"kind": "json", "path": "~/.expo/state.json", "keys": ["auth", "sessionSecret"]}),
    ("circleci", "circleci", ("file", "~/.circleci/cli.yml"),
        {"kind": "yaml", "path": "~/.circleci/cli.yml", "keys": ["token"]}),
    ("sentry",   "sentry-cli", ("file", "~/.sentryclirc"), None),
]


def cli_authed(probe, cli):
    kind = probe[0]
    if kind == "cmd":
        return sh(probe[1])[0] == 0
    if kind == "file":
        return Path(os.path.expanduser(probe[1])).exists()
    if kind == "netrc":
        n = HOME / ".netrc"
        return n.exists() and probe[1] in n.read_text()
    if kind == "npmrc":
        p = Path(os.path.expanduser(probe[1]))
        return p.exists() and "_authToken" in p.read_text()
    return False


def parse_kv(text):
    """Yield (name, value) from shell/.env text — export FOO=bar, FOO="bar"."""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", s)
        if not m:
            continue
        val = m.group(2).strip()
        if val and val[0] in "\"'" and val[-1:] == val[0]:
            val = val[1:-1]
        yield m.group(1), val


# ── v3: API-key policy ────────────────────────────────────────────────────────
# What counts as an API key worth granting to an agent. Mirrors the buckets
# prune_vault.py removed by hand, so a sweep never re-adds what was pruned.
API_NAME = re.compile(r"(API[_-]?KEY|APIKEY|API[_-]?TOKEN|API[_-]?SECRET|API[_-]?PASSPHRASE|"
                      r"ACCESS[_-]?TOKEN|AUTH[_-]?TOKEN|AUTHTOKEN|BOT[_-]?TOKEN|APP[_-]?TOKEN|"
                      r"SECRET[_-]?ACCESS[_-]?KEY|ACCESS[_-]?KEY([_-]?ID)?|SECRET[_-]?KEY|"
                      r"CLIENT[_-]?SECRET|_TOKEN$|^TOKEN_|_KEY$|_PAT$|_SECRET$)", re.I)
DENY_NAME = re.compile(
    r"(PRIVATE[_-]?KEY|_PK$|^PK_|MNEMONIC|SEED|PASSWORD|PASSWD|_PASS$|"
    r"_ADDRESS$|_WALLET|^(NEXT_PUBLIC|VITE|REACT_APP|EXPO_PUBLIC|PUBLIC|GATSBY|NUXT_PUBLIC)_|"
    r"SESSION|COOKIE|JWT|NEXTAUTH|^AUTH_SECRET$|CRON_SECRET|ENCRYPTION[_-]?KEY|"
    r"SIGNING|_SALT$|_DSN$|DATABASE|_DB_|^DB_|POSTGRES|MYSQL|MONGO|REDIS_URL|"
    r"_URL$|_URI$|_ENDPOINT$|_HOST$|_PORT$|ACCOUNT_ID$|CLIENT_ID$|PROJECT_ID$|APP_ID$|"
    r"_ID$|_IDS$|PUBLISHABLE|PUBLIC_KEY|ANON_KEY|SITE_KEY|_OIDC_|WEBHOOK_URL|"
    r"^(DISPATCH|CLAUDE|CLAUDECODE|CLAUDE_CODE|ITERM|TERM|TMUX|SSH|GPG|XPC|VSCODE|CURSOR_TRACE)_)",
    re.I)
# A name with no service in it (APP_TOKEN, SECRET_KEY, API_KEY) is the app's own
# secret, and a webhook token is a shared secret: neither is a service API key.
GENERIC_NAME = re.compile(r"^((APP|API|AUTH|ADMIN|INTERNAL|SERVER|SERVICE|MASTER|ACCESS|"
                          r"SECRET|BEARER|SHARED|CLIENT|USER|PRIVATE)_)*"
                          r"(TOKEN|KEY|SECRET|API_KEY|API_TOKEN|SECRET_KEY|ACCESS_TOKEN|"
                          r"AUTH_TOKEN)S?$|WEBHOOK_(TOKEN|SECRET|KEY)", re.I)
# key ids that pair with a secret (AWS_ACCESS_KEY_ID, ALPACA_API_KEY_ID) are kept
ALLOW_ID = re.compile(r"(ACCESS[_-]?KEY[_-]?ID|API[_-]?KEY[_-]?ID)$", re.I)
# Case-sensitive on purpose: base58 has no 0/O/I/l, which is what tells a Solana
# secret key from any other long token.
DENY_VALUE = re.compile(
    r"^(0x[0-9a-fA-F]{64}$|0x[0-9a-fA-F]{40}$|-----BEGIN|AGE-SECRET-KEY-|"   # EVM key/addr
    r"\[\s*\d+(\s*,\s*\d+){31,}\s*\]|[1-9A-HJ-NP-Za-km-z]{86,90}$|"      # Solana keys
    r"pk_(live|test)_|pk\.eyJ|"                                        # public keys
    r"\$\{?[A-Za-z_]|dispatch://|op://|vault:)")                       # references
PLACEHOLDER = re.compile(
    r"^((your|my|insert|replace|change|enter|put|add)[_\- ]|<|xxx|todo|placeholder|"
    r"dummy|example|sample|changeme|redacted|none$|null$|true$|false$)|"
    r"(x{6,}|\.{3}|_here|-here)", re.I)
PROFILE_FILES = (".zshrc", ".zprofile", ".zshenv", ".bashrc", ".bash_profile",
                 ".profile", ".env", ".envrc")
ENV_FILE = re.compile(r"^(\.env(\..+)?|\.envrc|\.dev\.vars|.+\.env)$")
ENV_FILE_SKIP = re.compile(r"(example|sample|template|defaults?|dist|schema|test)$", re.I)
# directories never worth walking: caches, deps, VCS, OS data, our own records
SKIP_DIRS = {"Library", "node_modules", ".git", ".venv", "venv", "env", "site-packages",
             "__pycache__", ".cache", ".npm", ".pnpm-store", ".yarn", ".Trash", ".cargo",
             ".rustup", ".gradle", ".m2", ".nvm", ".pyenv", ".rbenv", ".bun", ".deno",
             "go", "Applications", "Pictures", "Music", "Movies", ".next", ".turbo",
             ".vercel", ".netlify", "dist", "build", "out", "target", ".expo", "Pods",
             "DerivedData", ".android", ".gradle", "flutter", ".pub-cache", ".docker",
             ".orbstack", ".colima", ".lima", ".local", ".claude", ".codex", ".gemini",
             ".cursor", ".vscode", ".copilot", ".playwright-mcp", ".gpb-secrets-quarantine",
             "Dropbox", "Google Drive", "OneDrive", "iCloud Drive (Archive)"}
MAX_DEPTH = 7
# Config files whose `env` / `environment` blocks hand keys to MCP servers.
MCP_JSON = ["~/.claude.json", "~/.claude/settings.json", "~/.claude/settings.local.json",
            "~/.cursor/mcp.json", "~/.gemini/settings.json",
            "~/Library/Application Support/Claude/claude_desktop_config.json",
            "~/Library/Application Support/Code/User/mcp.json",
            "~/Library/Application Support/Code/User/settings.json",
            "~/.codeium/windsurf/mcp_config.json", "~/.config/opencode/opencode.json",
            "~/.config/opencode/config.json"]
MCP_TOML = ["~/.codex/config.toml"]


def is_api_key(name, value):
    """True when (name, value) is an API key or token the vault should hold."""
    name = name or ""
    if not value or not isinstance(value, str) or name in PRUNED:
        return False
    if DENY_NAME.search(name) and not ALLOW_ID.search(name):
        return False
    if GENERIC_NAME.search(name):
        return False
    v = value.strip()
    if len(v) < 12 or len(v) > 2048 or " " in v or "\n" in v:
        return False
    if DENY_VALUE.match(v) or PLACEHOLDER.search(v) or len(set(v)) < 8:
        return False                # keys, addresses, references, "sk-xxxx…", "aaaa…"
    if v.startswith(("http://", "https://", "/", "~", "./")) or _CONN.match(v):
        return False
    if any(rx.match(v) for _, rx in SIGS):
        return True
    if not API_NAME.search(name):
        return False
    # a bare *_SECRET is an app secret unless a known service owns it
    return not (re.search(r"_SECRET$", name, re.I) and not classify(name, v))


def _pruned_names():
    try:
        import prune_vault
        return set(prune_vault.REMOVE)
    except Exception:
        return set()


PRUNED = _pruned_names()


def _fp(value):
    return hashlib.sha256(value.strip().encode()).hexdigest()


CHEAP_KINDS = {"env", "dotenv", "file", "json", "json_user", "toml", "plist", "yaml",
               "netrc", "npmrc", "cmd"}


def vault_index():
    """(names, value fingerprints) of what the vault already holds.

    Values are resolved in memory only to compare fingerprints; remote kinds
    (vercel_env, netlify_env) are skipped, so their names still dedupe.
    """
    names, fps, stale = set(), {}, {}
    for cid, rec in vault.load_vault().items():
        names.add(rec.get("env_var"))
        src = rec.get("source")
        if src and src.get("kind") not in CHEAP_KINDS:
            continue
        if src and src.get("path") and not os.path.exists(os.path.expanduser(src["path"])):
            stale[rec.get("env_var")] = cid      # its file is gone: the key is unusable
            continue
        val = vault.secret_of(rec)
        if val:
            fps[_fp(val)] = rec.get("env_var")
    return names, fps, stale


def _walk_env_files(root):
    """Every env-style file under `root`, pruning dependency and cache dirs."""
    root = str(root)
    base = root.rstrip("/").count("/")
    for d, dirs, files in os.walk(root):
        depth = d.count("/") - base
        if ".claude" in dirs and d != root:      # project Claude settings carry `env` too
            for fn in ("settings.json", "settings.local.json"):
                if os.path.isfile(os.path.join(d, ".claude", fn)):
                    yield Path(d) / ".claude" / fn
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.endswith(".app")
                   and depth < MAX_DEPTH]
        for fn in files:
            if ENV_FILE.match(fn) and not ENV_FILE_SKIP.search(fn):
                yield Path(d) / fn
            elif fn == ".mcp.json":     # project MCP servers
                yield Path(d) / fn


def _env_blocks(node, path=()):
    """Yield (key path, NAME, value) for every env/environment dict in a config."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("env", "environment") and isinstance(v, dict):
                for n, val in v.items():
                    if isinstance(val, str):
                        yield list(path) + [k, n], n, val
            else:
                yield from _env_blocks(v, path + (k,))
    elif isinstance(node, list):
        return                      # list indices would make brittle key paths


def _load_struct(p):
    if p.suffix == ".toml":
        import tomllib
        return tomllib.load(open(p, "rb")), "toml"
    if p.suffix == ".plist":
        return plistlib.load(open(p, "rb")), "plist"
    return json.load(open(p)), "json"


def _fish_kv(text):
    for line in text.splitlines():
        m = re.match(r"\s*set\s+(?:-[gxU]+\s+)+([A-Za-z_][A-Za-z0-9_]*)\s+(.+)$", line)
        if m:
            yield m.group(1), m.group(2).strip().strip("'\"")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    apply = "--apply" in argv
    print("\n" + "=" * 72)
    print(f"BORDER SWEEP v3 — API keys not yet in the vault  "
          f"({'APPLY' if apply else 'dry run; --apply to register'})")
    print("=" * 72)

    names, fps, stale = vault_index()
    print(f"  vault holds {len(names)} keys" + (f", {len(stale)} pointing at a missing file"
                                                if stale else ""))
    repairs = {}        # env_var -> (cid, new source, origin): repoint a stale record

    cands = {}          # env_var -> {"prov","source"|"value","origin","fp","mtime"}
    seen_fp = {}        # fp -> env_var already offered this run
    skipped = {"same name": set(), "same value": set(), "name conflict": set()}
    scanned = {"files": 0, "mcp": 0, "plists": 0}

    def take(name, value, origin, source, mtime=0.0):
        if not is_api_key(name, value):
            return
        fp = _fp(value)
        if name in stale and source:
            if name not in repairs or mtime > repairs[name][3]:
                repairs[name] = (stale[name], source, origin, mtime)
            return
        if name in names:
            skipped["same name"].add(name)
            return
        if fp in fps:
            skipped["same value"].add(f"{name} = {fps[fp]}")
            return
        if fp in seen_fp and seen_fp[fp] != name:
            skipped["same value"].add(f"{name} = {seen_fp[fp]}")
            return
        prev = cands.get(name)
        if prev:
            if prev["fp"] != fp:
                skipped["name conflict"].add(name)
                if mtime <= prev["mtime"]:
                    return              # keep the newest file's value
            elif mtime <= prev["mtime"] or not source:
                return
        cands[name] = {"prov": classify(name, value) or "custom", "source": source,
                       "value": None if source else value, "origin": origin,
                       "fp": fp, "mtime": mtime}
        seen_fp[fp] = name

    def mt(p):
        try:
            return os.path.getmtime(p)
        except OSError:
            return 0.0

    # 1) CLI logins ------------------------------------------------------------
    cli_rows = []
    for prov, cli, probe, source in CLI_CATALOG:
        installed = have(cli)
        authed = cli_authed(probe, cli) if installed else False
        cli_rows.append((prov, cli, installed, authed))
        if not (authed and source):
            continue
        env_var = vault.PROVIDERS.get(prov, {}).get("env_var") or f"{prov.upper()}_TOKEN"
        if env_var in names or env_var in cands:
            continue
        val = vault.resolve_source(source)
        if val and _fp(val) not in fps:
            cands[env_var] = {"prov": prov, "source": source, "value": None,
                              "origin": f"{cli} login", "fp": _fp(val), "mtime": time.time()}

    # 2) shell profiles --------------------------------------------------------
    for prof in PROFILE_FILES:
        p = HOME / prof
        if p.is_file():
            try:
                for n, v in parse_kv(p.read_text()):
                    take(n, v, f"~/{prof}", {"kind": "dotenv", "path": str(p), "key": n}, mt(p))
            except Exception:
                pass
    for p in [HOME / ".config/fish/config.fish", *(HOME / ".config/fish/conf.d").glob("*.fish")]:
        if p.is_file():
            try:
                for n, v in _fish_kv(p.read_text()):
                    take(n, v, f"~/{p.relative_to(HOME)}", None, mt(p))
            except Exception:
                pass

    # 3) MCP server configs (global) -------------------------------------------
    for raw in MCP_JSON + MCP_TOML:
        p = Path(os.path.expanduser(raw))
        if not p.is_file():
            continue
        try:
            data, kind = _load_struct(p)
        except Exception:
            continue
        scanned["mcp"] += 1
        for keys, n, v in _env_blocks(data):
            take(n, v, f"{raw} ({keys[-3] if len(keys) >= 3 else 'env'})",
                 {"kind": kind, "path": str(p), "keys": keys}, mt(p))

    # 4) LaunchAgent EnvironmentVariables -------------------------------------
    for p in (HOME / "Library/LaunchAgents").glob("*.plist"):
        try:
            env = (plistlib.load(open(p, "rb")) or {}).get("EnvironmentVariables") or {}
        except Exception:
            continue
        scanned["plists"] += 1
        for n, v in env.items():
            take(n, v, f"LaunchAgent {p.name}",
                 {"kind": "plist", "path": str(p), "keys": ["EnvironmentVariables", n]}, mt(p))

    # 5) every env file and project .mcp.json under $HOME ----------------------
    env_files = []
    for f in _walk_env_files(HOME):
        scanned["files"] += 1
        sf, m = str(f), mt(f)
        short = "~/" + str(f.relative_to(HOME))
        try:
            if f.suffix == ".json":
                for keys, n, v in _env_blocks(json.load(open(f))):
                    take(n, v, short, {"kind": "json", "path": sf, "keys": keys}, m)
                continue
            kvs = list(parse_kv(f.read_text(errors="ignore")))
        except Exception:
            continue
        hits = 0
        for n, v in kvs:
            if is_api_key(n, v):
                hits += 1
            take(n, v, short, {"kind": "dotenv", "path": sf, "key": n}, m)
        if hits:
            env_files.append((short, hits))

    # 6) this process's environment last: only what no file explains ----------
    for n, v in os.environ.items():
        take(n, v, "process env", None, 0.0)

    # ── report ────────────────────────────────────────────────────────────────
    print(f"  scanned {scanned['files']} env files, {scanned['mcp']} MCP configs, "
          f"{scanned['plists']} LaunchAgents, {len(CLI_CATALOG)} CLI logins")
    print("\n── CLI LOGINS " + "─" * 57)
    for prov, cli, inst, authed in cli_rows:
        if inst:
            print(f"  {'✔ authed' if authed else '· not logged in':<16} {prov} ({cli})")

    print(f"\n── NEW API KEYS — {len(cands)} " + "─" * 50)
    for n, c in sorted(cands.items(), key=lambda kv: (kv[1]["prov"], kv[0])):
        how = "stored" if c["value"] else "live ref"
        print(f"  {c['prov']:<13} {n:<38} {how:<8} [{c['origin']}]")
    if repairs:
        print(f"\n── REPAIR — {len(repairs)} vault keys whose file moved " + "─" * 30)
        for n, (_cid, _src, origin, _m) in sorted(repairs.items()):
            print(f"  ↻ {n:<38} now [{origin}]")
    lost = sorted(set(stale) - set(repairs))
    if lost:
        print(f"\n── STALE — file gone, not found elsewhere: {', '.join(lost)}")
    for what, rows in skipped.items():
        if rows and what != "same name":
            print(f"\n── skipped, {what} — {len(rows)} " + "─" * 30)
            for r in sorted(rows):
                print(f"  ~ {r}")
    print(f"\n  skipped {len(skipped['same name'])} names the vault already has")
    q = HOME / ".gpb-secrets-quarantine"
    if q.exists():
        print(f"  left alone: {q} (quarantined on purpose)")

    if not apply:
        print("\nDry run. Re-run with --apply to register the keys above.\n")
        return cands

    # ── register ──────────────────────────────────────────────────────────────
    print("\n" + "=" * 72)
    added = 0
    for n, c in sorted(cands.items()):
        prov = c["prov"]
        label = vault.PROVIDERS.get(prov, {}).get("label", prov)
        scopes = vault.PROVIDERS.get(prov, {}).get("scopes", [])
        try:
            if c["source"]:
                vault.add_source_cred(prov, label, n, c["source"], scopes)
            else:
                vault.add_cred(prov, label, c["value"], n, scopes)
            added += 1
        except Exception as e:
            print(f"  ! {n:<38} FAILED: {type(e).__name__}")
    if repairs:
        v = vault.load_vault()
        for n, (cid, source, _o, _m) in repairs.items():
            if cid in v:
                v[cid]["source"] = source
        vault.save_vault(v)
    print(f"REGISTERED {added}, repaired {len(repairs)} — "
          f"vault now holds {len(vault.load_vault())}.")
    print("Restart the daemon so the phone shows them.\n")
    return cands


if __name__ == "__main__":
    main()
