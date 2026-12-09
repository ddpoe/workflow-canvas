"""Env-build job files: one build per env name, and builds a restart cut off.

Every registration that builds (``wfc register-env``, the canvas, an agent's
``register_env``) holds a job file, ``.wfc/runs/env-builds/<id>.json``
(:func:`wfc.layout.env_build_job_path`), from its claim to its end. The file
names the build's id (``envbuild-<uuid>``), the env, the process running it
(pid and that process's start time), its state, when it started, who started
it, what it builds from, and its log.

The files are the project's record of which builds run, so the
one-build-per-name rule holds whichever surface starts the build:
:func:`claim_build` refuses a second build of a name while another runs,
naming it (:class:`BuildRunning`). A job whose process is gone, while its file
still says running, reads as ``interrupted``: nothing was recorded, and it
blocks nothing.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from .. import layout

#: What every build id starts with; no pipeline id does.
BUILD_ID_PREFIX: Final = "envbuild-"
_BUILD_ID = re.compile(r"^envbuild-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

#: The states a job file holds. ``interrupted`` is never written: it is how a
#: ``running`` job whose process is gone reads.
RUNNING: Final = "running"
DONE: Final = "done"
FAILED: Final = "failed"
CANCELLED: Final = "cancelled"
INTERRUPTED: Final = "interrupted"

#: Seconds after which a claim lock is taken as left behind by a dead claim.
_CLAIM_LOCK_STALE_S: Final = 10.0

#: Seconds the OS may refuse the claim lock before the claim is refused
#: (Windows refuses a file whose removal is still pending).
_CLAIM_LOCK_DENIED_GRACE_S: Final = 2.0

logger = logging.getLogger(__name__)

#: Ends this process could not write into their job files, by build id: the
#: record of those builds until a later read writes them (one per failed
#: write; a process that ends takes them with it, and its builds then read
#: interrupted from their files).
_UNWRITTEN_ENDS: dict[str, EnvBuildJob] = {}
_UNWRITTEN_LOCK = threading.Lock()


def new_build_id() -> str:
    """Return a new build id, ``envbuild-<uuid4>``."""
    return f"{BUILD_ID_PREFIX}{uuid.uuid4()}"


def is_build_id(value: object) -> bool:
    """Say whether *value* is a build id (``envbuild-<uuid>``).

    Args:
        value: The candidate.

    Returns:
        ``True`` for ``envbuild-`` followed by a lowercase uuid.
    """
    return isinstance(value, str) and bool(_BUILD_ID.match(value))


@dataclass(frozen=True)
class EnvBuildJob:
    """One env build's job file.

    Attributes:
        id: The build id.
        name: The env being built.
        pid: The process running the build.
        pid_started: That process's start time (epoch seconds), so a reused
            pid is not taken for it; ``None`` when it could not be read.
        state: ``running``, ``done``, ``failed`` or ``cancelled`` as written;
            ``interrupted`` when read for a running job whose process is gone.
        started: When the build started, ISO 8601 UTC.
        started_by: Who started it (``wfc register-env``, ``the canvas``).
        source: What it builds from (``conda:tools``, ``--from x --backend uv``).
        log: The registration's log, or ``None``.
        ended: When it ended, ISO 8601 UTC, or ``None``.
        container: The image recorded, for a done build.
        message: The refusal or failure, for a build that ended without one.
    """

    id: str
    name: str
    pid: int
    pid_started: float | None
    state: str
    started: str
    started_by: str
    source: str
    log: str | None = None
    ended: str | None = None
    container: str | None = None
    message: str | None = None

    def describe(self) -> str:
        """Name the build as a refusal names it: when, who and from what.

        The text carries no build id: a refusal's text is shown to people
        word for word, and they know a build by when and where it started.
        The id travels in the structured fields (the job itself) for the
        callers that follow or cancel the build.
        """
        return (f"the build started {self.started} by {self.started_by}, "
                f"from {self.source}")


class BuildRunning(Exception):
    """A build of the env name is already running.

    The message names the running build without its id
    (:meth:`EnvBuildJob.describe`); the id is on :attr:`job`.

    Attributes:
        job: The running build.
    """

    def __init__(self, job: EnvBuildJob):
        super().__init__(
            f"env {job.name!r} is already being built: {job.describe()}. "
            f"Wait for it to end, or cancel it where it was started; "
            f"one env name builds once at a time.")
        self.job = job


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _process_start(pid: int) -> float | None:
    """Return a process's start time, or ``None`` when it is gone or unreadable."""
    import psutil

    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.Error, OSError, ValueError):
        return None


