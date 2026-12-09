"""The lock file: one holder at a time, across processes and threads.

:func:`hold_lock_file` is the project's one lock across processes: a file
created exclusively, naming its holder by pid and creation time
(:class:`ProcessIdentity`, :func:`process_identity`), taken over only when
that holder is gone, and only by one waiter at a time. It needs no
dependency and works on Windows and POSIX alike. Its holders are the
pipeline record's read-modify-writes and close-out (Execution), the
draft-run store (Execution) and a sample's restore (``restore``).
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from axiom_annotations import task

from .replace import retry_while_held


@dataclass(frozen=True)
class ProcessIdentity:
    """One process, named so that a reused pid is never mistaken for it.

    Attributes:
        pid: The process id.
        created: The process's creation time as psutil reports it (seconds
            since the epoch), or None when it could not be read (the process
            was already gone).
    """

    pid: int
    created: float | None

    def to_json(self) -> dict[str, Any]:
        """The identity as the record stores it."""
        return {"pid": self.pid, "created": self.created}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ProcessIdentity:
        """Read an identity the record stored.

        Args:
            data: ``{"pid": int, "created": float | None}``.

        Returns:
            The identity.
        """
        created = data.get("created")
        return cls(pid=int(data["pid"]),
                   created=float(created) if created is not None else None)


def process_identity(pid: int) -> ProcessIdentity:
    """Name the live process ``pid`` by its pid and creation time.

    Args:
        pid: The process id.

    Returns:
        Its identity; ``created`` is None when psutil cannot see the process.
    """
    import psutil

    try:
        created: float | None = psutil.Process(pid).create_time()
    except (psutil.Error, ValueError, OSError):
        created = None
    return ProcessIdentity(pid=pid, created=created)


#: Seconds two readings of one process's creation time may differ by and
#: still name the same process (as the recovery's probe allows).
_LOCK_HOLDER_TOLERANCE_SECONDS = 1.0

#: Seconds a lock file naming no holder (its holder stopped between creating
#: it and writing its name into it) is waited on before it is taken.
_UNNAMED_LOCK_STALE_SECONDS = 30.0

#: How long a waiter sleeps between tries for a held lock file.
_LOCK_POLL_SECONDS = 0.02

_own_identity: ProcessIdentity | None = None


def _this_process() -> ProcessIdentity:
    """This process's identity, read once."""
    global _own_identity
    if _own_identity is None or _own_identity.pid != os.getpid():
        _own_identity = process_identity(os.getpid())
    return _own_identity


