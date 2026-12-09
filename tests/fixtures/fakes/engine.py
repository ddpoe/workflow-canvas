"""Engine boundary: the method process, the Snakemake spawn and the phases.

Three levels of substitution, from the smallest outward: the container launch
inside dispatch (the harness's stub rung, which runs the node's script as a
real local subprocess), the Snakemake process itself (a ``Popen`` stand-in
that never spawns), and the phase functions ``run_step`` sequences (stubbed
only by tests about dispatch's own control flow).
"""

from __future__ import annotations

import subprocess as _sp
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

from axiom_annotations import task

from ._entry import fake

#: The pid the faked engine process reports: one no process can have on any
#: system (Linux pids stay below 2**22, macOS's below 100000, and a Windows
#: pid is a multiple of 4). A bare MagicMock's pid reads as 1 -- init on
#: Linux, launchd on macOS -- so cancelling a faked engine would terminate
#: pid 1's whole tree: every process the user may signal, the CI runner's
#: own included.
NO_SUCH_PID = 2**22 + 7

if TYPE_CHECKING:  # pragma: no cover - typing only
    from tests.harness.observe import TargetRun


@fake(
    boundary="wfc.execution.dispatch._run_method_subprocess -- the container "
             "launch, the one substitution the harness's stub rung makes",
    preserves="argv, env, a real local run of the script the argv launches "
              "(its /work path translated back to the host, so a run executes "
              "the version's extracted copy) under the WFC_* environment "
              "dispatch built, and the real "
              "output files it writes; run-context write, image resolution, "
              "argv build and path translation all run for real",
    not_proven="runtime image resolution or the docker argv executing",
    backed_by="pm_mvp::tests.integration.test_containerized_step_runs::"
              "test_run_step_in_container_writes_output_to_host",
)
@task(purpose="Replace the container launch with a real local subprocess at "
              "the dispatch boundary — the one substitution the stub rung "
              "makes, and the only thing separating it from the engine rung",
      inputs="The built project, the step definition, and the fidelity rung",
      outputs="record.dispatch_cmd, record.dispatch_env and "
              "record.step_log_at_launch (the step log as it stood when the "
              "process started), plus the real output files the node's "
              "script writes",
      critical="Everything else in dispatch runs for real — run-context "
               "write, container-image resolution, argv build, path "
               "translation. Producers write real files and readers read "
               "them, so the substitution is the process boundary only, never "
               "the data. ENGINE installs nothing at all")
