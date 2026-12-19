"""What is filling this Mac's disk, and the few things that are safe to clear.

A scan sorts the disk into categories. Three groups can be cleared from the phone,
each made only of things a tool can rebuild or a finished chat left behind:

  builds   node_modules and compiler output inside git worktrees nobody has touched
           for a day. Source, branches, .env files and target/deploy (Solana program
           keypairs live there) are never part of it.
  scratch  chats' temp folders, untouched for two days.
  caches   package managers' download caches.

Everything else is only measured. The client names items by id; paths come from the
server's own scan and every item is checked again right before it is deleted.
"""
import glob
import hashlib
import json
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

HOME = os.path.expanduser("~")
STATE = pathlib.Path(__file__).resolve().parent / ".storage.json"
TMP_ROOT = f"/private/tmp/claude-{os.getuid()}"
PROJECTS = os.path.join(HOME, ".claude", "projects")
BUILD_IDLE = 24 * 3600
SCRATCH_IDLE = 48 * 3600
MIN_ITEM = 1 << 20                      # don't list crumbs
WALK_DEPTH = 5

# Children of a Cargo target/ that the compiler regenerates. An allowlist: anything
# else in there (deploy/ with its keypairs, idl/, types/) stays.
TARGET_OK = re.compile(r"^(debug|release|doc|tmp|sbf-.+|sbpf.*-solana-solana|bpfel-.+|"
                       r"(aarch64|x86_64|wasm32)-.+)$")
SECRET = re.compile(r"keypair.*\.json$|^\.env|^id_(rsa|ed25519)|\.(pem|key|p12)$", re.I)
CACHES = [
    ("npm downloads", "~/.npm/_cacache"), ("npx packages", "~/.npm/_npx"),
    ("uv (Python) cache", "~/.cache/uv"), ("pip cache", "~/Library/Caches/pip"),
    ("Homebrew downloads", "~/Library/Caches/Homebrew"),
    ("node-gyp headers", "~/Library/Caches/node-gyp"),
    ("Yarn cache", "~/Library/Caches/Yarn"), ("Go build cache", "~/Library/Caches/go-build"),
    ("Gradle caches", "~/.gradle/caches"), ("Bun cache", "~/.bun/install/cache"),
    ("Cargo downloads", "~/.cargo/registry/cache"), ("Cargo sources", "~/.cargo/registry/src"),
    ("Xcode derived data", "~/Library/Developer/Xcode/DerivedData"),
]
GROUPS = {
    "builds": ("Old build files", "node_modules and compiler output in worktrees idle for a day. "
               "Rebuilt by an install or build. Code, branches and keys stay."),
    "scratch": ("Old chat scratch", "Temp folders of chats, untouched for 2 days. "
                "Files a chat saved only there are gone for good."),
    "caches": ("Download caches", "Package downloads. Fetched again when needed."),
}
DEV_DIRS = ["~/.cache", "~/.npm", "~/.npm-packages", "~/.cargo", "~/.rustup", "~/.gradle",
            "~/.android", "~/.docker", "~/.local", "~/.bun", "~/.foundry", "~/.vscode", "~/.cursor",
            "~/.codex", "~/.grok", "~/Library/Developer", "~/Library/Android", "~/Library/Python",
            "~/Library/Caches", "/opt/homebrew", "/Library/Developer"]
APP_DATA = ["~/Library/Application Support", "/Library/Application Support"]
# macOS guards these with a permission dialog on the Mac's own screen, and the process
# that touched them hangs until someone answers it. Never walk into them: their size
# ends up in the "private folders" row.
PRIVATE = {"Desktop", "Documents", "Downloads", "Movies", "Music", "Pictures"}
PRIVATE_LIB = {"Accounts", "Application Scripts", "Biome", "Calendars", "CloudStorage", "Contacts",
               "Containers", "Cookies", "Daemon Containers", "Group Containers", "HomeKit", "Mail",
               "Messages", "Metadata", "Mobile Documents", "Photos", "Reminders", "Safari",
               "Suggestions"}