def _process_alive(pid: int, started: float | None) -> bool:
    """Say whether *pid* is still the process that wrote the job."""
    import psutil

    try:
        if not psutil.pid_exists(pid):
            return False
    except (psutil.Error, OSError, ValueError):
        return False
    if started is None:
        return True
    now_started = _process_start(pid)
    return now_started is not None and abs(now_started - started) < 1.0


def _write(project_dir: Path, job: EnvBuildJob) -> None:
    """Write a job file whole (a temp file renamed over it)."""
    path = layout.env_build_job_path(project_dir, job.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.part")
    temp.write_text(json.dumps(asdict(job), indent=2) + "\n", encoding="utf-8",
                    newline="\n")
    os.replace(temp, path)


def _as_read(job: EnvBuildJob) -> EnvBuildJob:
    """Turn a running job whose process is gone into an interrupted one."""
    if job.state == RUNNING and not _process_alive(job.pid, job.pid_started):
        return replace(job, state=INTERRUPTED,
                       message="interrupted: the process running the build "
                               "ended before it did; nothing was recorded")
    return job


def read_build(project_dir: Path, build_id: str) -> EnvBuildJob | None:
    """Read one build's job file.

    Args:
        project_dir: The project root.
        build_id: The build id.

    Returns:
        The job (``interrupted`` for a running one whose process is gone), or
        ``None`` when there is no such file or it cannot be read.
    """
    if not is_build_id(build_id):
        return None
    if (ended := _unwritten_end(project_dir, build_id)) is not None:
        return ended
    path = layout.env_build_job_path(project_dir, build_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        job = EnvBuildJob(**data)
    except (OSError, ValueError, TypeError):
        return None
    return _as_read(job)


def list_builds(project_dir: Path) -> list[EnvBuildJob]:
    """Read every job file, oldest first.

    Args:
        project_dir: The project root.

    Returns:
        The jobs, read as :func:`read_build` reads them.
    """
    folder = layout.env_builds_dir(project_dir)
    if not folder.is_dir():
        return []
    jobs = [job for path in folder.glob(f"{BUILD_ID_PREFIX}*.json")
            if (job := read_build(project_dir, path.stem)) is not None]
    return sorted(jobs, key=lambda job: (job.started, job.id))


def running_build_for(project_dir: Path, name: str) -> EnvBuildJob | None:
    """Return the running build of env *name*, or ``None``.

    Args:
        project_dir: The project root.
        name: The env name.

    Returns:
        The running job; an interrupted one does not count.
    """
    for job in list_builds(project_dir):
        if job.name == name and job.state == RUNNING:
            return job
    return None


class ClaimLockError(Exception):
    """The claim lock cannot be taken: the OS refuses it, not another claim.

    The message names the lock's path, so the refusal says where to look.
    """


@contextlib.contextmanager
def _claim_lock(project_dir: Path) -> Iterator[None]:
    """Hold the claim lock while a build checks its name and writes its file.

    Another claim holding the lock (the file exists) is waited for; a lock
    older than :data:`_CLAIM_LOCK_STALE_S` is taken as left by a dead claim
    and removed. The OS refusing the lock is not contention: it is retried
    for :data:`_CLAIM_LOCK_DENIED_GRACE_S` (Windows refuses a file while its
    removal is pending), then refused.

    Raises:
        ClaimLockError: The OS refused the lock past the grace, or a stale
            lock could not be removed.
    """
    lock = layout.env_build_claim_lock_path(project_dir)
    lock.parent.mkdir(parents=True, exist_ok=True)
    waited = time.monotonic()
    denied_since: float | None = None
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            denied_since = None
            if time.monotonic() - waited > _CLAIM_LOCK_STALE_S:
                try:
                    lock.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    raise ClaimLockError(
                        f"the env-build claim lock {lock} has been held for "
                        f"more than {_CLAIM_LOCK_STALE_S:.0f} s and cannot be "
                        f"removed ({exc.strerror or exc}); if no wfc command "
                        f"is registering an env, delete it and try again."
                    ) from exc
                waited = time.monotonic()
        except PermissionError as exc:
            now = time.monotonic()
            denied_since = now if denied_since is None else denied_since
            if now - denied_since > _CLAIM_LOCK_DENIED_GRACE_S:
                raise ClaimLockError(
                    f"the env-build claim lock {lock} cannot be created "
                    f"({exc.strerror or exc}); check that you can write to "
                    f"{lock.parent}."
                ) from exc
        time.sleep(0.02)
    try:
        yield
    finally:
        os.close(fd)
        with contextlib.suppress(OSError):
            lock.unlink()


def claim_build(project_dir: Path, *, name: str, source: str, started_by: str,
                build_id: str | None = None,
                log: Path | None = None) -> EnvBuildJob:
    """Claim the build of env *name*: refuse a second, else write the job file.

    Args:
        project_dir: The project root.
        name: The env name.
        source: What the build builds from, as the refusal names it.
        started_by: Who starts it.
        build_id: A caller-chosen build id, or ``None`` for a new one.
        log: The registration's log.

    Returns:
        The running job, written.

    Raises:
        BuildRunning: Another build of *name* is running.
        ClaimLockError: The claim lock cannot be taken (its path named).
        ValueError: *build_id* is not a build id, or a job file has it.
    """
    build_id = build_id or new_build_id()
    if not is_build_id(build_id):
        raise ValueError(f"{build_id!r} is not a build id (envbuild-<uuid>).")
    pid = os.getpid()
    with _claim_lock(project_dir):
        if layout.env_build_job_path(project_dir, build_id).exists():
            raise ValueError(f"build {build_id} already exists.")
        running = running_build_for(project_dir, name)
        if running is not None:
            raise BuildRunning(running)
        job = EnvBuildJob(id=build_id, name=name, pid=pid,
                          pid_started=_process_start(pid), state=RUNNING,
                          started=_now(), started_by=started_by, source=source,
                          log=None if log is None else str(log))
        _write(project_dir, job)
    return job


def finish_build(project_dir: Path, job: EnvBuildJob, state: str, *,
                 container: str | None = None,
                 message: str | None = None) -> EnvBuildJob:
    """Write a build's end into its job file.

    Args:
        project_dir: The project root.
        job: The running job.
        state: ``done``, ``failed`` or ``cancelled``.
        container: The image recorded, for ``done``.
        message: Why it ended without one, otherwise.

    Returns:
        The job as written.
    """
    ended = replace(job, state=state, ended=_now(), container=container,
                    message=message)
    try:
        _write(project_dir, ended)
    except OSError as exc:
        # The file still says running under this live process: keep the end
        # in this process, so the build reads ended and blocks no new build
        # of its name; each read tries the write again.
        logger.warning("env build %s ended %s, but its job file %s could not "
                       "be written: %s; this process keeps the end and writes "
                       "it when it can", job.id, state,
                       layout.env_build_job_path(project_dir, job.id), exc)
        with _UNWRITTEN_LOCK:
            _UNWRITTEN_ENDS[job.id] = ended
    return ended


def _unwritten_end(project_dir: Path, build_id: str) -> EnvBuildJob | None:
    """The end this process holds for a build whose job file it could not write.

    Tries the write again; once it lands the file is the record again.

    Returns:
        The ended job, or ``None`` when this process holds none.
    """
    with _UNWRITTEN_LOCK:
        ended = _UNWRITTEN_ENDS.get(build_id)
    if ended is None:
        return None
    try:
        _write(project_dir, ended)
    except OSError:
        return ended
    with _UNWRITTEN_LOCK:
        _UNWRITTEN_ENDS.pop(build_id, None)
    return ended
