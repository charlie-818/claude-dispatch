"""Storage cleanup: what it may offer, and everything it has to leave alone."""
import json
import os
import subprocess
import time

import pytest

import storage as st

OLD = time.time() - 10 * 86400


def _age(root, t=OLD):
    for d, ds, fs in os.walk(root, topdown=False):
        for n in ds + fs:
            os.utime(os.path.join(d, n), (t, t), follow_symlinks=False)
    os.utime(root, (t, t))


def _put(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _git(cwd, *a):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_COMMITTER_DATE": f"{int(OLD)} +0000"}
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True, env=env)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path.resolve() / "home"
    h.mkdir()
    monkeypatch.setattr(st, "HOME", str(h))
    monkeypatch.setattr(st, "TMP_ROOT", str(h / "tmp"))
    monkeypatch.setattr(st, "PROJECTS", str(h / ".claude/projects"))
    monkeypatch.setattr(st, "STATE", h / "state.json")
    monkeypatch.setattr(st, "MIN_ITEM", 0)
    monkeypatch.setattr(st, "CACHES", [("npm", str(h / ".npm/_cacache"))])
    monkeypatch.setattr(st, "busy_paths", lambda: ([], ""))
    repo = h / "app"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _put(repo / "a.txt")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "x")
    for n in ("one", "two"):
        _git(repo, "worktree", "add", "-b", n, str(h / f"wt-{n}"))
        wt = h / f"wt-{n}"
        _put(wt / "node_modules/pkg/index.js")
        _put(wt / ".env", "SECRET=1")
        _put(wt / "prog/Cargo.toml")
        _put(wt / "prog/target/debug/out.o")
        _put(wt / "prog/target/deploy/prog-keypair.json", "[1]")
        _age(wt)
    return h


def _offered(group):
    ctx = st.context()
    return {os.path.relpath(i["path"], st.HOME) for i in st._candidates(ctx)
            if i["group"] == group and st.why_keep(i, ctx) is None}


def _all():
    return {f"wt-{n}/{p}" for n in ("one", "two") for p in ("node_modules", "prog/target/debug")}


def test_offers_build_output_of_idle_worktrees_only(home):
    _put(home / "app/node_modules/pkg/index.js")          # the main checkout is not a worktree
    assert _offered("builds") == _all()


def test_a_fresh_edit_protects_the_worktree(home):
    _put(home / "wt-one/new.txt")
    assert _offered("builds") == {p for p in _all() if p.startswith("wt-two")}


def test_a_bulk_head_rewrite_is_not_activity_but_a_commit_is(home):
    gd = home / "app/.git/worktrees/wt-one"
    os.utime(gd / "HEAD")
    os.utime(gd / "logs/HEAD")
    assert _offered("builds") == _all()
    with open(gd / "logs/HEAD", "a") as fh:
        fh.write(f"{'0' * 40} {'1' * 40} t <t@t> {int(time.time())} +0000\tcommit: y\n")
    assert not any(p.startswith("wt-one") for p in _offered("builds"))


def test_node_modules_another_worktree_links_to_stay(home):
    (home / "wt-two/lib").mkdir()
    os.symlink(home / "wt-one/node_modules", home / "wt-two/lib/node_modules")
    _age(home / "wt-two")
    assert "wt-one/node_modules" not in _offered("builds")


def test_anything_running_from_the_worktree_protects_it(home, monkeypatch):
    monkeypatch.setattr(st, "busy_paths", lambda: ([], f"node {home}/wt-one/bot.js"))
    assert _offered("builds") == {p for p in _all() if p.startswith("wt-two")}
    monkeypatch.setattr(st, "busy_paths", lambda: ([f"{home}/wt-two/prog"], f"cd {home}/wt-one-b"))
    assert _offered("builds") == {p for p in _all() if p.startswith("wt-one")}


def test_tracked_folders_and_keys_in_output_stay(home):
    _git(home / "wt-one", "add", "-f", "node_modules")
    _put(home / "wt-two/prog/target/debug/id-keypair.json")
    _age(home / "wt-one")
    _age(home / "wt-two")
    assert _offered("builds") == {"wt-one/prog/target/debug", "wt-two/node_modules"}