# the same guard, on media folders that sit deeper (~/Library/Caches/com.apple.Music)
PRIVATE_NAMES = ["com.apple.Music*", "com.apple.TV*", "com.apple.iTunes*", "com.apple.AMP*"]
STALL = 120                             # seconds without one line from du = it is stuck

_lock = threading.Lock()
_job = {"kind": None, "step": "", "error": None, "done": None}
_scan = None


def _run(*args, timeout=600):
    try:
        return subprocess.run(args, capture_output=True, text=True, errors="replace",
                              timeout=timeout).stdout
    except Exception:
        return ""


def measure(roots, want):
    """{path: bytes} for the folders in `want`, from one walk of `roots` at low
    priority. One filesystem; unreadable parts count as 0."""
    roots, want, out = [r for r in roots if os.path.isdir(r)], set(want) | set(roots), {}
    if not roots:
        return out
    last, stuck = [time.monotonic()], []

    def watch(p):
        while p.poll() is None:
            if time.monotonic() - last[0] > STALL:
                stuck.append(1)
                p.kill()
                return
            time.sleep(1)

    with subprocess.Popen(["nice", "-n", "10", "du", "-xk",
                           *[a for n in PRIVATE_NAMES for a in ("-I", n)], *roots], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, errors="replace",
                          bufsize=1 << 20) as p:
        threading.Thread(target=watch, args=(p,), daemon=True).start()
        for ln in p.stdout:
            last[0] = time.monotonic()
            kb, _, path = ln.rstrip("\n").partition("\t")
            if path in want:
                out[path] = int(kb) * 1024
    if stuck:
        raise RuntimeError("the disk scan got stuck; the Mac may be showing a permission dialog")
    return out


def open_folders():
    """The home folder's and ~/Library's folders, minus the ones macOS guards."""
    def kids(d, skip):
        return [e.path for e in os.scandir(d)
                if e.is_dir(follow_symlinks=False) and e.name not in skip]
    lib = os.path.join(HOME, "Library")
    return kids(HOME, PRIVATE | {"Library"}) + (kids(lib, PRIVATE_LIB) if os.path.isdir(lib) else [])


def inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


# ── what is in use ──────────────────────────────────────────────────────────
def busy_paths():
    """Text in which a path shows up when something running or scheduled needs it:
    every process's open files and cwd, command lines, LaunchAgents, the crontab."""
    files = [ln[1:] for ln in _run("lsof", "-w", "-nP", "-u", str(os.getuid()), "-Fn",
                                   timeout=90).splitlines() if ln.startswith("n/")]
    if not files:
        raise RuntimeError("could not read which files are in use")
    text = [_run("ps", "-axww", "-o", "command="), _run("crontab", "-l")]
    for p in glob.glob(os.path.join(HOME, "Library/LaunchAgents/*.plist")):
        try:
            text.append(pathlib.Path(p).read_text(errors="replace"))
        except OSError:
            pass
    return files, "\n".join(text).replace("/private/tmp/", "/tmp/")


def in_use(path, busy):
    files, text = busy
    if any(inside(f, path) for f in files):
        return True
    p = path.replace("/private/tmp/", "/tmp/")
    return re.search(re.escape(p) + r"(?![\w.-])", text) is not None


def live_scratch():
    """Scratch ids named in the transcript of any chat that is still running."""
    ids = set()
    for p in glob.glob(os.path.join(HOME, ".claude/sessions/*.json")):
        try:
            d = json.loads(pathlib.Path(p).read_text())
            os.kill(int(d["pid"]), 0)
            sid = str(d["sessionId"])
        except PermissionError:
            continue
        except Exception:
            continue
        ids.add(sid)
        for t in glob.glob(os.path.join(PROJECTS, "*", glob.escape(sid) + ".jsonl")):
            try:
                with open(t, errors="replace") as fh:
                    for ln in fh:
                        if "/s/" in ln:
                            ids.update(re.findall(r"/claude-\d+/s/(\w+)", ln))
            except OSError:
                pass
    return ids


