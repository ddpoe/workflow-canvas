"""Dead or alive, the close-out and the cancel of a recorded pipeline.

A pipeline is **alive** while its record's owning process (the one running
``run_pipeline``) is still that same live process, while its recorded engine
is, or while one of its running rows' heartbeats moves. Otherwise it is
**dead**, once one stall window (the claim's ``STALL_WINDOW_SECONDS``) has
passed on this process's monotonic clock since it was first looked at. A
process whose pid is live but whose creation time differs is another process
that reused the pid: it counts as gone, and it is never killed. A pipeline
with no record is judged by its heartbeats alone; a running row with no
heartbeat counts as still. ``judge_liveness`` is that rule over plain values;
``probe_process`` and ``HeartbeatSampler`` read its inputs; ``assess_pipeline``
puts them together for one pipeline.

``close_out_pipeline`` ends a dead pipeline: its running rows fail with
"Interrupted: the server stopped", the pipeline-end walk gives every target
still without a row its reason (``upstream_failed`` below a failed run,
otherwise ``interrupted``), Storage releases what the pipeline held, the
record goes, and the pipeline's status and end are stored once the record is
gone. When the record says a cancel was asked for, the user's reason wins:
the running rows are cancelled for the user and the walk says ``user``.

``cancel_recorded_pipeline`` is the one way a pipeline is cancelled through
its record: it sets the record's cancel flag, kills the engine's process tree
when its identity matches, and cancels the running rows; when the owner is
still alive its own end steps then walk with ``user``, and when it is gone
this operation closes the pipeline out with ``user`` itself. Never two walks.

Both take plain values (a project root, a pipeline id) and are idempotent.
They are serialised per pipeline across processes by the close-out lock file
beside the pipeline record (``close_out_lock``), so ``wfc cancel`` in a
terminal and the canvas server's recovery never both walk one pipeline: one
walk, one release, one record removal. The cancel sets its flag before it
waits for the lock, so a close-out that holds the lock reads the flag and the
cancel's reason wins whichever takes the lock first.
"""
from __future__ import annotations

import enum
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from axiom_annotations import AutoStep, Step, task, workflow
from sqlmodel import select

from .. import layout
from ..orchestration import (
    ENGINE_LOCK_NO_RECORD_LINE,
    ENGINE_LOCK_REFUSAL_NO_RECORD,
    EngineLocks,
    EngineStart,
    could_be_engine_name,
    engine_lock_left_line,
    engine_lock_refusal_left,
    engine_lock_refusal_unreleased,
    engine_lock_release_failed_line,
    is_engine_command,
    read_engine_locks,
    recorded_engine,
    remove_engine_locks,
    unreadable_process,
    unrecorded_engine_process,
)
from ..orchestration import (
    ENGINE_LOCK_RELEASED_LINE as ENGINE_LOCK_RELEASED_LINE,
)
from ..persistence import (
    CANCEL_REASON_INTERRUPTED,
    Run,
    get_session,
)
from ..storage import end_pipeline_samples, release_finished_runs
from ..storage.lock_file import ProcessIdentity, hold_lock_file, process_identity
from . import claim as _claim
from . import engine_ledger as _ledger
from .lifecycle import _write_cancelled_rows, cancel_pipeline, fail_pipeline
from .pipeline_outcome import (
    CANCELLED_BEFORE_LAUNCH_REASON,
    keep_launch_ending,
    store_pipeline_outcome,
)
from .pipeline_record import (
    PipelineRecord,
    is_pipeline_id,
    read_pipeline_record,
    remove_pipeline_record,
    request_cancel,
)

#: The error message of a run a close-out failed: it was running when the
#: server (or the CLI process) running its pipeline stopped.
INTERRUPTED_RUN_MESSAGE = "Interrupted: the server stopped"

#: Seconds two readings of one process's creation time may differ by and
#: still name the same process (a platform may derive the time from a boot
#: time it re-reads); a pid reused this close to its predecessor's start is
#: not a case a pipeline meets.
CREATED_TOLERANCE_SECONDS = 1.0

#: Seconds the kill waits for a terminated process tree before killing what
#: is left of it.
_TERMINATE_GRACE_SECONDS = 2.0


class UnknownPipelineError(LookupError):
    """The pipeline has no record and no running row: there is nothing to cancel."""


class ProcessState(enum.Enum):
    """What became of a recorded process."""

    #: The recorded process is still running.
    ALIVE = "alive"
    #: No process has the recorded pid (or its creation time cannot be read).
    GONE = "gone"
    #: Another process has the recorded pid: its creation time differs.
    REUSED = "reused"
    #: No process was recorded (no record, or no engine yet).
    UNKNOWN = "unknown"


class Verdict(enum.Enum):
    """Whether a pipeline is still being run."""

    #: Its owner or engine is alive, or a running row's heartbeat moved.
    ALIVE = "alive"
    #: Nothing is running it, and one stall window has passed.
    DEAD = "dead"
    #: Nothing shows it alive yet, but the window has not passed.
    UNDECIDED = "undecided"


def probe_process(identity: ProcessIdentity | None) -> ProcessState:
    """Find out what became of a recorded process.

    Args:
        identity: The process as the record names it, or None when nothing
            was recorded.

    Returns:
        ``UNKNOWN`` for no identity; ``GONE`` when the recorded creation
        time is unknown or no live process has the pid; ``REUSED`` when the
        live process with the pid was created at another time; ``ALIVE``
        otherwise.
    """
    if identity is None:
        return ProcessState.UNKNOWN
    if identity.created is None:
        return ProcessState.GONE
    now = process_identity(identity.pid)
    if now.created is None:
        return ProcessState.GONE
    if abs(now.created - identity.created) > CREATED_TOLERANCE_SECONDS:
        return ProcessState.REUSED
    return ProcessState.ALIVE


