"""Cross-process advisory locks for Meerkat threads."""

import asyncio
import hashlib
import time
from contextlib import asynccontextmanager
from pathlib import Path

try:
    import msvcrt
except ImportError:
    import fcntl

_WINDOWS = "msvcrt" in globals()


def lock_path(base: Path, owner: str, thread_id: str) -> Path:
    value = f"{len(owner)}:{owner}\0{len(thread_id)}:{thread_id}"
    name = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return base / "meerkat-locks" / f"{name}.lock"


def _acquire(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        handle.seek(0)
        if _WINDOWS:
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    return handle
                except OSError:
                    time.sleep(0.05)
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return handle
    except BaseException:
        handle.close()
        raise


def _release(handle) -> None:
    try:
        handle.seek(0)
        if _WINDOWS:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


@asynccontextmanager
async def thread_lock(base: Path, owner: str, thread_id: str):
    path = lock_path(base, owner, thread_id)
    handle = await asyncio.to_thread(_acquire, path)
    try:
        yield
    finally:
        await asyncio.to_thread(_release, handle)
