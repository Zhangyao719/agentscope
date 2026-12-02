"""Meerkat thread and task persistence."""

import asyncio

from meerkat.surfaces.design_agent_compat.store import (
    MeerkatStore,
    TaskRecord,
)


def test_thread_owner_is_isolated(tmp_path):
    store = MeerkatStore(tmp_path / "meerkat.sqlite")

    asyncio.run(store.create_thread("shared-thread", "alice-session", "alice"))
    asyncio.run(store.create_thread("shared-thread", "bob-session", "bob"))

    alice = asyncio.run(store.get_thread("shared-thread", "alice"))
    bob = asyncio.run(store.get_thread("shared-thread", "bob"))
    carol = asyncio.run(store.get_thread("shared-thread", "carol"))

    assert alice is not None
    assert alice.session_id == "alice-session"
    assert bob is not None
    assert bob.session_id == "bob-session"
    assert carol is None

    reloaded = MeerkatStore(tmp_path / "meerkat.sqlite")

    assert asyncio.run(reloaded.get_thread("shared-thread", "alice")) == alice
    assert asyncio.run(reloaded.get_thread("shared-thread", "bob")) == bob


def test_same_thread_is_serial(tmp_path):
    store = MeerkatStore(tmp_path / "meerkat.sqlite")
    active = 0
    entered = asyncio.Event()
    release = asyncio.Event()

    async def use_thread() -> None:
        nonlocal active
        async with store.thread_lock("thread", "alice"):
            active += 1
            entered.set()
            await release.wait()
            active -= 1

    async def run() -> None:
        first = asyncio.create_task(use_thread())
        second = asyncio.create_task(use_thread())
        await entered.wait()
        await asyncio.sleep(0)
        assert active == 1
        assert not second.done()
        release.set()
        await asyncio.gather(first, second)

    asyncio.run(run())
    assert active == 0


def test_task_persists_across_store_reload(tmp_path):
    path = tmp_path / "meerkat.sqlite"
    store = MeerkatStore(path)
    task = TaskRecord(
        task_id="task",
        thread_id="thread",
        owner="alice",
        status="completed",
        payload={"message": "done"},
    )

    asyncio.run(store.save_task(task))
    reloaded = MeerkatStore(path)
    result = asyncio.run(reloaded.get_task("task", "alice"))

    assert result == task
    assert asyncio.run(reloaded.get_task("task", "bob")) is None