def touched_since(path, cutoff):
    """Was anything under `path` written after `cutoff`? Stops at the first hit."""
    try:
        if os.lstat(path).st_mtime > cutoff:
            return True
        for d, ds, fs in os.walk(path):
            for n in ds + fs:
                try:
                    if os.lstat(os.path.join(d, n)).st_mtime > cutoff:
                        return True
                except OSError:
                    pass
    except OSError:
        return True
    return False


# ── worktrees ───────────────────────────────────────────────────────────────
def worktrees():
    """[(path, repo, gitdir)] for every linked worktree of a repo in the home folder."""
    out = []
    for g in glob.glob(os.path.join(HOME, "*", ".git")):
        if not os.path.isdir(g):
            continue                        # a worktree itself; its repo lists it
        repo = os.path.dirname(g)
        for gd in glob.glob(os.path.join(g, "worktrees", "*")):
            try:
                wt = os.path.dirname(pathlib.Path(gd, "gitdir").read_text().strip())
            except OSError:
                continue
            if os.path.isdir(wt) and not os.path.islink(wt):
                out.append((os.path.realpath(wt), repo, gd))
    return out


def worktree_idle(wt, gitdir, cutoff):
    """No commit, checkout or file edit since `cutoff` (build folders don't count).
    Git's own times come from the reflog's entries: tools rewrite HEAD in bulk, so
    the files' mtimes say nothing."""
    try:
        last = pathlib.Path(gitdir, "logs", "HEAD").read_text(errors="replace").splitlines()[-1]
        if int(re.search(r"> (\d+) [+-]\d{4}", last).group(1)) > cutoff:
            return False
    except (OSError, IndexError, AttributeError):
        return False                        # can't tell: treat it as active
    for d, ds, fs in os.walk(wt):
        ds[:] = [x for x in ds if x not in ("node_modules", "target", ".git")]
        for n in fs:
            try:
                if os.lstat(os.path.join(d, n)).st_mtime > cutoff:
                    return False
            except OSError:
                pass
    return True


def build_dirs(root):
    """(build folders, symlink targets) in one checkout."""
    found, links = [], set()
    for d, ds, _ in os.walk(root):
        keep = []
        for x in ds:
            p = os.path.join(d, x)
            if os.path.islink(p):
                links.add(os.path.realpath(p))
            elif x == "node_modules":
                found.append(p)
                try:                        # workspaces link packages to each other
                    links.update(os.path.realpath(e.path) for e in os.scandir(p) if e.is_symlink())
                except OSError:
                    pass
            elif x == "target" and os.path.exists(os.path.join(d, "Cargo.toml")):
                found += [os.path.join(p, c) for c in sorted(os.listdir(p))
                          if TARGET_OK.match(c) and os.path.isdir(os.path.join(p, c))
                          and not os.path.islink(os.path.join(p, c))]
            elif x != ".git":
                keep.append(x)
        ds[:] = keep if d[len(root):].count("/") < WALK_DEPTH else []
    return found, links


def holds_secret(path):
    """Compiler output with a key in it is not compiler output. (node_modules ships
    sample certificates, so this is only asked of target/.)"""
    return any(SECRET.search(f) for _, _, fs in os.walk(path) for f in fs)