def _lock_holder_gone(lock: Path) -> bool:
    """Whether the process a lock file names is gone, so the lock may be taken.

    Args:
        lock: The lock file.

    Returns:
        True when the holder it names is no longer that live process (no
        process has its pid, or the pid now names another process), or when
        it names no holder and is older than ``_UNNAMED_LOCK_STALE_SECONDS``.
        False while the holder lives, and when the file is already gone.
    """
    try:
        holder: ProcessIdentity | None = ProcessIdentity.from_json(
            json.loads(lock.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        holder = None
    if holder is None or holder.created is None:
        try:
            return time.time() - lock.stat().st_mtime > _UNNAMED_LOCK_STALE_SECONDS
        except OSError:
            return False
    now = process_identity(holder.pid)
    return (now.created is None
            or abs(now.created - holder.created) > _LOCK_HOLDER_TOLERANCE_SECONDS)


def _unlink_lock(lock: Path) -> None:
    """Remove a lock file, retrying while another process holds it open.

    On Windows a file another process has open (a waiter reading who holds
    the lock) cannot be removed; the removal is retried while it is held
    (``retry_while_held``), as the record's own writes are, so a release
    never leaves the lock naming a holder that has moved on. A file already
    gone is left.

    Raises:
        PermissionError: The file was still held open after every retry.
    """
    retry_while_held(lambda: lock.unlink(missing_ok=True))


def _create_exclusive(path: Path) -> bool:
    """Create an empty file only if none exists; whether this call created it."""
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except (FileExistsError, PermissionError):
        return False
    return True


def _guard_is_stale(path: Path) -> bool:
    """Whether a takeover file is older than ``_UNNAMED_LOCK_STALE_SECONDS``.

    Args:
        path: The takeover file.

    Returns:
        True when it is that old; False when it is younger or already gone.
    """
    try:
        return time.time() - path.stat().st_mtime > _UNNAMED_LOCK_STALE_SECONDS
    except OSError:
        return False


def _remove_stale_guard(guard: Path) -> None:
    """Remove a takeover file whose waiter stopped inside it, claiming it first.

    Two waiters can judge the same takeover file stale. Each renames it to a
    name of its own before removing it, so only one claims it, and the
    claimed file is judged again: when another waiter removed the stale file
    and a third made a fresh one between the first judgement and the rename,
    the rename took that fresh file, which is put back (unless yet another
    takeover file has appeared meanwhile) instead of being removed.

    Args:
        guard: The takeover file a waiter could not create.
    """
    if not _guard_is_stale(guard):
        return
    claimed = guard.with_name(f"{guard.name}.{os.getpid()}.{time.monotonic_ns()}")
    try:
        os.rename(guard, claimed)
    except OSError:
        return  # another waiter claimed it first, or it is gone
    try:
        if not _guard_is_stale(claimed):
            try:
                os.link(claimed, guard)
            except OSError:
                pass  # a newer takeover file holds the name
        claimed.unlink(missing_ok=True)
    except OSError:
        pass


def _take_over_stale_lock(lock: Path) -> bool:
    """Remove a lock file whose holder is gone, one waiter at a time.

    Deciding that the holder is gone and removing the file are two steps, so
    two waiters could both decide, and the second could remove the lock the
    first has just taken. A takeover file beside the lock (created
    exclusively) lets one waiter at a time decide and remove; the decision is
    made again inside it, so a lock taken by another waiter in between is
    left. A takeover file older than ``_UNNAMED_LOCK_STALE_SECONDS`` (its
    waiter stopped inside it) is removed so the next waiter can try
    (``_remove_stale_guard``).

    Args:
        lock: The lock file a waiter found held.

    Returns:
        True when this waiter held the takeover file and decided (whether or
        not it removed the lock); False when another waiter holds the
        takeover file, so the caller should wait before trying again.
    """
    guard = lock.with_name(lock.name + ".takeover")
    if not _create_exclusive(guard):
        _remove_stale_guard(guard)
        return False
    try:
        if _lock_holder_gone(lock):
            try:
                _unlink_lock(lock)
            except PermissionError:
                pass  # still open elsewhere; the next try decides again
    finally:
        try:
            _unlink_lock(guard)
        except PermissionError:
            pass  # left to age out as a stale takeover file
    return True


@task(
    purpose="Hold a lock file across processes: create it exclusively naming "
            "this process, wait while another holder lives, remove it on leaving",
    inputs="lock: the lock file path (its folder must exist)",
    outputs="the lock held for the block",
    critical="A lock is taken over only when the holder it names is gone (no "
             "live process with that pid and creation time); one waiter at a "
             "time decides and removes it, so two waiters never both take it",
)
@contextmanager
def hold_lock_file(lock: Path) -> Iterator[None]:
    """Hold a lock file: one holder at a time, across processes and threads.

    The lock is the file's existence, created exclusively, so it needs no
    dependency and works on Windows and POSIX alike. The file names its
    holder by pid and creation time; a waiter takes over a lock whose holder
    is gone (a process that stopped while holding it), never one whose
    holder lives, however long it has waited, and only one waiter at a time
    does so (``_take_over_stale_lock``). Windows refuses to create a file
    another process is deleting; that is waited out like a held lock. The
    lock is not re-entrant: a holder that asks again waits on itself.

    Args:
        lock: The lock file; its folder must exist.

    Yields:
        Nothing; the lock is held until the block ends.

    Raises:
        FileNotFoundError: The lock file's folder does not exist (or was
            removed while this caller waited).
    """
    payload = json.dumps(_this_process().to_json()).encode("utf-8")
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_holder_gone(lock) and _take_over_stale_lock(lock):
                continue
            time.sleep(_LOCK_POLL_SECONDS)
            continue
        except PermissionError:
            # Windows refuses to create a file another process is deleting.
            time.sleep(_LOCK_POLL_SECONDS)
            continue
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        break
    try:
        yield
    finally:
        _unlink_lock(lock)


__all__ = ["ProcessIdentity", "hold_lock_file", "process_identity"]