def test_scratch_rules(home, monkeypatch):
    for n in ("old", "live", "new", "tree"):
        _put(home / f"tmp/s/{n}/scratchpad/f")
    _git(home / "app", "worktree", "add", "-b", "t", str(home / "tmp/s/tree/wt"))
    _age(home / "tmp")
    _put(home / "tmp/s/new/scratchpad/deep/g")
    monkeypatch.setattr(st, "live_scratch", lambda: {"live"})
    assert _offered("scratch") == {"tmp/s/old"}


def test_failing_to_see_open_files_stops_everything(monkeypatch):
    monkeypatch.setattr(st, "_run", lambda *a, **k: "")
    with pytest.raises(RuntimeError):
        st.busy_paths()


def _scanned(ctx=None):
    ctx = ctx or st.context()
    g = {k: {"items": [], "size": 0, "kept": []} for k in st.GROUPS}
    for i in st._candidates(ctx):
        if st.why_keep(i, ctx) is None:
            g[i["group"]]["items"].append({**i, "id": st._id(i["path"]), "size": 1})
    return {"groups": g, "free": 0}


def test_clear_deletes_the_picked_items_and_rechecks_each(home, monkeypatch):
    monkeypatch.setattr(st, "_scan", _scanned())
    ids = {i["id"] for i in st._scan["groups"]["builds"]["items"]}
    assert st.valid("builds", list(ids))
    _put(home / "wt-two/touched-after-the-scan.txt")
    r = st.clear("builds", ids)
    assert r["n"] == 2 and {k["why"] for k in r["kept"]} == {"worked on today"}
    assert not (home / "wt-one/node_modules").exists()
    assert not (home / "wt-one/prog/target/debug").exists()
    assert (home / "wt-one/prog/target/deploy/prog-keypair.json").read_text() == "[1]"
    assert (home / "wt-one/.env").exists() and (home / "wt-one/a.txt").exists()
    assert (home / "wt-two/node_modules/pkg/index.js").exists()


def test_clear_does_not_follow_a_symlink_swapped_in_later(home, monkeypatch):
    monkeypatch.setattr(st, "_scan", _scanned())
    ids = {i["id"] for i in st._scan["groups"]["builds"]["items"]}
    _put(home / "precious/keep.txt")
    os.rename(home / "wt-one/node_modules", home / "moved")
    os.symlink(home / "precious", home / "wt-one/node_modules")
    _age(home / "wt-one")
    st.clear("builds", ids)
    assert (home / "precious/keep.txt").exists()


def test_only_ids_from_the_scan_are_accepted(home, monkeypatch):
    monkeypatch.setattr(st, "_scan", _scanned())
    good = st._scan["groups"]["builds"]["items"][0]["id"]
    assert st.valid("builds", [good])
    for g, ids in (("builds", []), ("builds", ["../x"]), ("builds", [good, "nope"]),
                   ("scratch", [good]), ("system", [good]), ("builds", good)):
        assert not st.valid(g, ids)


def test_a_worktree_path_never_reaches_the_phone_as_a_path_to_send(home, monkeypatch):
    monkeypatch.setattr(st, "_scan", {**_scanned(), "categories": []})
    items = st.state()["scan"]["groups"]["builds"]["items"]
    assert items and all("path" not in i for i in items)
    json.dumps(st.state())


def test_scan_stays_out_of_folders_macos_guards(tmp_path, monkeypatch):
    for d in ("code", "Documents", "Music", "Library/Caches", "Library/Mail", "Library/Containers"):
        (tmp_path / d).mkdir(parents=True)
    monkeypatch.setattr(st, "HOME", str(tmp_path))
    assert sorted(os.path.relpath(p, tmp_path) for p in st.open_folders()) == ["Library/Caches", "code"]


def test_a_stuck_disk_walk_ends_in_an_error(tmp_path, monkeypatch):
    real = subprocess.Popen
    monkeypatch.setattr(st, "STALL", 0.2)
    monkeypatch.setattr(st.subprocess, "Popen", lambda args, **kw: real(["sleep", "30"], **kw))
    with pytest.raises(RuntimeError, match="stuck"):
        st.measure([str(tmp_path)], [])