def process_ended(identity: ProcessIdentity | None) -> bool:
    """Whether a recorded process is known to have ended.

    The one reading of "a dead try's step": the leftovers search
    (:func:`wfc.execution.readiness.run_liveness`) and the draft-run store
    (:func:`wfc.execution.draft.draft_run_in_progress`) both ask it of a
    running draft step's recorded process.

    Args:
        identity: The process as the record names it, or None when nothing
            was recorded.

    Returns:
        True when the process is gone or its pid now names another process;
        False when it is alive or nothing was recorded (not known ended).
    """
    return probe_process(identity) in (ProcessState.GONE, ProcessState.REUSED)


@task(purpose="The dead-or-alive rule: a pipeline is alive while its owner or "
              "its engine is that same live process, or while a running row's "
              "heartbeat moves; otherwise it is dead once the stall window has "
              "passed, and undecided before",
      inputs="the owner's and the engine's process state, whether a heartbeat "
             "moved, whether the pipeline has running rows, whether the window "
             "has passed",
      outputs="Verdict: alive, dead or undecided",
      critical="a reused pid and an unknown process count as gone; a heartbeat "
               "counts only on a running row")
def judge_liveness(owner: ProcessState, engine: ProcessState, *,
                   heartbeat_moved: bool, has_running_rows: bool,
                   window_passed: bool) -> Verdict:
    """Decide whether a pipeline is still being run.

    Args:
        owner: What became of the record's owning process (``UNKNOWN`` for
            a pipeline with no record).
        engine: What became of the record's engine process.
        heartbeat_moved: Whether a running row's heartbeat moved since the
            last look.
        has_running_rows: Whether the pipeline has a running row.
        window_passed: Whether one stall window has passed with nothing
            moving.

    Returns:
        The verdict.
    """
    if ProcessState.ALIVE in (owner, engine):
        return Verdict.ALIVE
    if has_running_rows and heartbeat_moved:
        return Verdict.ALIVE
    return Verdict.DEAD if window_passed else Verdict.UNDECIDED


@dataclass(frozen=True)
class HeartbeatReading:
    """One look at a pipeline's running rows.

    Attributes:
        has_running_rows: Whether the pipeline has a running row.
        moved: Whether a running row's heartbeat differs from the last look
            (a row first seen running with a heartbeat counts as moving).
        window_passed: Whether one stall window has passed since the
            heartbeats last moved (or since the first look).
    """

    has_running_rows: bool
    moved: bool
    window_passed: bool


@dataclass
class _Watch:
    beats: dict[int, int | None]
    still_since: float


@dataclass
class HeartbeatSampler:
    """Watches pipelines' running-row heartbeats for movement.

    Only movement counts: each change restarts the pipeline's still timer,
    which runs on this process's monotonic clock, so no clock is compared
    between writers. A running row with no heartbeat never moves.

    Attributes:
        window: The stall window in seconds; the claim's
            ``STALL_WINDOW_SECONDS`` (read at each look) when None.
        clock: The monotonic clock.
    """

    window: float | None = None
    clock: Callable[[], float] = time.monotonic
    _watches: dict[str, _Watch] = field(default_factory=dict)

    def observe(self, pipeline_id: str) -> HeartbeatReading:
        """Look at a pipeline's running rows now.

        Args:
            pipeline_id: The pipeline.

        Returns:
            What this look saw.
        """
        with get_session() as session:
            rows = session.exec(
                select(Run.id, Run.heartbeat)
                .where(Run.pipeline_id == pipeline_id)
                .where(Run.status == "running")
            ).all()
        beats = {int(run_id): beat for run_id, beat in rows}
        now = self.clock()
        window = self.window if self.window is not None else _claim.STALL_WINDOW_SECONDS
        watch = self._watches.get(pipeline_id)
        if watch is None:
            self._watches[pipeline_id] = _Watch(beats=beats, still_since=now)
            return HeartbeatReading(bool(beats), False, window <= 0)
        moved = any(
            beat is not None and (run_id not in watch.beats or watch.beats[run_id] != beat)
            for run_id, beat in beats.items())
        watch.beats = beats
        if moved:
            watch.still_since = now
        return HeartbeatReading(bool(beats), moved, now - watch.still_since >= window)

    def forget(self, pipeline_id: str) -> None:
        """Stop watching a pipeline (it ended, or was closed out).

        Args:
            pipeline_id: The pipeline.
        """
        self._watches.pop(pipeline_id, None)


def assess_pipeline(project_root: Path | str, pipeline_id: str,
                    sampler: HeartbeatSampler) -> Verdict:
    """Judge one pipeline dead or alive now.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.
        sampler: The sampler watching it since the first look.

    Returns:
        The verdict of :func:`judge_liveness` over the record's owner and
        engine and the sampler's reading.
    """
    record = read_pipeline_record(project_root, pipeline_id)
    reading = sampler.observe(pipeline_id)
    return judge_liveness(
        probe_process(record.owner if record else None),
        probe_process(record.engine if record else None),
        heartbeat_moved=reading.moved,
        has_running_rows=reading.has_running_rows,
        window_passed=reading.window_passed,
    )