@contextmanager
def stub_method_process(project, step, record: TargetRun, monkeypatch,
                        fidelity: str):
    """Fake the method process at the dispatch boundary only (stub rung).

    Producers write real files and readers read them: the replacement is a
    real local subprocess running the node's generated script under the
    ``WFC_*`` environment the dispatch phase built. Everything else in
    dispatch — run-context write, container-image resolution, argv build,
    path translation — runs for real.

    Args:
        project: The built project.
        step: The step definition being run.
        record: The target's execution record.
        monkeypatch: An active ``pytest.MonkeyPatch``.
        fidelity: ``STUB`` installs the stub; ``ENGINE`` installs nothing.

    Yields:
        None.
    """
    from tests.harness.drivers import STUB

    if fidelity != STUB:
        yield
        return

    from wfc.execution import dispatch as _dispatch

    from wfc.layout.mounts import WORK_MOUNT

    generated = project.method_scripts.get(step.method_name)
    node_id, target_sample, _variant = record.target
    spec = project.scenario.node_by_id(node_id)

    def launched_script(cmd) -> Path:
        # The script the argv names, as the container would see it under the
        # project mount; the generated script only when the argv names none.
        prefix = WORK_MOUNT + "/"
        suffix = generated.suffix if generated is not None else ".py"
        for arg in cmd:
            if arg.startswith(prefix) and arg.endswith(suffix):
                return Path(project.root) / arg[len(prefix):]
        return generated

    def fake_subprocess(cmd, *, cwd, env, stdout_log, stderr_log):
        script = launched_script(cmd)
        record.dispatch_cmd = list(cmd)
        record.dispatch_env = dict(env)
        # The step log as the method process would find it at its start.
        if Path(stderr_log).exists():
            record.step_log_at_launch = Path(stderr_log).read_text(encoding="utf-8")
        # The launch refusing is a boundary event, not something the
        # script can play: raise here, after dispatch has built the argv
        # and before any process exists, exactly where a real launch would
        # have raised.
        behavior = spec.behavior_for(env.get("WFC_SAMPLE", target_sample),
                                     env.get("WFC_VARIANT", _variant))
        if behavior.launch_error is not None:
            raise OSError(behavior.launch_error)
        proc = _sp.run(
            [sys.executable, str(script)],
            cwd=cwd, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        Path(stdout_log).parent.mkdir(parents=True, exist_ok=True)
        Path(stdout_log).write_text(proc.stdout or "", encoding="utf-8")
        # Appended, as the real launch does: dispatch started the step log
        # with wfc's warnings before the launch.
        with open(stderr_log, "a", encoding="utf-8") as err_f:
            err_f.write(proc.stderr or "")
        return _sp.CompletedProcess(args=cmd, returncode=proc.returncode,
                                    stdout=None, stderr=None)

    with monkeypatch.context() as mp:
        mp.setattr(_dispatch, "_run_method_subprocess", fake_subprocess)
        yield


def _is_git(cmd) -> bool:
    """Whether *cmd* (a Popen argv or program) runs git."""
    argv = cmd if isinstance(cmd, (list, tuple)) else [cmd]
    return bool(argv) and Path(str(argv[0])).name.lower() in ("git", "git.exe")


class _EnginePopen:
    """A ``subprocess.Popen`` patch whose mock git never reaches.

    ``run_pipeline`` asks the git readiness check before the launch, and that
    check shells out to git; a stand-in for the engine process is not a
    stand-in for git, so a git command goes to the real ``Popen`` and is
    neither faked nor counted. Used as ``unittest.mock.patch`` is: entered
    with ``with`` (``as popen`` gives the mock whose ``call_args`` carries the
    engine launch), its ``kwargs`` holding what the mock was built with.

    Args:
        **kwargs: The mock's ``return_value`` or ``side_effect``.
    """

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self._mock = MagicMock(**kwargs)
        self._patch = None

    def __enter__(self):
        real_popen = _sp.Popen
        mock = self._mock

        def popen(cmd, *args, **kwargs):
            if _is_git(cmd):
                return real_popen(cmd, *args, **kwargs)
            return mock(cmd, *args, **kwargs)

        self._patch = patch("subprocess.Popen", new=popen)
        self._patch.start()
        return mock

    def __exit__(self, *exc_info):
        self._patch.stop()
        return False


@fake(
    boundary="subprocess.Popen (the Snakemake spawn in run_pipeline) and "
             "wfc.orchestration.engine.generate_snakefile",
    preserves="run_pipeline's own load, git check, freeze, launch preparation "
              "and exit handling around the spawn (a git command reaches the "
              "real Popen); the process reports the given exit status",
    not_proven="Snakefile content or the engine's exit handling",
    backed_by="pm_mvp::tests.integration.test_containerized_pipeline_runs::"
              "test_two_node_container_pipeline_propagates_input_paths",
)
def mocked_snakemake(returncode: int):
    """Return the two patches that stand in for a Snakemake invocation.

    ``run_pipeline`` uses ``subprocess.Popen`` + ``.wait()`` (so the canvas
    cancel endpoint can SIGTERM the live process), so the fake covers Popen
    rather than ``subprocess.run``; ``generate_snakefile`` is stubbed to a
    placeholder body since the engine itself is not being exercised. A true
    external edge -- the process spawn -- and nothing deeper: the run state
    Snakemake would have left behind is produced by running the scenario's
    targets, never faked.

    Args:
        returncode: The exit status the fake Snakemake process reports.

    Returns:
        ``(generate_snakefile_patch, popen_patch)``, to be entered together.
    """
    fake_proc = MagicMock()
    fake_proc.pid = NO_SUCH_PID
    fake_proc.wait.return_value = returncode
    fake_proc.returncode = returncode
    return (
        patch("wfc.orchestration.engine.generate_snakefile", return_value="# fake"),
        _EnginePopen(return_value=fake_proc),
    )


@fake(
    boundary="subprocess.Popen -- the engine process alone; Snakefile "
             "generation, the load, the freeze and launch preparation run "
             "for real",
    preserves="the argv and kwargs the launch passes (readable off the "
              "patch's call_args), the exit status, every git command (it "
              "reaches the real Popen, uncounted, so the git check before the "
              "launch reads the real repository), and -- with "
              "only_snakemake -- every non-snakemake command, which reaches "
              "the real Popen so a readiness probe can still shell out",
    not_proven="that the engine runs, or what it would have written",
    backed_by="pm_mvp::tests.integration.test_containerized_pipeline_runs::"
              "test_two_node_container_pipeline_propagates_input_paths",
)
def fake_engine_process(*, returncode: int = 0, launch=None,
                        only_snakemake: bool = False):
    """Return a ``subprocess.Popen`` patch whose process never spawns.

    Args:
        returncode: What ``wait()`` returns and ``returncode`` reports.
        launch: Optional ``launch(argv, **popen_kwargs)`` hook run at spawn
            time -- to write into the ``stderr`` handle the engine would
            have written to, say. Its return value is ignored.
        only_snakemake: When True, only an argv whose program is
            ``snakemake`` gets the fake; every other command goes to the
            real ``Popen``.

    Returns:
        The patch context. Enter it with ``with``; ``as popen`` gives the
        mock whose ``call_args`` carries the launch's argv and kwargs.
    """
    proc = MagicMock()
    proc.pid = NO_SUCH_PID
    proc.wait.return_value = returncode
    proc.returncode = returncode
    real_popen = _sp.Popen

    def spawn(cmd, *args, **kwargs):
        argv = cmd if isinstance(cmd, (list, tuple)) else [cmd]
        # The engine launches as ``<interpreter> -m snakemake``; a bare
        # ``snakemake`` program counts too.
        is_engine = bool(argv) and (argv[0] == "snakemake"
                                    or list(argv[1:3]) == ["-m", "snakemake"])
        if only_snakemake and not is_engine:
            return real_popen(cmd, *args, **kwargs)
        if launch is not None:
            launch(argv, **kwargs)
        return proc

    if only_snakemake:
        return patch("subprocess.Popen", side_effect=spawn)
    # Everything but git is the fake's: the git readiness check run_pipeline
    # asks before the launch reads the real repository.
    return _EnginePopen(side_effect=spawn)


class LockingEngine:
    """What a :func:`fake_locking_engine` saw.

    Attributes:
        launches: The argv of each engine start.
        start_lock_held: For each engine start, whether the project's
            engine-start lock file existed at that moment.
        locks_met: For each engine start, the names in the project's lock
            folder at that moment, before the engine took its own lock.
        engine_pid: The pid the started engine process reports.
    """

    def __init__(self, engine_pid: int):
        self.launches: list[list[str]] = []
        self.start_lock_held: list[bool] = []
        self.locks_met: list[list[str]] = []
        self.engine_pid = engine_pid


def _ended_pid() -> int:
    """The pid of a process that ran and has ended."""
    done = _sp.Popen([sys.executable, "-c", "pass"])
    done.wait()
    return done.pid


def _engine_lock_folder(root: Path | str) -> Path:
    """The folder the engine keeps its lock files in."""
    return Path(root) / ".snakemake" / "locks"


@fake(
    boundary="<project>/.snakemake/locks -- the lock files a running engine "
             "holds in its working directory and a killed one leaves",
    preserves="the files as the engine was seen to write them on Windows and "
              "on Linux, and as Snakemake 9.19.0 numbers them "
              "(snakemake/persistence/file.py, _write_locks): one file for "
              "what the plan reads, `<n>.input.lock`, and one for what it "
              "writes, `<m>.output.lock`, each kind numbered on its own with "
              "the first number no file of that kind there carries, and no "
              "file of a kind whose list is empty; one path per line, "
              "relative to the project root with forward slashes, in the "
              "platform's line ends; for a pipeline of wfc's, the sentinel "
              "path of each of its targets (Layout's run_sentinel_relpath, "
              "which carries the pipeline's id) and the pipeline's own "
              "restore marker for each sample (Layout's "
              "pipeline_sample_ready_relpath), which is not a target's "
              "sentinel; for any other workflow, the paths the test gives",
    not_proven="that the engine writes these files, or these paths into them",
    backed_by="pm_mvp::tests.integration.test_run_after_cancel::"
              "test_a_run_after_a_cancelled_pipeline_starts_and_completes",
)
def leave_engine_lock(root: Path | str, pipeline_id: str | None = None, *,
                      paths: list[str] | None = None,
                      reads: list[str] | None = None,
                      nodes: tuple[str, ...] = ("a", "b"),
                      samples: tuple[str, ...] = ("S1", "S2"),
                      restores: bool = True) -> list[Path]:
    """Write the lock files an engine holds, as a killed one leaves them.

    Args:
        root: The project root, the engine's working directory.
        pipeline_id: The wfc pipeline the engine runs; its lock files list
            the pipeline's sentinel paths and the samples' restore markers.
        paths: Instead of a pipeline, the paths the lock files list: a
            workflow that is not wfc's.
        reads: With ``paths``, what that workflow's plan reads when it is not
            the same as what it writes; an empty list for a plan that reads
            nothing, whose engine then writes no input file.
        nodes: The pipeline's nodes.
        samples: The pipeline's samples.
        restores: Whether the plan restores the samples; the output file
            then lists the restore markers too (the input file always does).

    Returns:
        The files written: the input file, then the output file.
    """
    from wfc import layout

    if paths is not None:
        writes = list(paths)
        reads = writes if reads is None else list(reads)
    else:
        sentinels = [layout.run_sentinel_relpath(pipeline_id, n, s, "default")
                     for n in nodes for s in samples]
        markers = [layout.pipeline_sample_ready_relpath(pipeline_id, s)
                   for s in samples]
        reads = sentinels + markers
        writes = sentinels + (markers if restores else [])
    folder = _engine_lock_folder(root)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for kind, lines in (("input", reads), ("output", writes)):
        if not lines:
            continue
        number = 0
        while (folder / f"{number}.{kind}.lock").exists():
            number += 1
        path = folder / f"{number}.{kind}.lock"
        # Text mode, as the engine writes: the platform's line ends.
        path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        written.append(path)
    return written


@fake(
    boundary="subprocess.Popen -- the engine process; Snakefile writing, the "
             "load, the freeze, launch preparation and everything wfc "
             "decides about the engine's lock run for real",
    preserves="the argv of every engine start, whether the project's "
              "engine-start lock file existed at each, and the names in the "
              "project's lock folder at each; with a pipeline to lock for, "
              "the engine takes its lock files at its start "
              "(leave_engine_lock) and gives them back when it is waited "
              "on, unless it is killed; every non-snakemake command reaches "
              "the real Popen; the engine process reports the pid of a "
              "process that has ended unless the test names a live one",
    not_proven="that the engine takes a lock, refuses one it meets, or "
               "leaves its own when it is killed",
    backed_by="pm_mvp::tests.integration.test_run_after_cancel::"
              "test_a_run_after_a_cancelled_pipeline_starts_and_completes",
)
@contextmanager
def fake_locking_engine(*, returncode: int = 0, launch=None, on_wait=None,
                        locks_for: str | None = None, killed: bool = False,
                        engine_pid: int | None = None):
    """Patch ``subprocess.Popen`` with an engine that can hold its lock.

    Args:
        returncode: What the engine's ``wait()`` returns.
        launch: Optional ``launch(argv, **popen_kwargs)`` hook run at each
            engine start, after the engine took its lock.
        on_wait: Optional no-argument hook run when the engine is waited
            on, while it still holds its lock.
        locks_for: The pipeline the engine runs; it then takes its lock
            files at its start. None for an engine that takes no lock.
        killed: Whether the engine is killed, so its lock files stay; an
            engine that ends by itself gives them back.
        engine_pid: The pid the engine process reports; by default the pid
            of a process that has already ended, so the engine reads as gone
            once it is on record.

    Yields:
        The :class:`LockingEngine` record.
    """
    from wfc import layout

    seen = LockingEngine(engine_pid if engine_pid is not None else _ended_pid())
    real_popen = _sp.Popen

    def spawn(cmd, *args, **kwargs):
        argv = list(cmd) if isinstance(cmd, (list, tuple)) else [cmd]
        if not (argv[0] == "snakemake" or argv[1:3] == ["-m", "snakemake"]):
            return real_popen(cmd, *args, **kwargs)
        root = Path(kwargs["cwd"])
        folder = _engine_lock_folder(root)
        seen.start_lock_held.append(layout.engine_start_lock_path(root).exists())
        seen.locks_met.append(
            sorted(p.name for p in folder.iterdir()) if folder.is_dir() else [])
        seen.launches.append(argv)
        held = leave_engine_lock(root, locks_for) if locks_for is not None else []
        if launch is not None:
            launch(argv, **kwargs)

        def wait(*_args, **_kwargs):
            if on_wait is not None:
                on_wait()
            if not killed:
                for path in held:
                    path.unlink(missing_ok=True)
                if held:
                    try:
                        folder.rmdir()
                    except OSError:
                        pass
            return returncode

        engine = MagicMock()
        engine.wait.side_effect = wait
        engine.returncode = returncode
        engine.pid = seen.engine_pid
        return engine

    with patch("subprocess.Popen", side_effect=spawn):
        yield seen


class TableProcess:
    """One process of a :func:`fake_process_table`.

    Args:
        pid: The process id.
        argv: Its command line.
        cwd: Its working directory, or None for one that cannot be read
            (``cwd()`` raises ``psutil.AccessDenied``).
        cmdline_denied: Whether its command line cannot be read
            (``cmdline()`` raises ``psutil.AccessDenied``); its name, the
            program of *argv*, still can.
    """

    def __init__(self, pid: int, argv: list[str], cwd: str | None, *,
                 cmdline_denied: bool = False):
        self.pid = pid
        self._argv = list(argv)
        self._cwd = cwd
        self._cmdline_denied = cmdline_denied

    def cmdline(self) -> list[str]:
        import psutil

        if self._cmdline_denied:
            raise psutil.AccessDenied(self.pid)
        return list(self._argv)

    def name(self) -> str:
        return Path(self._argv[0]).name if self._argv else ""

    def cwd(self) -> str:
        import psutil

        if self._cwd is None:
            raise psutil.AccessDenied(self.pid)
        return self._cwd


@fake(
    boundary="wfc.execution.recovery._process_table -- the machine's process "
             "table, as the engine-lock release reads it",
    preserves="everything the release decides from it: which command lines "
              "are the engine's, which names could be an engine's when the "
              "command line cannot be read, the working-directory "
              "comparison, and an unreadable working directory counting as "
              "running",
    not_proven="what psutil reports for a real Snakemake process on each "
               "platform",
    backed_by="pm_mvp::tests.integration.test_run_after_cancel::"
              "test_a_run_after_a_cancelled_pipeline_starts_and_completes",
)
def fake_process_table(monkeypatch, processes=()) -> None:
    """Replace the process table the engine-lock release reads.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        processes: The :class:`TableProcess` entries; none by default, so a
            Snakemake running elsewhere on the machine is never seen.
    """
    from wfc.execution import recovery

    table = list(processes)
    monkeypatch.setattr(recovery, "_process_table", lambda: list(table))


@fake(
    boundary="wfc.execution.engine_ledger.where_this_runs -- the mark of "
             "where this process runs (the machine's own id and name, the "
             "operating system, the process table's id, the boot time), as "
             "an engine start records it and a release compares it",
    preserves="everything read from the mark: the ledger entry written with "
              "it, the reading of an entry's mark against this process's "
              "(from here, from an earlier boot of this machine, from "
              "elsewhere), and the machine name a left-alone line carries",
    not_proven="that two real places (two machines, a Linux subsystem and "
               "its Windows host, a container) report marks that differ, and "
               "that a machine reports the same id after a restart",
    backed_by="undrivable: one test process runs in one place; the marks of "
              "this machine's Windows, its Linux subsystem and a container "
              "were read by hand and differ",
)
def fake_runs_where(monkeypatch, *, machine: str = "this-machine",
                    system: str = "ThisOS", booted: float = 1_000_000.0,
                    machine_id: str | None = "this-machine-id",
                    pid_namespace: str | None = None) -> None:
    """Replace the mark of where this process runs.

    Call it again with other values to stand somewhere else: an entry
    written before the second call then reads as written elsewhere, or at
    an earlier boot of this machine.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        machine: The machine's name.
        system: The operating system's name.
        booted: The boot time, seconds since the epoch.
        machine_id: The machine's own id; None for a machine that has none
            wfc can read.
        pid_namespace: The id of the process table the process lives in;
            None where the system has one table.
    """
    from wfc.execution import engine_ledger

    mark = engine_ledger.RunsWhere(machine=machine, system=system, booted=booted,
                                   machine_id=machine_id,
                                   pid_namespace=pid_namespace)
    monkeypatch.setattr(engine_ledger, "where_this_runs", lambda: mark)


@fake(
    boundary="wfc.execution.engine_ledger.process_identity -- the creation "
             "time an engine start puts on record, as the system reported it "
             "at that moment",
    preserves="the pid on record and everything read from the entry "
              "afterwards: the release's comparison of the recorded creation "
              "time, and of the time between boot and creation, with what "
              "the process table reports now; a process whose creation time "
              "cannot be read is recorded with none, as in production",
    not_proven="that a system moves the creation times it reports when its "
               "clock is corrected, or by how much",
    backed_by="undrivable: a test cannot correct the machine's clock; a "
              "Linux subsystem's boot time was read by hand 35 s apart with "
              "no restart between the readings",
)
def shift_recorded_creation(monkeypatch, seconds: float) -> None:
    """Record engine creation times *seconds* later than the system reports.

    Together with a :func:`fake_runs_where` whose boot time is moved by the
    same amount, an entry then reads as one written before the system's
    clock was corrected: its boot time and its creation time both differ
    from what is read now, the time between them does not.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``; use its ``context()``
            to record one entry this way.
        seconds: What is added to each creation time put on record.
    """
    from wfc.execution import engine_ledger

    real = engine_ledger.process_identity

    def shifted(pid: int):
        identity = real(pid)
        if identity.created is None:
            return identity
        return type(identity)(pid=identity.pid, created=identity.created + seconds)

    monkeypatch.setattr(engine_ledger, "process_identity", shifted)


@fake(
    boundary="wfc.execution.pipeline.prepare_launch and "
             "load_pipeline_from_document -- run_pipeline's load stage",
    preserves="everything before the stage: variable substitution, the "
              "database reachability check, the document read",
    not_proven="that the load produces a launchable pipeline; a stubbed "
               "loader's refusal is the test's own, not the loader's",
    backed_by="pm_mvp::tests.test_run_pipeline_variables::"
              "test_run_pipeline_substitutes_variables_before_the_load",
)
def stub_pipeline_stage(monkeypatch, *, prepare_launch=None,
                        load_document=None) -> None:
    """Replace one or both functions of run_pipeline's load stage.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        prepare_launch: Replacement for ``prepare_launch`` (a recorder that
            must never be reached, say). ``None`` leaves it real.
        load_document: Replacement for ``load_pipeline_from_document``
            (a callable raising the refusal under test). ``None`` leaves
            it real.
    """
    from wfc.execution import pipeline as pipeline_mod

    if prepare_launch is not None:
        monkeypatch.setattr(pipeline_mod, "prepare_launch", prepare_launch)
    if load_document is not None:
        monkeypatch.setattr(pipeline_mod, "load_pipeline_from_document",
                            load_document)


@fake(
    boundary="wfc.execution.record.complete_run / _write_outcome and "
             "wfc.execution.lifecycle.finish_failed / finish_succeeded -- "
             "the record phase's writers",
    preserves="whatever the replacement delegates to: a counting wrapper "
              "keeps the write, a refusing one keeps nothing",
    not_proven="that the run row and its outcome sidecar were written",
    backed_by="pm_mvp::tests.integration.test_containerized_step_runs::"
              "test_run_step_in_container_writes_output_to_host",
)
def stub_record_writers(monkeypatch, *, complete_run=None, write_outcome=None,
                        finish_failed=None, finish_succeeded=None) -> None:
    """Replace any of the four record-phase writers.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        complete_run: Replacement for ``record.complete_run``.
        write_outcome: Replacement for ``record._write_outcome``.
        finish_failed: Replacement for ``lifecycle.finish_failed``.
        finish_succeeded: Replacement for ``lifecycle.finish_succeeded``.
    """
    from wfc.execution import lifecycle, record

    for module, attr, replacement in (
        (record, "complete_run", complete_run),
        (record, "_write_outcome", write_outcome),
        (lifecycle, "finish_failed", finish_failed),
        (lifecycle, "finish_succeeded", finish_succeeded),
    ):
        if replacement is not None:
            monkeypatch.setattr(module, attr, replacement)


class _NullSession:
    """A session that finds nothing and writes nothing."""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def exec(self, *a, **kw):
        class _R:
            def first(self):
                return None
        return _R()

    def add(self, *a, **kw):
        pass

    def execute(self, *a, **kw):
        pass

    def flush(self):
        pass

    def commit(self):
        pass


@fake(
    boundary="the phase modules' claim (pre_run), record (complete_run), "
             "resolve_input, get_project_root and get_session -- everything "
             "run_step's phases read or write, stubbed together",
    preserves="dispatch's own control flow up to and including container "
              "resolution, over a project directory with no database",
    not_proven="anything a phase would have read from or written to the "
               "database; the run reaches the container-resolution branch "
               "and nothing else is real",
    backed_by="pm_mvp::tests.integration.test_containerized_step_runs::"
              "test_run_step_in_container_writes_output_to_host",
)
def stub_runtime_phases(monkeypatch, project_dir: Path) -> None:
    """Stub the phases around dispatch so run_step reaches container resolution.

    The justification: a test about dispatch refusing an env with no
    container record wants the refusal's message and exit code, and the
    claim and record phases on either side would need a database to say
    anything at all.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        project_dir: The project root every phase's ``get_project_root``
            reports.
    """
    import importlib

    from wfc.persistence import reset_engine

    monkeypatch.setenv("WFC_PROJECT_ROOT", str(project_dir))
    reset_engine()

    resolve_mod = importlib.import_module("wfc.storage.resolve")
    from wfc.execution import claim as claim_mod, record as record_mod

    phase = {name: importlib.import_module(f"wfc.execution.{name}")
             for name in ("claim", "materialize", "dispatch", "collect",
                          "record", "run_step")}
    monkeypatch.setattr(claim_mod, "pre_run", lambda **kw: ("NEW", 42))
    monkeypatch.setattr(record_mod, "complete_run", lambda **kw: None)
    for mod in phase.values():
        monkeypatch.setattr(mod, "get_project_root", lambda: project_dir)
    monkeypatch.setattr(resolve_mod, "resolve_input", lambda **kw: None)
    monkeypatch.setattr(phase["claim"], "get_session", lambda: _NullSession())
    for name in ("collect", "record"):
        monkeypatch.setattr(phase[name], "write_transaction", lambda: _NullSession())


@fake(
    boundary="wfc.execution.run_step.run_claim -- wrapped to call the real "
             "claim through, then unlink the snapshot script it resolved, "
             "so the file is gone by dispatch",
    preserves="everything: the real claim (the resolver, the verify rule, "
              "the row and the cache key), dispatch's host-side existence "
              "check and the failed record tail",
    not_proven="that a script can vanish between claim and dispatch in a "
               "real run; only what dispatch does when it has",
    backed_by="undrivable: the claim's resolver refuses a missing script, "
              "so the only real route to dispatch's check is the file going "
              "between two phases of one run_step call, a race no "
              "production path sequences",
)
def lose_claimed_script(monkeypatch) -> None:
    """Make the claimed script (in the version's extracted copy) vanish
    between claim and dispatch.

    The resolver refuses a missing script at the claim, so dispatch's own
    host-side check is reached only when the file goes after the claim
    resolved it. The wrapper calls the real claim and, on a successful
    claim, deletes the script it names.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
    """
    import importlib

    orchestrator = importlib.import_module("wfc.execution.run_step")
    real_claim = orchestrator.run_claim

    def claim_then_lose_the_script(*args, **kwargs):
        claim = real_claim(*args, **kwargs)
        if claim.get("ok"):
            Path(claim["script_path"]).unlink()
        return claim

    monkeypatch.setattr(orchestrator, "run_claim", claim_then_lose_the_script)


@fake(
    boundary="wfc.execution.claim.compose_cache_key -- wrapped to compose the "
             "real key, then run a caller-given production registration "
             "before pre_run's verify step reads the snapshot",
    preserves="everything: the real key recipe, a real register_method "
              "(copy, commit, version row) and the real verify rule; only "
              "the moment the registration lands is chosen",
    not_proven="that a registration can interleave with a claim in a real "
               "run; only what the claim does when one has",
    backed_by="undrivable: the window is between two reads inside one "
              "pre_run call, a race no production path sequences",
)
def register_during_claim(monkeypatch, register) -> None:
    """Land a registration between the claim's key composition and its verify.

    The claim composes its cache key over the registered snapshot (pre_run
    step 3) and then verifies the snapshot (step 4). A registration landing
    between the two would key the run on one version's code and record
    another. The wrapper composes the real key and then calls *register*,
    which performs a production registration, once.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        register: A no-argument callable that registers the method again
            through production; called after the first key composition.
    """
    import importlib

    claim_mod = importlib.import_module("wfc.execution.claim")
    real_compose = claim_mod.compose_cache_key
    pending = [register]

    def compose_then_register(*args, **kwargs):
        composed = real_compose(*args, **kwargs)
        if pending:
            pending.pop()()
        return composed

    monkeypatch.setattr(claim_mod, "compose_cache_key", compose_then_register)


@fake(
    boundary="wfc.execution.run_step.run_claim -- wrapped to call the real "
             "claim through, then run a caller-given production registry "
             "change (a method registration, or an env's removal) once, "
             "before dispatch launches the claimed script",
    preserves="everything: the real claim (the resolver, the verify rule, "
              "the row and the cache key), a real register_method (copy, "
              "commit, version row) or delete_env, dispatch's env "
              "resolution and pre-launch check, and the failed record "
              "tail; only the moment the change lands is chosen",
    not_proven="that a registration can interleave with one run_step call "
               "in a real run; only what dispatch does when one has",
    backed_by="undrivable: the window is between two phases of one "
              "run_step call, a race no production path sequences",
)
def register_after_claim(monkeypatch, register) -> None:
    """Land a registration between a step's claim and its dispatch.

    The claim records the run under the version it verified; a registration
    landing before dispatch launches would run other code under that
    version and key. The wrapper calls the real claim and, on a successful
    claim, calls *register* (a production registration) once.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        register: A no-argument callable that changes the registry through
            production (registers the method again, or removes its env);
            called after the first successful claim.
    """
    import importlib

    orchestrator = importlib.import_module("wfc.execution.run_step")
    real_claim = orchestrator.run_claim
    pending = [register]

    def claim_then_register(*args, **kwargs):
        claim = real_claim(*args, **kwargs)
        if claim.get("ok") and pending:
            pending.pop()()
        return claim

    monkeypatch.setattr(orchestrator, "run_claim", claim_then_register)


@fake(
    boundary="wfc.execution.claim.HEARTBEAT_INTERVAL_SECONDS / "
             "STALL_WINDOW_SECONDS -- the claim heartbeat's interval and the "
             "stall window a waiting claim allows a still heartbeat",
    preserves="everything: the real claim, the running-claim index, the "
              "wait, the heartbeat thread and the compare-and-set take-over; "
              "only the two durations are shorter",
    not_proven="the production durations (5 s, 60 s); only the rule they time",
    backed_by="undrivable: the production window is a minute of wall time "
              "per abandoned claim, which no unit test waits out",
)
def short_claim_stall_window(monkeypatch, *, interval: float = 0.05,
                             window: float = 0.5) -> None:
    """Shorten the claim heartbeat's interval and the stall window.

    A test that abandons a held claim (the harness stops a run after its
    claim phase, as a killed process would) and then claims the same key
    again waits one stall window before the second claim takes the first
    over; this keeps that wait short.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        interval: Seconds between heartbeat advances.
        window: Seconds of still heartbeat before a waiter takes over.
    """
    import importlib

    claim_mod = importlib.import_module("wfc.execution.claim")
    monkeypatch.setattr(claim_mod, "HEARTBEAT_INTERVAL_SECONDS", interval)
    monkeypatch.setattr(claim_mod, "STALL_WINDOW_SECONDS", window)


@fake(
    boundary="psutil.Process.terminate / kill -- the signals the cancel "
             "operation sends an engine's process tree",
    preserves="everything else: the identity probe, the tree walk, the row "
              "flip and the record's removal; only the two signals raise "
              "AccessDenied, as a process owned by another user does",
    not_proven="a real permission refusal by the operating system",
    backed_by="undrivable: the test user owns every process it can start, so "
              "no real kill of one is refused",
)
def deny_process_kill(monkeypatch) -> None:
    """Make every terminate and kill of a process raise ``psutil.AccessDenied``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
    """
    import psutil

    def _denied(proc):
        raise psutil.AccessDenied(proc.pid)

    monkeypatch.setattr(psutil.Process, "terminate", _denied)
    monkeypatch.setattr(psutil.Process, "kill", _denied)


@fake(
    boundary="pathlib.Path.write_text of the pipeline record's temporary file, "
             "for a record that names an engine -- the write that puts a "
             "started engine's identity on record",
    preserves="everything else: the record's first write (no engine yet), "
              "its lock, the read before the write, the temporary file's "
              "clean-up and the PipelineRecordError the store raises; every "
              "other file's real write; what the record held before stays on "
              "disk",
    not_proven="that a real refusal raises exactly the PermissionError the "
               "replacement raises",
    backed_by="undrivable: the record's first write must land and a later "
              "write of the same file in the same directory fail, which no "
              "permission change produces the same way on every platform",
)
def refuse_engine_record(monkeypatch, *, times: int | None = None) -> list[str]:
    """Refuse the pipeline record's writes that put an engine on record.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        times: How many such writes are refused before the rest land; None
            refuses every one.

    Returns:
        The paths of the refused writes, filled as they are refused.
    """
    import json as _json
    import pathlib

    from wfc import layout

    real = pathlib.Path.write_text
    refused: list[str] = []
    prefix = f"{layout.PIPELINE_RECORD_FILENAME}."

    def write_text(self, data, *args, **kwargs):
        if (self.name.startswith(prefix) and self.name.endswith(".tmp")
                and (times is None or len(refused) < times)):
            try:
                engine = _json.loads(data).get("engine")
            except (ValueError, AttributeError):
                engine = None
            if engine is not None:
                refused.append(str(self))
                raise PermissionError(13, "Permission denied", str(self))
        return real(self, data, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "write_text", write_text)
    return refused


@fake(
    boundary="wfc.canvas.routes.logs._LOG_LIVE_MAX_WALL_SECONDS -- how long a "
             "live log stream polls before it ends on its own",
    preserves="everything: the snapshot, the polling, the event ids and the "
              "terminal event; only the stream's wall-time guard is shorter",
    not_proven="the production guard (one hour)",
    backed_by="undrivable: the test client reads a response whole, so a live "
              "stream must end by itself, and the production guard is an hour",
)
def short_log_stream_wall(monkeypatch, seconds: float) -> None:
    """Shorten the live log stream's wall-time guard.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        seconds: How long a live stream polls before it ends.
    """
    import importlib

    logs_mod = importlib.import_module("wfc.canvas.routes.logs")
    monkeypatch.setattr(logs_mod, "_LOG_LIVE_MAX_WALL_SECONDS", seconds)


@fake(
    boundary="wfc.execution.dispatch._run_method_subprocess -- the container "
             "launch, interrupted as Ctrl-C (or a killed process) interrupts "
             "it while the method runs",
    preserves="everything before the launch for real: the step's record, "
              "materialize, the run context, the argv and the variables; the "
              "launch raises KeyboardInterrupt before any process exists",
    not_proven="a real SIGINT delivered to the wfc process mid-launch",
    backed_by="undrivable: a test cannot send its own process Ctrl-C while "
              "one call is in flight without interrupting the test runner",
)
def interrupt_method_process(monkeypatch) -> None:
    """Make every container launch raise ``KeyboardInterrupt``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
    """
    from wfc.execution import dispatch as _dispatch

    def _interrupted(cmd, *, cwd, env, stdout_log, stderr_log):
        raise KeyboardInterrupt

    monkeypatch.setattr(_dispatch, "_run_method_subprocess", _interrupted)


#: What the upstream's run-id sidecar holds while the refused claim reads it.
NOT_A_RUN_ID = "not-a-run-id"


@fake(
    boundary="wfc.execution.run_step.run_claim -- wrapped to overwrite the "
             "upstream's run-id sidecar just before one node's claim and put "
             "it back once the claim returns",
    preserves="everything: the real claim and its real sidecar check, which "
              "refuses the claim; the real claim-refusal sidecar, the "
              "pipeline-end walk and every row after it",
    not_proven="how a sidecar comes to disagree with its run in a real "
               "pipeline; only what a refused claim leaves behind",
    backed_by="undrivable: in the one test that uses it "
              "(tests/test_run_recorded_values.py::"
              "test_every_row_of_a_launched_pipeline_names_its_document), the "
              "driven claim refusal (an upstream's method deletes the refused "
              "step's version list as it runs) cannot hold the subject: "
              "run_pipeline loads the document again after the stub rung has "
              "run the claims, so the load itself would refuse, and the "
              "second launch's upstream is a cache hit that runs no method",
)
def refuse_claim_after_load(monkeypatch, node_id: str, upstream_id: str) -> None:
    """Make *node_id*'s claim refuse, after the load and after its upstream ran.

    Just before the node's claim runs, the run-id sidecar of *upstream_id*
    (the method node the link feeds from) is overwritten with text that
    names no run, and it is put back once the claim returns. Production's
    own sidecar check refuses the claim, saying the sidecar holds
    ``NOT_A_RUN_ID``, which is not a run id. Stub rung only: the stub rung's
    phase recorder wraps this wrapper, since it captures the phase function
    at each target; the engine rung's claims run in processes of their own.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        node_id: The node whose claim is refused.
        upstream_id: The method node feeding it, whose sidecar its claim
            reads.
    """
    import importlib

    from wfc import layout
    from wfc.persistence import project_root as get_project_root

    orchestrator = importlib.import_module("wfc.execution.run_step")
    real_claim = orchestrator.run_claim

    def claim_over_a_bad_sidecar(*args, **kwargs):
        if kwargs.get("node_id") != node_id:
            return real_claim(*args, **kwargs)
        sidecar = layout.run_id_sidecar_path(
            get_project_root(), kwargs["pipeline_id"], upstream_id,
            kwargs["sample"], kwargs["variant"])
        kept = sidecar.read_text(encoding="utf-8")
        sidecar.write_text(NOT_A_RUN_ID, encoding="utf-8")
        try:
            return real_claim(*args, **kwargs)
        finally:
            # Only the refused claim reads the overwritten record; the
            # harness's own observation reads the real one afterwards.
            sidecar.write_text(kept, encoding="utf-8")

    monkeypatch.setattr(orchestrator, "run_claim", claim_over_a_bad_sidecar)
