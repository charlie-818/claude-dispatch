"""A tab that opened must never be reported as missing because a refresh was already running."""
import asyncio
import importlib
import sys

import pytest

import server


@pytest.fixture(scope="module")
def iterm2():
    """The real library: conftest puts a stub in its place for everything else."""
    ours = lambda: [m for m in sys.modules if m.split(".")[0] == "iterm2"]
    stub = {m: sys.modules.pop(m) for m in ours()}
    try:
        yield importlib.import_module("iterm2")
    finally:
        for m in ours():
            del sys.modules[m]
        sys.modules.update(stub)


@pytest.fixture
def app(monkeypatch, iterm2):
    """The library's own App over a fake iTerm that answers slowly, with what was open when asked."""
    tabs = ["S0"]

    async def listing(_conn):
        listing.calls += 1
        if listing.fail:
            listing.fail -= 1
            raise RuntimeError("rpc")
        m = iterm2.api_pb2.ServerOriginatedMessage()
        w = m.list_sessions_response.windows.add(window_id="W")
        for sid in tabs:
            link = w.tabs.add(tab_id="T" + sid).root.links.add()
            link.session.unique_identifier = sid
        await asyncio.sleep(0.02)
        return m
    listing.calls = listing.fail = 0
    monkeypatch.setattr(iterm2.rpc, "async_list_sessions", listing)
    a = iterm2.App(None, [], [])
    a.nested = 0

    async def focus():                     # focus on an unknown tab makes the library refresh again
        if a.nested:
            a.nested -= 1
            await a.async_refresh()
    a.async_refresh_focus = focus
    a.tabs, a.listing = tabs, listing
    return a


async def opened_while_refreshing(a):
    busy = asyncio.create_task(a.async_refresh())
    await asyncio.sleep(0.005)
    a.tabs.append("NEW")                   # opens after that refresh asked
    tab = await a.window_delegate_get_tab_with_session_id("NEW")
    split = await a.session_delegate_create_session("NEW")
    await busy
    return tab, split


def test_the_library_alone_loses_the_tab(app):
    """If this fails the library fixed it, and wait_for_refresh can go."""
    assert asyncio.run(opened_while_refreshing(app))[0] is None


def test_a_tab_opened_during_a_refresh_is_found(app):
    server.wait_for_refresh(app)
    tab, split = asyncio.run(opened_while_refreshing(app))
    assert tab.tab_id == "TNEW" and split.session_id == "NEW"
    assert tab.current_session is None     # iTerm has not reported focus on it yet
    assert server._first_session(tab).session_id == "NEW"
    assert server._first_session(None) is None


def test_callers_share_one_refresh(app):
    async def t():
        server.wait_for_refresh(app)
        first = asyncio.create_task(app.async_refresh())
        await asyncio.sleep(0.005)
        await asyncio.gather(first, *[app.async_refresh() for _ in range(20)])
        assert app.listing.calls == 2
    asyncio.run(t())


def test_a_nested_refresh_does_not_hang(app):
    async def t():
        server.wait_for_refresh(app)
        app.nested = 1
        await asyncio.wait_for(app.async_refresh(), 2)
        assert app.listing.calls == 1
    asyncio.run(t())


def test_a_failed_or_cancelled_refresh_does_not_block_the_next(app):
    async def t():
        server.wait_for_refresh(app)
        app.listing.fail = 1
        bad = asyncio.create_task(app.async_refresh())
        await asyncio.sleep(0)
        good = asyncio.create_task(app.async_refresh())
        with pytest.raises(RuntimeError):
            await bad
        await good
        assert app.listing.calls == 2
        cut = asyncio.create_task(app.async_refresh())
        await asyncio.sleep(0.005)
        cut.cancel()
        await asyncio.wait_for(app.async_refresh(), 2)
        assert app.get_session_by_id("S0")
    asyncio.run(t())