def tracked(wt, path):
    try:
        r = subprocess.run(["git", "-C", wt, "ls-files", "--", os.path.relpath(path, wt)],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return True
    return r.returncode != 0 or bool(r.stdout.strip())


# ── the rules: why an item must stay, or None ───────────────────────────────
def why_keep(item, ctx):
    path, kind = item["path"], item["group"]
    if not os.path.isdir(path) or os.path.islink(path) or os.path.realpath(path) != path:
        return "gone"
    if in_use(path, ctx["busy"]):
        return "in use"
    now = time.time()
    if kind == "builds":
        wt = item["wt"]
        me = next((w for w in ctx["worktrees"] if w[0] == wt), None)
        if not me or not inside(path, wt) or path == wt:
            return "not in a worktree"
        rel = path[len(wt) + 1:].split("/")
        if rel[-1] != "node_modules" and not (
                len(rel) > 1 and rel[-2] == "target" and TARGET_OK.match(rel[-1])):
            return "not a build folder"
        if in_use(wt, ctx["busy"]):
            return "in use"
        if any(inside(t, path) for t in ctx["links"]):
            return "shared with another worktree"
        idle = ctx.setdefault("idle", {})
        if wt not in idle:
            idle[wt] = worktree_idle(wt, me[2], now - BUILD_IDLE)
        if not idle[wt]:
            return "worked on today"
        if rel[-1] != "node_modules" and holds_secret(path):
            return "holds a key"
        if tracked(wt, path):
            return "tracked by git"
    elif kind == "scratch":
        if not inside(path, TMP_ROOT) or path.count("/") != TMP_ROOT.count("/") + 2:
            return "not a scratch folder"
        if os.path.basename(path) in ctx["live"]:
            return "in use"
        if any(inside(w[0], path) for w in ctx["worktrees"]):
            return "holds a git worktree"
        if touched_since(path, now - SCRATCH_IDLE):
            return "used in the last 2 days"
    elif kind == "caches":
        if path not in {os.path.expanduser(p) for _, p in CACHES}:
            return "not a known cache"
    else:
        return "not clearable"
    return None


def context():
    wts, links, builds = worktrees(), set(), {}
    repos = {w[1] for w in wts}
    for root in [w[0] for w in wts] + sorted(repos):
        builds[root], ln = build_dirs(root)
        # a package linked inside its own checkout is not a borrower
        links.update(t for t in ln if not inside(t, root) or root in repos)
    return {"busy": busy_paths(), "live": live_scratch(), "worktrees": wts,
            "links": links, "builds": builds}


# ── scan ────────────────────────────────────────────────────────────────────
def _short(p):
    return "~" + p[len(HOME):] if inside(p, HOME) else p


def _id(path):
    return hashlib.sha1(path.encode()).hexdigest()[:12]


def _step(text):
    _job["step"] = text


def _candidates(ctx):
    items = []
    for wt, repo, _ in ctx["worktrees"]:
        for p in ctx["builds"][wt]:
            items.append({"group": "builds", "path": p, "wt": wt,
                          "name": f"{os.path.basename(wt)} · {os.path.relpath(p, wt)}"})
    for p in glob.glob(os.path.join(TMP_ROOT, "s", "*")):
        items.append({"group": "scratch", "path": p, "name": os.path.basename(p)})
    for p in glob.glob(os.path.join(TMP_ROOT, "-*", "*")):
        if re.fullmatch(r"[0-9a-f-]{36}", os.path.basename(p)):
            items.append({"group": "scratch", "path": p,
                          "name": os.path.basename(p)[:8]})
    for name, p in CACHES:
        items.append({"group": "caches", "path": os.path.expanduser(p), "name": name})
    return items


def _rows(sizes, n=12):
    rows = sorted(((k, v) for k, v in sizes.items() if v >= MIN_ITEM), key=lambda x: -x[1])
    out = [{"name": k, "size": v} for k, v in rows[:n]]
    rest = sum(v for _, v in rows[n:])
    if rest:
        out.append({"name": f"{len(rows) - n} more", "size": rest})
    return out


def macos_size(used):
    """What the sealed system, preboot and recovery volumes take: everything in the
    container that is not the Data volume."""
    try:
        d = plistlib.loads(subprocess.run(
            ["diskutil", "info", "-plist", "/System/Volumes/Data"],
            capture_output=True, timeout=20).stdout)
        return max(0, used - int(d["CapacityInUse"]))
    except Exception:
        return 0


def scan():
    _step("checking what is in use")
    ctx = context()
    items = _candidates(ctx)
    _step("measuring the disk")
    app_paths = glob.glob("/Applications/*") + glob.glob(os.path.join(HOME, "Applications/*"))
    data_paths = [c for d in APP_DATA
                  for c in glob.glob(os.path.join(os.path.expanduser(d), "*"))]
    dev_paths = [os.path.expanduser(d) for d in DEV_DIRS]
    home_paths = open_folders()
    wt_paths = [w[0] for w in ctx["worktrees"] if not inside(w[0], TMP_ROOT)]
    dot = os.path.join(HOME, ".claude")
    want = {i["path"] for i in items}.union(app_paths, data_paths, dev_paths, home_paths,
                                           wt_paths, [dot, PROJECTS])
    outside = ["/Applications", TMP_ROOT, "/Library", "/opt/homebrew", "/private/var/folders",
               "/private/var/db"]
    with ThreadPoolExecutor(1) as side:
        other_sizes = side.submit(measure, outside, want)
        home_sizes = measure(home_paths, want)
        size = {**other_sizes.result(), **home_sizes}
    _step("checking what is safe to clear")
    groups = {}
    for key, (title, note) in GROUPS.items():
        ok, kept = [], {}
        for it in items:
            b = size.get(it["path"], 0)
            if it["group"] != key or b < MIN_ITEM:
                continue
            why = why_keep(it, ctx)
            if why:
                k = kept.setdefault(why, {"why": why, "n": 0, "size": 0})
                k["n"] += 1
                k["size"] += b
            else:
                try:
                    at = os.path.getmtime(it["path"])
                except OSError:
                    at = None
                ok.append({**it, "id": _id(it["path"]), "size": b, "at": at,
                           "where": _short(it["path"])})
        ok.sort(key=lambda i: -i["size"])
        groups[key] = {"title": title, "note": note, "items": ok,
                       "size": sum(i["size"] for i in ok),
                       "kept": sorted(kept.values(), key=lambda k: -k["size"])}

    pick = lambda ps: {p: size[p] for p in ps if p in size}
    wt_all = pick(wt_paths)
    # a worktree inside another one is already in its parent's number
    wt = {p: v for p, v in wt_all.items()
          if not any(q != p and inside(p, q) for q in wt_all)}
    homes, apps, data, dev = map(pick, (home_paths, app_paths, data_paths, dev_paths))
    claude = other = size

    def wt_in(root):
        return sum(v for p, v in wt.items() if inside(p, root))

    files = {}
    for p, v in homes.items():
        base = os.path.basename(p)
        if base in ("Applications", ".claude") or inside(p, os.path.join(HOME, "Library")) or p in dev:
            continue
        files[_short(p)] = max(0, v - wt_in(p))
    projects = claude.get(PROJECTS, 0)
    build_total = sum(size.get(i["path"], 0) for i in items if i["group"] == "builds")
    cats = [
        {"key": "claude", "title": "Made by Claude", "items": _rows({
            "worktrees: build files": build_total,
            "worktrees: code": max(0, sum(wt.values()) - build_total),
            "chat scratch folders": claude.get(TMP_ROOT, 0),
            "chat history": projects,
            "skills, plugins, settings": claude.get(os.path.join(HOME, ".claude"), 0) - projects})},
        {"key": "apps", "title": "Applications", "items": _rows(
            {os.path.basename(p).removesuffix(".app"): v for p, v in apps.items()})},
        {"key": "appdata", "title": "App data", "items": _rows(
            {os.path.basename(p): v for p, v in data.items()})},
        {"key": "dev", "title": "Developer tools & caches", "items": _rows(
            {_short(p): v for p, v in dev.items()})},
        {"key": "files", "title": "Projects & files", "items": _rows(files)},
    ]
    for c in cats:
        c["size"] = sum(i["size"] for i in c["items"])
    u = shutil.disk_usage("/")
    used = u.total - u.free
    rest = max(0, used - sum(c["size"] for c in cats))
    lib = other.get("/Library", 0) - dev.get("/Library/Developer", 0) - sum(
        v for p, v in data.items() if inside(p, "/Library/Application Support"))
    macos = macos_size(used)
    known = {"macOS": macos, "temp files (/var/folders)": other.get("/private/var/folders", 0),
             "system databases": other.get("/private/var/db", 0), "/Library": max(0, lib)}
    sys_rows = _rows(known)
    gap = rest - sum(i["size"] for i in sys_rows)
    if gap > 0:
        sys_rows.append({"name": "Documents, Downloads, Photos, Mail, other private folders", "size": gap})
        sys_rows.sort(key=lambda i: -i["size"])
    cats.append({"key": "system", "title": "macOS & other", "size": rest, "items": sys_rows})
    cats.sort(key=lambda c: -c["size"])
    return {"at": time.time(), "total": u.total, "free": u.free, "used": used,
            "categories": cats, "groups": groups}


# ── clear ───────────────────────────────────────────────────────────────────
def clear(group, ids):
    """Delete the named items of one group, each re-checked first."""
    _step("checking what is in use")
    ctx = context()
    want = [i for i in _scan["groups"][group]["items"] if i["id"] in ids]
    done, kept, failed = [], [], []
    for n, it in enumerate(want, 1):
        _step(f"clearing {n} of {len(want)}")
        if n % 25 == 0:
            ctx["busy"] = busy_paths()      # a long run outlives its first look
        why = why_keep(it, ctx)
        if why:
            kept.append({"name": it["name"], "why": why})
            continue
        errs = []
        shutil.rmtree(it["path"], onerror=lambda f, p, e: errs.append(p))
        if os.path.lexists(it["path"]):
            failed.append(it["name"])
        else:
            done.append(it)
        print(f"  [storage] {'PARTLY ' if errs else ''}cleared {it['path']}", flush=True)
    gone = {i["id"] for i in done}
    g = _scan["groups"][group]
    g["items"] = [i for i in g["items"] if i["id"] not in gone]
    g["size"] = sum(i["size"] for i in g["items"])
    _scan["free"] = shutil.disk_usage("/").free
    return {"group": group, "n": len(done), "size": sum(i["size"] for i in done),
            "kept": kept, "failed": failed, "free": _scan["free"], "at": time.time()}


# ── one job at a time, off the event loop ───────────────────────────────────
def _load():
    global _scan
    if _scan is None:
        try:
            _scan = json.loads(STATE.read_text())
        except Exception:
            pass


def _save():
    try:
        STATE.write_text(json.dumps(_scan))
        STATE.chmod(0o600)
    except OSError as e:
        print(f"  [storage] save failed: {e}", flush=True)


def start(kind, *args):
    """Begin a scan or a clear. False when one is already running."""
    with _lock:
        if _job["kind"]:
            return False
        _job.update(kind=kind, step="starting", error=None, done=None)

    def work():
        global _scan
        try:
            if kind == "scan":
                _scan = scan()
            else:
                _job["done"] = clear(*args)
            _save()
        except Exception as e:
            _job["error"] = f"{type(e).__name__}: {e}"
            print(f"  [storage] {kind} failed: {_job['error']}", flush=True)
        finally:
            _job["kind"] = None
    threading.Thread(target=work, daemon=True, name=f"storage-{kind}").start()
    return True


def state():
    _load()
    pub = None
    if _scan:
        pub = {**_scan, "groups": {k: {**g, "items": [
            {f: i.get(f) for f in ("id", "name", "size", "at", "where")} for i in g["items"]]}
            for k, g in _scan["groups"].items()}}
    return {"job": dict(_job), "scan": pub}


def valid(group, ids):
    _load()
    if not _scan or group not in GROUPS or not isinstance(ids, list):
        return False
    have = {i["id"] for i in _scan["groups"][group]["items"]}
    return bool(ids) and all(isinstance(i, str) and i in have for i in ids)
