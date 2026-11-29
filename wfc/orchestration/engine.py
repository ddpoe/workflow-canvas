"""The hand-off: run a loaded pipeline through Snakemake and report the outcome.

One workflow, :func:`invoke_engine`: emit the Snakefile for the pipeline,
write it (to the pipeline's log directory unless the caller names a path),
launch Snakemake with the launching interpreter, register the live process
with the caller's registry, wait, and report an :class:`EngineOutcome`: the
exit code, the captured stderr when output was captured, and the failure
message text. The message is this unit's (it names the engine); what to do
about a failure is the caller's -- Execution's lifecycle raises it.

It also holds what this unit knows about the engine's lock: Snakemake locks
the directory it works in with files in ``<project>/.snakemake/locks``, one
``<n>.input.lock`` listing what the engine's plan reads and one
``<m>.output.lock`` listing what it writes, one path per line, each kind
numbered on its own and none written for an empty list; a killed engine
leaves its files behind. Every step of a pipeline of wfc's writes a
sentinel whose path carries the pipeline's id, so each lock file an engine
of wfc's leaves names its pipeline in its own lines, and a file is
attributed by its own lines alone.
:func:`engine_lock_present` says whether a lock is there,
:func:`read_engine_locks` reads every lock file with the pipeline it names,
:func:`remove_engine_locks` removes exactly the files that were read, each
only while it is as it was read, and :func:`is_engine_command` recognises an
engine process by its command line. Whether a lock may be removed is the
caller's to decide. The engine's own ``--unlock`` is not used: it removes
every lock in the folder, one taken a moment before included.

This module imports the emitter beside it, Layout and the standard library.
It calls nothing in Execution and touches no database.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from axiom_annotations import AutoStep, Step, task, workflow

from .. import layout
from ..graph import PipelineDef, draft_owners
from .snakemake import generate_snakefile

#: The engine's own working state, written at the project root; never committed.
ENGINE_STATE_DIR_NAME = ".snakemake"

#: The folder inside the engine's state dir where it keeps its lock files.
_ENGINE_LOCKS_DIR_NAME = "locks"

#: What the engine's output carries when it could not lock its directory.
_ENGINE_LOCK_ERROR_NAME = "LockException"

#: The engine's lock folder as a message names it, relative to the project.
_ENGINE_LOCKS_FOLDER = f"{ENGINE_STATE_DIR_NAME}/{_ENGINE_LOCKS_DIR_NAME}"

#: How a failure message about a lock that stays ends: what the user can do.
_REMOVE_BY_HAND = (
    f"If nothing is running in this project, delete the folder "
    f"{_ENGINE_LOCKS_FOLDER} and run again.")

#: How a line printed at the launch, before the engine has answered, about a
#: lock that stays ends: the engine refuses a run only when the lock names
#: files this run would also write, so the advice waits on its refusal.
_REMOVE_IF_REFUSED = (
    f"If the engine refuses this run and nothing is running in this project, "
    f"delete the folder {_ENGINE_LOCKS_FOLDER} and run again.")

#: The first line of the failure message when the engine failed on its lock
#: and the launch knows of no lock it left in place.
ENGINE_LOCK_REFUSAL = (
    "Snakemake could not lock the project directory: another run is working "
    "on the same files. Wait for it to end or stop it, then run again.")

#: The first line of the failure message when the engine failed on a lock
#: the launch left alone because nothing on record explains it.
ENGINE_LOCK_REFUSAL_NO_RECORD = (
    f"Snakemake could not lock the project directory. It holds a lock that "
    f"wfc has no record of. {_REMOVE_BY_HAND}")

#: Printed where the run's other lines go when a lock was released.
ENGINE_LOCK_RELEASED_LINE = (
    "Released a Snakemake lock left in this project by a pipeline that is no "
    "longer running.")

#: Printed at a launch that leaves a lock alone because nothing on record
#: explains it.
ENGINE_LOCK_NO_RECORD_LINE = (
    f"This project holds a Snakemake lock that wfc has no record of, so it "
    f"is left alone. {_REMOVE_IF_REFUSED}")

#: The name of the file the engine reads a pipeline from.
_ENGINE_FILE_NAME = "Snakefile"

#: A process name that is a Python interpreter's (``python``, ``python3``,
#: ``python3.12``, ``pythonw``), with or without ``.exe``.
_PYTHON_PROCESS_NAME = re.compile(r"python(w|\d+(\.\d+)*)?(\.exe)?", re.IGNORECASE)

#: A process name that is the engine's own program.
_ENGINE_PROCESS_NAME = re.compile(r"snakemake(\.exe)?", re.IGNORECASE)


@dataclass(frozen=True)
class EngineLockFile:
    """One entry of the engine's lock folder, as it was read.

    Attributes:
        path: The entry.
        pipeline_id: The wfc pipeline the file names: the one pipeline id
            its own sentinel paths carry. None when the file could not be
            read, names no pipeline (an empty file included), or names more
            than one.
        seen: What tells later that the file is unchanged (its size, its
            modification time and a digest of its content); None when it
            could not be read.
        named: Every pipeline id the file's own sentinel paths carry; empty
            when they carry none or the file could not be read.
    """

    path: Path
    pipeline_id: str | None
    seen: tuple[int, int, str] | None
    named: frozenset[str] = frozenset()


@dataclass(frozen=True)
class EngineLocks:
    """Every lock file present in a project at one look.

    Attributes:
        files: The entries of the engine's lock folder, by name.
        unlisted: Whether the folder is there and could not be listed.
    """

    files: tuple[EngineLockFile, ...] = ()
    unlisted: bool = False

    @property
    def present(self) -> bool:
        """Whether the project holds a lock."""
        return bool(self.files) or self.unlisted

    @property
    def all_attributed(self) -> bool:
        """Whether every lock file present was read and names one wfc pipeline."""
        return not self.unlisted and all(
            f.pipeline_id is not None for f in self.files)

    @property
    def pipelines(self) -> tuple[str, ...]:
        """The pipelines the lock files name, each once, in name order."""
        return tuple(sorted({f.pipeline_id for f in self.files
                             if f.pipeline_id is not None}))

    @property
    def all_read(self) -> bool:
        """Whether the folder was listed and every entry in it was read."""
        return not self.unlisted and all(f.seen is not None for f in self.files)

    @property
    def mentioned(self) -> frozenset[str]:
        """Every pipeline id a sentinel path in any lock file read carries."""
        return frozenset().union(*(f.named for f in self.files))


@dataclass
class EngineStart:
    """What a start guard hands :func:`invoke_engine` for one engine start.

    Attributes:
        lock_refusal: The first line of the failure message should the
            engine fail on its lock, when the caller left a lock in place or
            could not release it; None when the caller knows of no such lock.
        started: Called with the engine process's id as soon as the process
            exists, inside the guard; None when the caller wants no call.
    """

    lock_refusal: str | None = None
    started: Callable[[int], None] | None = None


def engine_file_path(folder: Path | str) -> Path:
    """Where a pipeline's engine file is, when it was written to a folder.

    Args:
        folder: The folder the engine file goes in (a pipeline's log
            directory unless the launch named another path).

    Returns:
        The engine file's path in that folder; it need not exist.
    """
    return Path(folder) / _ENGINE_FILE_NAME


def unrecorded_engine_process(pid: int) -> str:
    """Name an engine process that no pipeline record of wfc's names.

    Args:
        pid: The process's id.

    Returns:
        The words a message uses for who is still running in the project.
    """
    return f"a Snakemake process wfc did not start, pid {pid}"


def unreadable_process(pid: int) -> str:
    """Name a process that may be an engine and whose command line cannot be read.

    Args:
        pid: The process's id.

    Returns:
        The words a message uses for who may still be running in the project.
    """
    return f"a process wfc cannot read, pid {pid}"


def recorded_engine(pipeline_id: str, machine: str | None = None,
                    system: str | None = None, *,
                    same_place: bool = False) -> str:
    """Name the engine wfc started for a pipeline.

    Args:
        pipeline_id: The pipeline the engine was started for.
        machine: The name of the machine it was started on, when that is not
            where the caller runs; None for an engine started here.
        system: That machine's operating system, with *machine*.
        same_place: Whether *machine* and *system* are also the name and the
            operating system of the machine the caller runs on, so neither
            tells the two apart.

    Returns:
        The words a message uses for who may still be running in the project.
    """
    if machine is None:
        return f"pipeline {pipeline_id}"
    if same_place:
        return (f"pipeline {pipeline_id}, recorded on a machine named "
                f"{machine} that wfc cannot tell from this one")
    return f"pipeline {pipeline_id} on {machine} ({system})"


def engine_lock_left_line(who: str) -> str:
    """The line a launch prints when it leaves a lock alone for someone.

    Args:
        who: Who may still be running (:func:`recorded_engine`,
            :func:`unrecorded_engine_process` or :func:`unreadable_process`).

    Returns:
        The line.
    """
    return (f"This project holds a Snakemake lock and something may still be "
            f"running here ({who}). The lock is left alone. "
            f"{_REMOVE_IF_REFUSED}")


def engine_lock_release_failed_line(error: object) -> str:
    """The line printed on stderr when a release failed.

    Args:
        error: Why the release failed.

    Returns:
        The line.
    """
    return (f"[engine-lock] could not release the Snakemake lock in this "
            f"project: {error}")


def engine_lock_refusal_left(who: str) -> str:
    """The failure message's first line when the engine failed on a lock left for someone.

    Args:
        who: Who may still be running, as :func:`engine_lock_left_line` takes.

    Returns:
        The line.
    """
    return (f"Snakemake could not lock the project directory. wfc left its "
            f"lock in place because {who} may still be running here. "
            f"{_REMOVE_BY_HAND}")


def engine_lock_refusal_unreleased(error: object) -> str:
    """The failure message's first line when the engine failed on a lock a release left.

    Args:
        error: Why the release failed.

    Returns:
        The line.
    """
    return (f"Snakemake could not lock the project directory. wfc could not "
            f"release the lock a finished run left ({error}). {_REMOVE_BY_HAND}")


def engine_lock_present(project_root: Path | str) -> bool:
    """Whether the engine's lock is present in a project.

    Args:
        project_root: The wfc project root, the engine's working directory.

    Returns:
        True when the engine's lock folder holds at least one entry.
    """
    locks = Path(project_root) / ENGINE_STATE_DIR_NAME / _ENGINE_LOCKS_DIR_NAME
    try:
        return any(locks.iterdir())
    except OSError:
        return False


def is_engine_command(argv: Sequence[str]) -> bool:
    """Whether a process's command line is the engine's.

    Args:
        argv: The process's command line.

    Returns:
        True for ``<interpreter> -m snakemake ...``, for a ``snakemake``
        program, and for an interpreter running a ``snakemake`` script (how
        an installed ``snakemake`` command shows in a process table).
    """
    args = [str(arg) for arg in argv]
    if not args:
        return False
    if any(Path(arg).stem.lower() == "snakemake" for arg in args[:2]):
        return True
    return any(flag == "-m" and module == "snakemake"
               for flag, module in zip(args, args[1:]))


def could_be_engine_name(name: str) -> bool:
    """Whether a process of this name could be an engine, its command line unseen.

    The engine runs as ``<interpreter> -m snakemake`` or as a ``snakemake``
    program, so a process named like either may be one.

    Args:
        name: The process's name as the process table gives it.

    Returns:
        True for the engine's own program name and for a Python
        interpreter's name; False for any other name.
    """
    text = str(name).strip()
    return bool(_ENGINE_PROCESS_NAME.fullmatch(text)
                or _PYTHON_PROCESS_NAME.fullmatch(text))


def _pipelines_named(text: str) -> set[str]:
    """The pipeline ids the sentinel paths in a lock file's text carry.

    A line counts when it is, to the letter, the sentinel path Layout gives a
    target of a pipeline (``run_sentinel_relpath``), relative to the project
    root. Every other line carries no pipeline id: a sample's restore
    marker, a sentinel written without a pipeline, an absolute path, a path
    of another workflow.

    Args:
        text: The file's content.

    Returns:
        The ids, each once; empty when no line carries one.
    """
    root = PurePosixPath(layout.sentinels_relpath()).parts
    named: set[str] = set()
    for line in text.splitlines():
        path = line.strip()
        parts = PurePosixPath(path).parts
        if len(parts) != len(root) + 5 or parts[:len(root)] != root:
            continue
        pipeline_id, node_id, sample, variant = parts[len(root):len(root) + 4]
        if layout.run_sentinel_relpath(pipeline_id, node_id, sample, variant) == path:
            named.add(pipeline_id)
    return named


def _seen(path: Path) -> tuple[tuple[int, int, str], bytes]:
    """A lock file's size, modification time and content digest, and its content.

    Args:
        path: The file.

    Returns:
        ``((size, modification time in ns, sha256 of the content), content)``.

    Raises:
        OSError: The file could not be read.
    """
    data = path.read_bytes()
    stat = path.stat()
    return (stat.st_size, stat.st_mtime_ns, hashlib.sha256(data).hexdigest()), data


@task(purpose="Read every lock file present in a project with the wfc "
              "pipeline it names: the one pipeline id the sentinel paths in "
              "its own lines carry",
      inputs="project root",
      outputs="EngineLocks: each entry of the engine's lock folder with its "
              "pipeline (None when it cannot be read, names no pipeline, or "
              "names more than one) and what tells later that it is "
              "unchanged",
      critical="Reads only; every entry of the folder is in the answer, so a "
               "caller can tell that nothing present went unread. A file is "
               "attributed only by its own lines, never by another file's: "
               "the engine numbers its input and output files each on its "
               "own, so two files with one number need not be one engine's, "
               "and an empty file may be a live engine's not yet written")
def read_engine_locks(project_root: Path | str) -> EngineLocks:
    """Read the engine's lock files in a project.

    Args:
        project_root: The wfc project root, the engine's working directory.

    Returns:
        The lock files present; no files when the project has no lock
        folder, and ``unlisted`` when the folder could not be listed.
    """
    folder = Path(project_root) / ENGINE_STATE_DIR_NAME / _ENGINE_LOCKS_DIR_NAME
    try:
        paths = sorted(folder.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return EngineLocks()
    except OSError:
        return EngineLocks(unlisted=True)
    files = []
    for path in paths:
        try:
            seen, data = _seen(path)
            named = _pipelines_named(data.decode("utf-8"))
        except (OSError, UnicodeDecodeError):
            seen, named = None, set()
        pipeline_id = next(iter(named)) if len(named) == 1 else None
        files.append(EngineLockFile(path=path, pipeline_id=pipeline_id,
                                    seen=seen, named=frozenset(named)))
    return EngineLocks(files=tuple(files))


@task(purpose="Remove exactly the lock files that were read, each only while "
              "it is still as it was read",
      inputs="the EngineLocks a read gave",
      outputs="One line per file left in place: changed since the read, or "
              "not removable; empty when every file read is gone",
      critical="The caller decides that the locks may go. Nothing is removed "
               "unless every file present at the read was read and names a "
               "pipeline. A file that is not among those read (a lock taken "
               "since) is never touched. The lock folder stays: an engine "
               "starting in another process table makes it at its start and "
               "writes its lock into it later, and an empty folder is no lock")
def remove_engine_locks(locks: EngineLocks) -> list[str]:
    """Remove the lock files a read found.

    Args:
        locks: What :func:`read_engine_locks` returned.

    Returns:
        Why each file that stays was left; an empty list when none stays.
    """
    if not locks.all_attributed:
        return [f"{f.path.name} was not read as a lock of one pipeline"
                for f in locks.files if f.pipeline_id is None] or [
                    "the lock folder could not be listed"]
    left: list[str] = []
    for lock in locks.files:
        try:
            now, _ = _seen(lock.path)
            if now != lock.seen:
                left.append(f"{lock.path.name} changed after wfc read it")
                continue
            lock.path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            left.append(f"{lock.path.name} could not be removed: {exc}")
    return left


class EngineOutcome(NamedTuple):
    """What one engine run ended with.

    Attributes:
        exit_code: Snakemake's exit code (0: every scheduled job completed).
        stderr: The captured stderr log's content when the caller captured
            output; ``None`` otherwise.
        message: The failure message on a non-zero exit: the engine's name,
            the exit code, the log directory, then the captured stderr on a
            new line when output was captured. ``None`` on exit 0.
    """

    exit_code: int
    stderr: str | None
    message: str | None


@workflow(
    purpose="Hand a loaded pipeline to Snakemake: emit and write its Snakefile, "
            "launch the engine, register the live process, wait, and report "
            "the outcome",
    inputs="PipelineDef, project root, the launch's pipeline id, log dir and "
           "frozen document, the samples' content hashes, cores, an optional "
           "Snakefile path, the capture and keep-going switches, an optional "
           "process registry",
    outputs="EngineOutcome: exit code, captured stderr, failure message",
)
def invoke_engine(
    pipeline: PipelineDef,
    project_root: str,
    *,
    pipeline_id: str,
    log_dir: Path,
    frozen_doc: Path,
    sample_hashes: dict[str, str] | None = None,
    cores: int = 4,
    snakefile_path: str | None = None,
    capture_output: bool = False,
    keep_going: bool = False,
    process_registry: Callable[[subprocess.Popen], None] | None = None,
    start_guard: Callable[[Path], AbstractContextManager[EngineStart | None]] | None = None,
) -> EngineOutcome:
    """Run one pipeline through Snakemake and report how it ended.

    Args:
        pipeline: The loaded pipeline the Snakefile is emitted for.
        project_root: The resolved wfc project root: the engine's cwd and
            the root the emitted file anchors at.
        pipeline_id: The launch's pipeline id, forwarded to the file and to
            the engine's environment.
        log_dir: The pipeline's log directory: where the Snakefile goes by
            default, where captured output is written, and what the failure
            message names.
        frozen_doc: The frozen (substituted) pipeline document; the emitted
            rules hand it to ``wfc run-step`` as ``WFC_PIPELINE_JSON``.
        sample_hashes: The samples' content hashes the composer read, for
            the restore rule.
        cores: Snakemake's ``--cores``.
        snakefile_path: Where to write the Snakefile. The caller's path wins
            when given; otherwise ``<log_dir>/Snakefile``.
        capture_output: When True, redirect the engine's stdout and stderr
            to ``stdout.log`` and ``stderr.log`` under ``log_dir``.
        keep_going: When True, pass ``--keep-going`` so a failed job does
            not cancel the jobs that do not depend on it.
        process_registry: Optional callback handed the live ``Popen`` so an
            in-process caller can cancel it; an error it raises is reported
            on stderr, not raised.
        start_guard: Optional context the engine process is started inside:
            called with the written Snakefile's path, entered before the
            spawn and left as soon as the process exists (not held for the
            run). The caller's place to settle the engine's lock. It may
            yield an :class:`EngineStart`: its ``started`` is called with
            the engine's pid inside the guard, and its ``lock_refusal``
            words the failure's first line should the engine fail on its
            lock.

    Returns:
        The engine's outcome; ``message`` is ``None`` on exit 0. When the
        captured stderr shows the engine could not lock its directory, the
        message starts, on a line of its own, with the guard's
        ``lock_refusal`` when it gave one and with
        :data:`ENGINE_LOCK_REFUSAL` otherwise.
    """
    口 = AutoStep(step_num=1, name="Emit the Snakefile")
    # The generated rules hand `wfc run-step` no --params: it reads the
    # node's params from WFC_PIPELINE_JSON, so that must be the frozen
    # (substituted) document, never the caller's file with its refs.
    # Graph's draft-mode rule over the frozen document: those rules run
    # their step as a draft step.
    draft_steps = frozenset(draft_owners(
        json.loads(frozen_doc.read_text(encoding="utf-8"))))
    content = generate_snakefile(
        pipeline, project_root, pipeline_id=pipeline_id,
        pipeline_json_path=str(frozen_doc.resolve()),
        sample_hashes=sample_hashes,
        draft_steps=draft_steps,
    )

    口 = Step(step_num=2, name="Write the Snakefile",
             purpose="Serialize the emitted text to the caller's path when "
                     "given, else to <log_dir>/Snakefile",
             inputs="Emitted Snakefile text",
             outputs="The Snakefile on disk at sf_path")
    sf_path = Path(snakefile_path) if snakefile_path else engine_file_path(log_dir)
    sf_path.write_text(content, encoding="utf-8")
    print(f"Snakefile written to {sf_path}")

    口 = Step(step_num=3, name="Launch Snakemake",
             purpose="Spawn `<this interpreter> -m snakemake --cores N "
                     "--snakefile <sf_path> [--keep-going]` in the project "
                     "root, with the pipeline's id and log dir (and "
                     "DATABASE_URL when set) in its environment; redirect its "
                     "output to the log files when the caller captures; the "
                     "spawn happens inside the caller's start guard when one "
                     "is given",
             inputs="sf_path, project root, cores, the switches",
             outputs="The live Popen",
             critical="Popen + wait, never subprocess.run: the caller's "
                      "registry must be able to terminate the live process")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    # Pass pipeline log dir so generated Snakefile can find it
    env["WFC_PIPELINE_ID"] = pipeline_id
    env["WFC_PIPELINE_LOG_DIR"] = str(log_dir)
    # Explicitly forward DATABASE_URL so isolated test databases (set via
    # monkeypatch.setenv) are always seen by Snakemake worker processes even
    # when the env-var inheritance chain is broken (e.g. CI, --forked workers).
    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        env["DATABASE_URL"] = db_url
    # The launching interpreter runs Snakemake, so the {sys.executable} the
    # generated rules and handlers name is this same program: the run needs
    # no `snakemake` or `wfc` on PATH.
    argv = [
        sys.executable, "-m", "snakemake", "--cores", str(cores),
        "--snakefile", str(sf_path),
    ]
    if keep_going:
        argv.append("--keep-going")
    # Capture stdout/stderr to log files only when requested (canvas server).
    # CLI users get normal terminal output (capture_output=False by default).
    stderr_log = log_dir / "stderr.log"
    with contextlib.ExitStack() as logs:
        out_f = err_f = None
        if capture_output:
            out_f = logs.enter_context(
                open(log_dir / "stdout.log", "w", encoding="utf-8"))
            err_f = logs.enter_context(open(stderr_log, "w", encoding="utf-8"))
        with (start_guard(sf_path) if start_guard is not None
              else contextlib.nullcontext()) as start:
            proc = subprocess.Popen(
                argv, cwd=project_root, env=env, stdout=out_f, stderr=err_f,
            )
            if start is not None and start.started is not None:
                start.started(proc.pid)
        lock_refusal = start.lock_refusal if start is not None else None

        口 = Step(step_num=4, name="Register the live process",
                 purpose="Hand the Popen to the caller's registry (the canvas "
                         "cancel endpoint's handle); a registry that raises "
                         "is reported on stderr and the run goes on")
        if process_registry is not None:
            try:
                process_registry(proc)
            except Exception as reg_exc:
                print(
                    f"[run_pipeline] process_registry raised: {reg_exc}",
                    file=sys.stderr,
                )

        口 = Step(step_num=5, name="Wait for the engine",
                 purpose="Block until Snakemake exits; the log files stay "
                         "open until then")
        proc.wait()
        exit_code = proc.returncode

    口 = Step(step_num=6, name="Report the outcome",
             purpose="Read the captured stderr when output was captured; on a "
                     "non-zero exit build the failure message (the engine's "
                     "name, the exit code, the log directory, then the "
                     "captured stderr on a new line; first, on a line of its "
                     "own, what to do when the captured stderr shows the "
                     "engine could not lock the project directory: the start "
                     "guard's words for a lock the caller left or could not "
                     "release, else that another run is working on the same "
                     "files)",
             outputs="EngineOutcome")
    stderr = None
    if capture_output:
        stderr = stderr_log.read_text(encoding="utf-8", errors="replace")
    message = None
    if exit_code != 0:
        message = f"Snakemake pipeline failed (exit {exit_code}). See logs in {log_dir}."
        if stderr is not None:
            message = f"{message}\n{stderr}"
            if _ENGINE_LOCK_ERROR_NAME in stderr:
                message = f"{lock_refusal or ENGINE_LOCK_REFUSAL}\n{message}"
    return EngineOutcome(exit_code=exit_code, stderr=stderr, message=message)