class KillOutcome(enum.Enum):
    """What a kill of a recorded process's tree came to.

    Not a truth value: a caller names the outcome it means, because a
    refused kill and a process already gone call for different actions.
    """

    #: The tree was terminated or killed without an error.
    KILLED = "killed"
    #: Nothing to kill: no process was recorded, it is gone, or its pid now
    #: names another process.
    NOT_RUNNING = "not_running"
    #: The kill met an error (access denied, say): the tree may still run.
    REFUSED = "refused"

    def __bool__(self) -> bool:
        raise TypeError("KillOutcome is not a truth value; compare it with "
                        "KillOutcome.KILLED, NOT_RUNNING or REFUSED")


@task(purpose="Kill a recorded process and its descendants, only when the live "
              "process with its pid is the one recorded: terminate the tree, "
              "then kill what is left after a grace period",
      inputs="the recorded process identity",
      outputs="KillOutcome: killed; not running (gone, never recorded, or the "
              "pid now names another process); or refused (the kill met an "
              "error, and the tree may still run)",
      critical="a pid whose creation time differs is never touched; a kill "
               "error is printed and contained, never raised, and is never "
               "read as a process already gone")
def kill_process_tree(identity: ProcessIdentity | None) -> KillOutcome:
    """Kill a recorded process's tree when the process is still the one recorded.

    A process that vanishes during the kill is skipped. Any other error the
    kill meets (access denied, say) is printed, the rest of the tree is
    still tried, and the answer is ``REFUSED``: the tree may not be dead.

    Args:
        identity: The process as recorded, or None.

    Returns:
        ``KILLED`` when the tree was terminated or killed without an error,
        ``NOT_RUNNING`` when there was nothing to kill, ``REFUSED`` when the
        kill met an error.
    """
    import psutil

    if probe_process(identity) is not ProcessState.ALIVE:
        return KillOutcome.NOT_RUNNING
    assert identity is not None
    errors: list[str] = []

    def _signal(proc, how: str) -> None:
        try:
            getattr(proc, how)()
        except psutil.NoSuchProcess:
            pass
        except psutil.Error as exc:
            errors.append(f"{how} {proc.pid}: {exc!r}")

    try:
        parent = psutil.Process(identity.pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return KillOutcome.NOT_RUNNING
    except psutil.Error as exc:
        print(f"[kill] could not read process {identity.pid}'s tree: {exc!r}",
              file=sys.stderr)
        return KillOutcome.REFUSED
    procs = [*children, parent]
    for proc in procs:
        _signal(proc, "terminate")
    try:
        _, alive = psutil.wait_procs(procs, timeout=_TERMINATE_GRACE_SECONDS)
        for proc in alive:
            _signal(proc, "kill")
        psutil.wait_procs(alive, timeout=_TERMINATE_GRACE_SECONDS)
    except psutil.Error as exc:
        errors.append(f"wait: {exc!r}")
    if errors:
        print(f"[kill] killing process {identity.pid}'s tree met errors: "
              f"{'; '.join(errors)}", file=sys.stderr)
        return KillOutcome.REFUSED
    return KillOutcome.KILLED


_locks: dict[str, threading.RLock] = {}
_depths: dict[str, int] = {}
_locks_guard = threading.Lock()


@task(
    purpose="Serialise the close-out, the cancel and the owner's record "
            "removal of one pipeline, across threads (a re-entrant lock) and "
            "processes (the close-out lock file)",
    inputs="project_root, pipeline_id",
    outputs="the lock held for the block",
    critical="The lock file is taken over only when the process holding it is "
             "gone; a run dir this call made is removed again when empty, and a "
             "waiter whose run dir was removed that way makes it again",
)
@contextmanager
def close_out_lock(project_root: Path | str, pipeline_id: str) -> Iterator[None]:
    """Hold the lock that serialises the close-out and the cancel of one pipeline.

    Across processes it is the close-out lock file beside the pipeline record
    (Layout's ``pipeline_close_out_lock_path``), so ``wfc cancel`` in a
    terminal and the canvas server's recovery never walk one pipeline at the
    same time. Within this process a re-entrant lock stands in front of it:
    threads queue on it, and the cancel closes the pipeline out while it
    holds the lock. A pipeline's owner takes it to remove the record
    (``run_pipeline``), so a cancel under way finishes with the running rows
    first. A missing run dir is made for the lock file and removed
    again when it is left empty; a waiter in another process whose run dir
    was removed that way while it waited makes it again. An id that is not a
    pipeline id never forms a path and is locked within this process only.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Yields:
        Nothing; the lock is held until the block ends.
    """
    root = Path(project_root)
    key = f"{root.resolve()}::{pipeline_id}"
    with _locks_guard:
        lock = _locks.setdefault(key, threading.RLock())
    with lock:
        depth = _depths.get(key, 0)
        _depths[key] = depth + 1
        try:
            if depth or not is_pipeline_id(pipeline_id):
                yield
            else:
                run_dir = layout.pipeline_run_dir(root, pipeline_id)
                held = ExitStack()
                while True:
                    made = not run_dir.is_dir()
                    run_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        held.enter_context(hold_lock_file(
                            layout.pipeline_close_out_lock_path(root, pipeline_id)))
                    except FileNotFoundError:
                        # The holder this caller waited on (another process)
                        # removed the run dir it had made; make it again.
                        continue
                    break
                try:
                    with held:
                        yield
                finally:
                    if made:
                        try:
                            run_dir.rmdir()
                        except OSError:
                            pass
        finally:
            if depth:
                _depths[key] = depth
            else:
                _depths.pop(key, None)


@dataclass(frozen=True)
class EngineLockOutcome:
    """What became of the engine's lock in a project.

    Attributes:
        present: Whether a lock was there when it was looked at.
        released: Whether it was released.
        running: Who may still be running an engine in the project, in
            Orchestration's words (a pipeline's engine on record, here or on
            another machine; an engine process nothing on record names; a
            process that cannot be read), so the lock was left alone; None
            otherwise.
        no_record: Whether the lock was left alone because a lock file names
            no wfc pipeline, names several or cannot be read, or names a
            pipeline with no engine on record for the project.
        error: Why the release failed, or None.
    """

    present: bool
    released: bool = False
    running: str | None = None
    no_record: bool = False
    error: str | None = None

    @property
    def refusal(self) -> str | None:
        """The failure's first line should an engine now fail on this lock.

        Returns:
            Orchestration's words for a lock that was left alone or could
            not be released; None when no lock stays that wfc knows of.
        """
        if self.running is not None:
            return engine_lock_refusal_left(self.running)
        if self.no_record:
            return ENGINE_LOCK_REFUSAL_NO_RECORD
        if self.error is not None:
            return engine_lock_refusal_unreleased(self.error)
        return None


def _process_table():
    """Every process on this machine, as ``psutil.Process`` objects."""
    import psutil

    return psutil.process_iter()


def _recorded_engine_alive(entry: _ledger.EngineEntry,
                           here: _ledger.RunsWhere) -> bool:
    """Whether the engine of an entry judged from here is still running.

    A system that works a process's creation time out from its boot time
    reports both differently after its clock is corrected, so the creation
    time alone could make a live engine read as gone. The time between boot
    and creation does not move with the clock; a match on either one counts.
    A mistaken match says alive, which leaves the lock where it is.

    Args:
        entry: An entry written here or at an earlier boot of this machine.
        here: The mark of where this process runs.

    Returns:
        True when a live process has the recorded pid and either its
        creation time is the recorded one within
        :data:`CREATED_TOLERANCE_SECONDS`, or its creation follows this
        boot by what the recorded creation followed the recorded boot,
        within the ledger's boot tolerance. False when no creation time was
        recorded, no live process has the pid, or neither time agrees.
    """
    recorded = entry.engine
    if recorded.created is None:
        return False
    now = process_identity(recorded.pid)
    if now.created is None:
        return False
    if abs(now.created - recorded.created) <= CREATED_TOLERANCE_SECONDS:
        return True
    since_boot_then = recorded.created - entry.where.booted
    since_boot_now = now.created - here.booted
    return (abs(since_boot_now - since_boot_then)
            <= _ledger.BOOT_TOLERANCE_SECONDS)


def _recorded_engine_running(entries: list[_ledger.EngineEntry],
                             here: _ledger.RunsWhere | None = None) -> str | None:
    """Name an engine on record that is not known to be gone, if there is one.

    An entry is judged by its engine process alone. One written elsewhere
    (another machine, a Linux subsystem, a container, another process table)
    cannot be judged from here and counts as running; one from here, in
    this boot or an earlier one, counts while its engine is alive by
    :func:`_recorded_engine_alive`.

    Args:
        entries: The entries to judge.
        here: The mark of where this process runs; read now when None.

    Returns:
        Orchestration's words for the first entry not known to be gone: its
        pipeline alone when it is from here, with the machine's name and
        system when it is from elsewhere; None when every engine is gone.
    """
    if here is None:
        here = _ledger.where_this_runs()
    for entry in entries:
        if entry.where.written(here) is _ledger.Written.ELSEWHERE:
            there = entry.where
            return recorded_engine(
                entry.pipeline_id, there.machine, there.system,
                same_place=(there.machine == here.machine
                            and there.system == here.system))
        if _recorded_engine_alive(entry, here):
            return recorded_engine(entry.pipeline_id)
    return None


def _gone_here(entry: _ledger.EngineEntry, here: _ledger.RunsWhere) -> bool:
    """Whether an entry was written here and its engine is gone."""
    return (entry.where.written(here) is _ledger.Written.HERE
            and not _recorded_engine_alive(entry, here))


def _engine_process_in(root: Path) -> str | None:
    """Name a live process that may be an engine working in the project.

    A process counts when its command line is the engine's (Orchestration's
    ``is_engine_command``), or when its command line cannot be read and its
    name could be an engine's (Orchestration's ``could_be_engine_name``),
    and its working directory is the project root or cannot be read.
    """
    import psutil

    here = os.path.normcase(os.path.realpath(root))
    for proc in _process_table():
        try:
            if proc.pid == os.getpid():
                continue
            try:
                readable = is_engine_command(proc.cmdline())
                who = unrecorded_engine_process(proc.pid)
            except psutil.AccessDenied:
                readable = could_be_engine_name(proc.name())
                who = unreadable_process(proc.pid)
            if not readable:
                continue
        except psutil.Error:
            # Gone, or not even its name can be read: not known to be an engine.
            continue
        try:
            cwd = proc.cwd()
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError):
            return who
        if not cwd or os.path.normcase(os.path.realpath(cwd)) == here:
            return who
    return None


@contextmanager
def _engine_start_lock(root: Path) -> Iterator[None]:
    """Hold the project-wide lock around the engine's lock and an engine start."""
    lock = layout.engine_start_lock_path(root)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with hold_lock_file(lock):
        yield


def _drop_entries(root: Path, dropped: list[_ledger.EngineEntry]) -> None:
    """Take entries off the ledger; a ledger that cannot be written stays.

    An entry that stays can release nothing by itself: a lock is matched only
    by the pipeline its own files name.
    """
    try:
        _ledger.drop_engine_entries(root, dropped)
    except OSError as exc:
        print(f"[engine-lock] could not write the record of engine starts: "
              f"{exc}", file=sys.stderr)


def _stop_pipeline_containers(root: Path, pipeline_id: str) -> None:
    """Stop a pipeline's labelled step containers; a stop that cannot finish is printed."""
    from ..environments import container_labels, stop_containers

    try:
        stopped = stop_containers(container_labels(root, pipeline_id=pipeline_id))
        if stopped.error is not None:
            print(f"[engine-lock] pipeline {pipeline_id}'s containers may "
                  f"still be running: {stopped.error}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - best-effort, as at the cancel
        print(f"[engine-lock] stopping pipeline {pipeline_id}'s containers "
              f"raised: {exc}", file=sys.stderr)


def _hold_back(locks: EngineLocks, entries: list[_ledger.EngineEntry],
               here: _ledger.RunsWhere, root: Path) -> EngineLockOutcome | None:
    """Why the lock files read may not be removed, or None when they may.

    They may only when every one names exactly one wfc pipeline, every
    pipeline named has entries and each was written here and its engine is
    gone, and no live process that may be an engine works in the project.
    """
    if not locks.all_attributed:
        return EngineLockOutcome(present=True, no_record=True)
    named = [e for e in entries if e.pipeline_id in locks.pipelines]
    if {e.pipeline_id for e in named} != set(locks.pipelines):
        return EngineLockOutcome(present=True, no_record=True)
    running = _recorded_engine_running(named, here) or _engine_process_in(root)
    if running is not None:
        return EngineLockOutcome(present=True, running=running)
    return None


def _release_if_idle(root: Path) -> EngineLockOutcome:
    """The release itself; the caller holds the project-wide lock."""
    locks = read_engine_locks(root)
    entries = _ledger.read_engine_entries(root)
    here = _ledger.where_this_runs()
    if locks.all_read:
        # Housekeeping: an engine that ran here and is gone, whose pipeline
        # no lock file names, left nothing for its entry to explain.
        _drop_entries(root, [e for e in entries
                             if e.pipeline_id not in locks.mentioned
                             and _gone_here(e, here)])
    if not locks.present:
        return EngineLockOutcome(present=False)
    held = _hold_back(locks, entries, here, root)
    if held is not None:
        return held
    # A step's container outlives the engine that started it and may still
    # be writing: stop each named pipeline's before its lock goes.
    for pipeline_id in locks.pipelines:
        _stop_pipeline_containers(root, pipeline_id)
    left = remove_engine_locks(locks)
    if left:
        error = "; ".join(left)
        print(engine_lock_release_failed_line(error), file=sys.stderr)
        return EngineLockOutcome(present=True, error=error)
    _drop_entries(root, [e for e in entries if e.pipeline_id in locks.pipelines])
    print(ENGINE_LOCK_RELEASED_LINE)
    return EngineLockOutcome(present=True, released=True)


def _release_failed(exc: BaseException) -> EngineLockOutcome:
    """Print a release that failed; it is never raised."""
    print(engine_lock_release_failed_line(exc), file=sys.stderr)
    return EngineLockOutcome(present=True, error=str(exc))


@task(purpose="Remove the engine's lock files in a project only when every "
              "lock file present is read and names exactly one wfc pipeline, "
              "every pipeline named has its entries on the ledger of engine "
              "starts written here with their engines gone, and no live "
              "process that may be an engine works in the project; then "
              "stop those pipelines' labelled step containers, remove "
              "exactly the files read, each while it is unchanged, and drop "
              "those pipelines' entries; otherwise remove nothing and say "
              "why. Each look also drops an entry written here whose engine "
              "is gone and whose pipeline no lock file names",
      inputs="project root",
      outputs="EngineLockOutcome: released, left alone (for whom, or for want "
              "of a record), or failed",
      critical="Under the project-wide engine-start lock, which every engine "
               "start holds too. That lock excludes starts in one process "
               "table only, and two process tables can overwrite each "
               "other's ledger write: an entry so lost makes its pipeline's "
               "lock read as one wfc has no record of, and it is left alone. "
               "A lock file is matched only by the pipeline its own contents "
               "name, never by the ledger alone. An entry written elsewhere "
               "or whose engine is alive is never dropped. An entry is "
               "judged by its engine process, never by the pipeline's owner. "
               "A process whose command line cannot be read counts as a "
               "possible engine when it is named like one or like a Python "
               "interpreter; one whose working directory cannot be read "
               "counts as working here. Never raises: a failure is printed. "
               "Nothing done under the lock waits on another wfc lock")
def release_idle_engine_lock(project_root: Path | str) -> EngineLockOutcome:
    """Remove the engine's lock files if they name only pipelines wfc has on record here as gone.

    Asked when a pipeline ends (by its owner, or by the close-out when the
    owner is gone). Reading and removing the lock files is Orchestration's;
    one line is printed when a lock was released, and one on stderr when
    the removal failed. A lock that is left alone prints nothing here: the
    next launch says why.

    Args:
        project_root: The wfc project root.

    Returns:
        What became of the lock.
    """
    root = Path(project_root)
    try:
        with _engine_start_lock(root):
            return _release_if_idle(root)
    except Exception as exc:  # noqa: BLE001 - best-effort, as every ending
        return _release_failed(exc)


@task(purpose="Start an engine with the project's engine lock settled: hold "
              "the project-wide engine-start lock, remove the lock files a "
              "gone engine of wfc's left when the release's rule allows it, "
              "keep holding until the engine process exists, and put that "
              "process on record",
      inputs="project root, the launching pipeline's id",
      outputs="Orchestration's EngineStart for the block: the failure's first "
              "line should the engine fail on a lock that stayed, and the "
              "call that records the engine process",
      critical="Never refuses and never raises: a lock that stays is left to "
               "the engine and one line says why; an entry that cannot be "
               "written is printed. The entry is written while the lock is "
               "held, a read of what is on disk, changed and written back. "
               "The engine-start lock excludes starts in one process table "
               "only: across process tables two starts can overlap and "
               "overwrite each other's entry, and a lost entry leaves its "
               "pipeline's lock alone. No entry is dropped for want of a "
               "lock")
@contextmanager
def engine_start(project_root: Path | str, pipeline_id: str) -> Iterator[EngineStart]:
    """Hold the engine-start lock while an engine process is started.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline being launched.

    Yields:
        The start's :class:`~wfc.orchestration.EngineStart`; start the
        engine process inside the block and call its ``started`` with the
        process's id.
    """
    root = Path(project_root)

    def _record(pid: int) -> None:
        try:
            _ledger.add_engine_entry(root, pipeline_id, int(pid))
        except Exception as exc:  # noqa: BLE001 - the launch goes on
            print(f"[run_pipeline] could not put the engine process on "
                  f"record: {exc}", file=sys.stderr)

    with ExitStack() as held:
        outcome = EngineLockOutcome(present=False)
        locked = False
        try:
            held.enter_context(_engine_start_lock(root))
            locked = True
            outcome = _release_if_idle(root)
            if outcome.running is not None:
                print(engine_lock_left_line(outcome.running))
            elif outcome.no_record:
                print(ENGINE_LOCK_NO_RECORD_LINE)
        except Exception as exc:  # noqa: BLE001 - the launch goes on
            outcome = _release_failed(exc)
        # The ledger is written only under the lock: a start that could not
        # take it leaves no entry, and a lock it leaves is then never released.
        yield EngineStart(lock_refusal=outcome.refusal,
                          started=_record if locked else None)


def _has_running_row(pipeline_id: str) -> bool:
    """Whether the pipeline has a running row."""
    with get_session() as session:
        return session.exec(
            select(Run.id).where(Run.pipeline_id == pipeline_id)
            .where(Run.status == "running")).first() is not None


def _frozen_document_hash(project_root: Path | str, pipeline_id: str) -> str | None:
    """The canonical-JSON hash of the pipeline's frozen document, as the launch kept it."""
    from ..identity import canonical_json_hash

    path = layout.pipeline_doc_path(Path(project_root), pipeline_id)
    try:
        return canonical_json_hash(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class CloseOut:
    """What a close-out did.

    Attributes:
        pipeline_id: The pipeline.
        runs_failed: The running rows it failed as interrupted.
        rows_written: The rows the pipeline-end walk wrote.
        user_cancelled: Whether the walk gave the ``user`` reason.
        samples_removed: The sample views Storage removed.
        record_removed: Whether a record was removed.
        runs_cancelled: The running rows it cancelled for the user (a close-out
            with the user's reason cancels them instead of failing them).
        closed: False when nothing was left to close: the pipeline had no
            record and no running row (another closer ended it first), so
            nothing was written, released or removed.
        engine_lock: What became of the engine's lock in the project, or
            None when nothing was closed.
    """

    pipeline_id: str
    runs_failed: list[int]
    rows_written: int
    user_cancelled: bool
    samples_removed: list[str]
    record_removed: bool
    runs_cancelled: int = 0
    closed: bool = True
    engine_lock: EngineLockOutcome | None = None


@workflow(purpose="Close out a pipeline nothing is running any more: end its "
                  "running rows (failed as interrupted, or cancelled for the "
                  "user when a cancel was asked for), write a row for every "
                  "target still without one (a cancelled entry in its draft's "
                  "draft-run.json for a draft-mode target, when that draft run "
                  "is this pipeline's), ask Storage to release what the "
                  "pipeline held, keep how it ended when it never launched "
                  "(cancelled, or failed as interrupted), remove its record, "
                  "store its status and end, "
                  "stop the pipeline's labelled containers, and release the "
                  "engine's lock when the engines on record are gone",
          inputs="project root, pipeline id; the pipeline's record and rows",
          outputs="CloseOut: the rows ended and written, the samples removed",
          critical="only for a pipeline judged dead (or whose owner is gone after "
                   "a cancel); idempotent and serialised per pipeline across "
                   "processes by the close-out lock file, so one walk, one "
                   "release and one record removal. A pipeline with no record "
                   "and no running row is left as it is. The record goes last, "
                   "so a close-out that fails part-way is tried again")
def close_out_pipeline(project_root: Path | str, pipeline_id: str, *,
                       user_cancelled: bool = False) -> CloseOut:
    """End a pipeline whose owner and engine are gone.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.
        user_cancelled: Whether the caller is cancelling it for the user; the
            record's cancel flag counts the same.

    Returns:
        What the close-out did; a second call (or one after another process
        closed the pipeline out) finds nothing to close and does nothing.
    """
    with close_out_lock(project_root, pipeline_id):
        口 = Step(step_num=1, name="Read the record's cancel flag",
                 purpose="A cancel the user asked for (the flag, or the cancel "
                         "operation calling) makes the reason user; otherwise "
                         "it is interrupted, also for a pipeline with no record "
                         "(one from before records). Read under the lock, after "
                         "a cancel in another process set the flag, so the "
                         "cancel's reason wins. A pipeline with no record and no "
                         "running row was closed already: nothing is done")
        record: PipelineRecord | None = read_pipeline_record(project_root, pipeline_id)
        if record is None and not _has_running_row(pipeline_id):
            return CloseOut(pipeline_id=pipeline_id, runs_failed=[], rows_written=0,
                            user_cancelled=user_cancelled, samples_removed=[],
                            record_removed=False, closed=False)
        user = user_cancelled or bool(record is not None and record.cancel_requested)

        口 = Step(step_num=2, name="End the running rows",
                 purpose="With the user's reason, cancel_pipeline cancels each "
                         "running row for the user, as the cancel does; "
                         "otherwise fail_pipeline fails each as interrupted, "
                         "with no traceback")
        failed: list[int] = []
        cancelled = 0
        if user:
            cancelled = cancel_pipeline(pipeline_id, str(project_root))
        else:
            failed = fail_pipeline(pipeline_id, message=INTERRUPTED_RUN_MESSAGE,
                                   traceback_text=None, project_root=project_root)

        口 = Step(step_num=3, name="Hash the frozen document",
                 purpose="The walk stamps its rows with the launch's document "
                         "hash: the canonical hash of the frozen file, which the "
                         "launch kept in the cache")
        doc_hash = _frozen_document_hash(project_root, pipeline_id)

        口 = AutoStep(step_num=4, name="Write a row, or a draft-mode entry, for every "
                                       "target without one")
        written = _write_cancelled_rows(
            pipeline_id, str(project_root), doc_hash, user_cancelled=user,
            no_cause_reason=CANCEL_REASON_INTERRUPTED)

        removed: list[str] = []
        try:
            口 = AutoStep(step_num=5, name="Release the pipeline's samples and records")
            removed = end_pipeline_samples(project_root, pipeline_id)
        except Exception as exc:  # noqa: BLE001 - best-effort, as every ending
            print(f"[close-out] releasing pipeline {pipeline_id}'s samples raised: "
                  f"{exc}", file=sys.stderr)

        口 = Step(step_num=6, name="Release the records bound to ended runs",
                 purpose="The rows step 2 ended held their claims' in-use "
                         "records; Storage releases every record bound to a run "
                         "that is no longer running")
        try:
            release_finished_runs()
        except Exception as exc:  # noqa: BLE001 - prune releases them too
            print(f"[close-out] releasing ended runs' records raised: {exc}",
                  file=sys.stderr)

        if not layout.pipeline_doc_path(Path(project_root), pipeline_id).exists():
            # Its owner went before it launched (a detached pipeline whose own
            # process never got there): no row tells how it ended, so the
            # ending is kept, as a launch that ended on record keeps it.
            口 = AutoStep(step_num=7, name="Keep how a pipeline that never launched ended")
            keep_launch_ending(project_root, pipeline_id,
                               CANCELLED_BEFORE_LAUNCH_REASON if user
                               else INTERRUPTED_RUN_MESSAGE, cancelled=user)

        口 = AutoStep(step_num=8, name="Remove the record")
        gone = remove_pipeline_record(project_root, pipeline_id)

        口 = AutoStep(step_num=9, name="Store the pipeline's status and end")
        store_pipeline_outcome(project_root, pipeline_id)

        # A step's container outlives the engine that started it and may
        # still be writing: stop the pipeline's before its lock goes. A stop
        # that cannot finish is printed and the close-out carries on.
        from ..environments import container_labels, stop_containers

        try:
            口 = AutoStep(step_num=10, name="Stop the pipeline's containers")
            stopped = stop_containers(
                container_labels(project_root, pipeline_id=pipeline_id))
            if stopped.error is not None:
                print(f"[close-out] pipeline {pipeline_id}'s containers may "
                      f"still be running: {stopped.error}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - best-effort, as every ending
            print(f"[close-out] stopping pipeline {pipeline_id}'s containers "
                  f"raised: {exc}", file=sys.stderr)

        # The engine this pipeline ran was killed, or died with its owner,
        # and left its lock; best-effort, a failure is printed inside.
        口 = AutoStep(step_num=11, name="Remove the lock files that name only "
                                       "pipelines on record here as gone")
        lock = release_idle_engine_lock(project_root)
        return CloseOut(pipeline_id=pipeline_id, runs_failed=failed,
                        rows_written=written, user_cancelled=user,
                        samples_removed=removed, record_removed=gone,
                        runs_cancelled=cancelled, engine_lock=lock)


@dataclass(frozen=True)
class CancelOutcome:
    """What a cancel did.

    Attributes:
        pipeline_id: The pipeline.
        had_record: Whether the pipeline had a record.
        engine_killed: Whether the engine's process tree was killed.
        runs_cancelled: The running rows cancelled for the user.
        owner_alive: Whether the owner is alive: its own end steps then walk.
        close_out: The close-out this operation ran (owner gone), or None.
        ended_before: Whether the pipeline ended between the cancel's flag and
            its turn at the lock (another process closed it out, with the
            user's reason, or its owner finished): nothing was left to cancel.
        kill_refused: Whether the engine's kill was refused (access denied,
            say): the engine may still run, so nothing was cancelled or
            closed out; the record stays, its cancel flag set.
    """

    pipeline_id: str
    had_record: bool
    engine_killed: bool
    runs_cancelled: int
    owner_alive: bool
    close_out: CloseOut | None
    ended_before: bool = False
    kill_refused: bool = False


ENGINE_NOT_STOPPED_HINT = ("Stop the engine process yourself, then cancel the "
                           "pipeline again.")
"""What to do after a cancel whose engine kill was refused, on every surface."""


def engine_not_stopped_message(pipeline_id: str) -> str:
    """The words for a cancel whose engine kill was refused, on every surface.

    The CLI's ``wfc cancel`` and the canvas's cancel route both say this when a
    cancel ends with ``CancelOutcome.kill_refused`` (or the route's own kill of
    its job's process is refused); each adds ``ENGINE_NOT_STOPPED_HINT`` in its
    own way.

    Args:
        pipeline_id: The pipeline whose engine was not stopped.

    Returns:
        One sentence pair: the engine may still run, nothing was cancelled.
    """
    return (f"The engine of pipeline {pipeline_id} could not be stopped: it may "
            f"still be running. Nothing was cancelled; its steps and its record "
            f"are left as they are.")


@workflow(purpose="Cancel a pipeline through its record: set the cancel flag "
                  "before taking the close-out lock, then kill the engine's "
                  "process tree when its identity matches, ask Environments to "
                  "stop the pipeline's labelled containers, and cancel the "
                  "running rows for the user; then, only when the owner is "
                  "gone, walk with user, release and remove the record. The "
                  "lock the killed engine left is released by whoever ends "
                  "the pipeline: a live owner's ending, or the close-out here",
          inputs="project root, pipeline id",
          outputs="CancelOutcome",
          critical="never two walks: a live owner's end steps walk with user "
                   "(its cancel probe reads the flag); a pid whose creation time "
                   "differs is never killed; serialised per pipeline with the "
                   "close-out across processes, and a close-out that takes the "
                   "lock first reads the flag, so the cancel's reason wins; "
                   "the lock is held from before the kill until the running "
                   "rows are cancelled, and a live owner removes the record "
                   "under the same lock, so the record and its flag outlast "
                   "every running row; nothing done under the lock waits on "
                   "the owner")
def cancel_recorded_pipeline(project_root: Path | str, pipeline_id: str) -> CancelOutcome:
    """Cancel a pipeline, whichever process runs it.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        What the cancel did.

    Raises:
        UnknownPipelineError: The pipeline has no record and no running row.
    """
    口 = Step(step_num=1, name="Set the record's cancel flag",
             purpose="Before the close-out lock: the owner's cancel probe reads "
                     "the flag, so a live owner in another process learns of the "
                     "cancel, and a close-out holding the lock in another "
                     "process reads it and walks with the user's reason")
    announced = request_cancel(project_root, pipeline_id)
    with close_out_lock(project_root, pipeline_id):
        口 = Step(step_num=2, name="Read the pipeline again under the lock",
                 purpose="A pipeline that ended while the cancel waited (no "
                         "record and no running row any more) is left as it "
                         "ended; one with neither from the start is refused; a "
                         "record written since the flag gets the flag")
        record = read_pipeline_record(project_root, pipeline_id)
        if record is None and not _has_running_row(pipeline_id):
            if announced is None:
                raise UnknownPipelineError(
                    f"pipeline {pipeline_id} has no record and no running step: "
                    f"nothing to cancel")
            return CancelOutcome(pipeline_id=pipeline_id, had_record=True,
                                 engine_killed=False, runs_cancelled=0,
                                 owner_alive=False, close_out=None, ended_before=True)
        if record is not None and not record.cancel_requested:
            record = request_cancel(project_root, pipeline_id) or record

        killed = KillOutcome.NOT_RUNNING
        if record is not None:
            try:
                口 = AutoStep(step_num=3, name="Kill the engine's tree on identity match")
                killed = kill_process_tree(record.engine)
            except Exception as exc:  # noqa: BLE001 - read as a refused kill
                print(f"[cancel] killing pipeline {pipeline_id}'s engine raised: "
                      f"{exc!r}", file=sys.stderr)
                killed = KillOutcome.REFUSED
        if killed is KillOutcome.REFUSED:
            assert record is not None  # only a kill attempted on a record is refused
            口 = Step(step_num=4, name="Stop at a refused kill",
                     purpose="The engine may still run and write rows, so "
                             "nothing is closed out: the record (its cancel "
                             "flag set) and the rows stay, and the outcome says "
                             "the kill was refused",
                     critical="whoever ends the pipeline later walks with the "
                              "user's reason, read from the flag")
            return CancelOutcome(pipeline_id=pipeline_id, had_record=True,
                                 engine_killed=False, runs_cancelled=0,
                                 owner_alive=probe_process(record.owner)
                                 is ProcessState.ALIVE,
                                 close_out=None, kill_refused=True)

        # After the kill, whether it raised or found nothing: a step's
        # container outlives the engine that started it. A stop that cannot
        # finish is printed and the cancel carries on.
        from ..environments import container_labels, stop_containers

        口 = AutoStep(step_num=5, name="Stop the pipeline's containers")
        stopped = stop_containers(container_labels(project_root, pipeline_id=pipeline_id))
        if stopped.error is not None:
            print(f"[cancel] pipeline {pipeline_id}'s containers may still be "
                  f"running: {stopped.error}", file=sys.stderr)

        口 = Step(step_num=6, name="Cancel the running rows for the user",
                 purpose="cancel_pipeline flips each running row to cancelled "
                         "with the user reason and removes the samples the "
                         "pipeline restored")
        flipped = cancel_pipeline(pipeline_id, str(project_root))

        owner_alive = (record is not None
                       and probe_process(record.owner) is ProcessState.ALIVE)
        closed: CloseOut | None = None
        if not owner_alive:
            口 = AutoStep(step_num=7, name="Owner gone: close out with the user reason")
            closed = close_out_pipeline(project_root, pipeline_id, user_cancelled=True)
        return CancelOutcome(pipeline_id=pipeline_id, had_record=record is not None,
                             engine_killed=killed is KillOutcome.KILLED,
                             runs_cancelled=flipped,
                             owner_alive=owner_alive, close_out=closed)
