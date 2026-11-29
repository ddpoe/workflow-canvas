"""wfc removes only the lock files that name a pipeline it has on record here as gone.

A killed engine leaves its lock in ``<project>/.snakemake/locks``: a file
listing the paths its plan reads and one listing those it writes, each kind
numbered on its own, so each file an engine of wfc's leaves names its
pipeline in its own lines. These tests drive the production launch,
ending, cancel and close-out over a project that holds lock files, with the
engine process faked at ``subprocess.Popen`` (``fake_locking_engine``), the
lock files written as the engine writes them (``leave_engine_lock``), the
process table the release reads replaced (``fake_process_table``) and, where
an engine was started somewhere else, the mark of where this process runs
replaced (``fake_runs_where``). Engines are put on record through
production: by the launch itself, or by ``add_engine_entry``. What is removed
is read off the lock folder itself, byte for byte.

The cancel with a live owner runs the real ``run_pipeline`` and the real
``cancel_recorded_pipeline`` on two threads, with the cancel's container
stop held open at the registered ``fake_container_daemon``, and also says
when the owner prints its summary.
"""

from __future__ import annotations

import json
import os
import re
import threading

import pytest
from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.fixtures.conftest import ended_process, mocked_snakemake
from tests.fixtures.fakes import fake_container_daemon, stub_docker_image_inspect
from tests.fixtures.fakes.engine import (
    TableProcess,
    fake_locking_engine,
    fake_process_table,
    fake_runs_where,
    leave_engine_lock,
    shift_recorded_creation,
)
from tests.harness import Scenario, completed, node, run_scenario, selector, wire
from wfc.environments import container_labels
from wfc.execution import cancel_recorded_pipeline, close_out_pipeline, read_pipeline_record
from wfc.execution.lifecycle import pipeline_status
from wfc.execution.pipeline_record import ENTRY_POINT_CLI, write_pipeline_record
from wfc import layout
from wfc.execution.engine_ledger import add_engine_entry, read_engine_entries
from wfc.execution.recovery import ENGINE_LOCK_RELEASED_LINE
from wfc.orchestration import (
    ENGINE_LOCK_REFUSAL,
    could_be_engine_name,
    is_engine_command,
    read_engine_locks,
)
from wfc.persistence import Run, get_session

A_S1 = ("a", "S1", "default")
A_S2 = ("a", "S2", "default")
REACH_SECONDS = 60
OWNER_WATCH_SECONDS = 3
RELEASE_FAILED = "could not release the Snakemake lock in this project"
REMOVE_BY_HAND = ("If nothing is running in this project, delete the folder "
                  ".snakemake/locks and run again.")
#: What a line printed before the engine has answered says the user can do.
REMOVE_IF_REFUSED = ("If the engine refuses this run and nothing is running in "
                     "this project, delete the folder .snakemake/locks and run "
                     "again.")
NO_RECORD_LINE = ("This project holds a Snakemake lock that wfc has no record "
                  "of, so it is left alone. " + REMOVE_IF_REFUSED)
NO_RECORD_FIRST = ("Snakemake could not lock the project directory. It holds a "
                   "lock that wfc has no record of. " + REMOVE_BY_HAND)
ENGINE_LOCK_TEXT = ("LockException:\nError: Directory cannot be locked. Please "
                    "make sure that no other Snakemake process is trying to "
                    "create the same files in the following directory:\n")
OTHER = "another-pipeline"
LIVE = "a-live-pipeline"
UNRECORDED = "a-pipeline-not-on-record"
#: What the lock files of a workflow that is not wfc's list.
OTHER_WORKFLOW = ["results/counts.tsv", "results/plot.png"]
#: The boot ``fake_runs_where`` stands in by default, and one before it.
THIS_BOOT = 1_000_000.0
EARLIER_BOOT = 500_000.0
#: How far a boot time was seen to move with no restart.
CLOCK_MOVED = 35.0
TABLE_A = "pid:[4026532001]"
TABLE_B = "pid:[4026532002]"
#: Where an entry was written, and where the launch then stands, for each way
#: an entry whose engine is gone reads as written here.
JUDGED_HERE = {
    "boot-read-35s-earlier": ({}, {"booted": THIS_BOOT - CLOCK_MOVED}),
    "boot-read-35s-later": ({}, {"booted": THIS_BOOT + CLOCK_MOVED}),
    "restarted-machine-with-one-process-table": ({"booted": EARLIER_BOOT}, {}),
    "same-process-table-earlier-boot-time": (
        {"booted": EARLIER_BOOT, "pid_namespace": TABLE_A},
        {"pid_namespace": TABLE_A}),
    "no-machine-id-same-process-table": (
        {"machine_id": None, "pid_namespace": TABLE_A, "booted": THIS_BOOT + 2.0},
        {"machine_id": None, "pid_namespace": TABLE_A}),
    "no-machine-id-same-boot": (
        {"machine_id": None, "booted": THIS_BOOT + 2.0}, {"machine_id": None}),
}
#: The same two places, for each way an entry reads as written elsewhere.
ELSEWHERE = {
    "elsewhere-machine": ({"machine": "lab-linux-7"}, {}),
    "elsewhere-system": ({"system": "OtherOS"}, {}),
    "elsewhere-machine-and-system": (
        {"machine": "lab-linux-7", "system": "OtherOS"}, {}),
    "elsewhere-machine-id-earlier-boot": (
        {"machine_id": "another-machine-id", "booted": EARLIER_BOOT}, {}),
    "elsewhere-machine-id-on-the-entry-only": ({}, {"machine_id": None}),
    "elsewhere-machine-id-here-only": ({"machine_id": None}, {}),
    "elsewhere-no-machine-id-boots-disagree": (
        {"machine_id": None, "booted": EARLIER_BOOT}, {"machine_id": None}),
    "elsewhere-no-machine-id-same-process-table-boots-35s-apart": (
        {"machine_id": None, "pid_namespace": TABLE_A,
         "booted": THIS_BOOT - CLOCK_MOVED},
        {"machine_id": None, "pid_namespace": TABLE_A}),
    "elsewhere-no-machine-id-process-table-on-one-side": (
        {"machine_id": None}, {"machine_id": None, "pid_namespace": TABLE_A}),
    "elsewhere-process-table-same-boot": (
        {"pid_namespace": TABLE_A}, {"pid_namespace": TABLE_B}),
    "elsewhere-process-table-earlier-boot": (
        {"pid_namespace": TABLE_A, "booted": EARLIER_BOOT},
        {"pid_namespace": TABLE_B}),
    "elsewhere-process-table-later-boot": (
        {"pid_namespace": TABLE_A, "booted": 2_000_000.0},
        {"pid_namespace": TABLE_B}),
    "elsewhere-process-table-on-the-entry-only": (
        {"pid_namespace": TABLE_A, "booted": EARLIER_BOOT}, {}),
}
#: How far the boot time read now lies from the one read at the engine's
#: start, for each live engine met after the clock was corrected.
CLOCK_CORRECTED = {"engine-alive-boot-read-35s-earlier": -CLOCK_MOVED,
                   "engine-alive-boot-read-35s-later": CLOCK_MOVED}


def _cannot_tell(pipeline: str) -> str:
    return (f"pipeline {pipeline}, recorded on a machine named this-machine "
            f"that wfc cannot tell from this one")


def _elsewhere_who(pipeline: str, there: dict) -> str:
    """Who the left-alone line names for an entry written at *there*."""
    if "machine" in there or "system" in there:
        return (f"pipeline {pipeline} on {there.get('machine', 'this-machine')} "
                f"({there.get('system', 'ThisOS')})")
    return _cannot_tell(pipeline)


def _statuses(pid: str) -> list[str]:
    """The status of every row of the pipeline."""
    with get_session() as s:
        return [r.status for r in s.exec(
            select(Run).where(Run.pipeline_id == pid).order_by(Run.id)).all()]


def _lock_files(root) -> dict[str, bytes | None]:
    """Every entry of the project's lock folder with its bytes (None for a folder)."""
    locks = root / ".snakemake" / "locks"
    if not locks.is_dir():
        return {}
    return {p.name: (p.read_bytes() if p.is_file() else None)
            for p in sorted(locks.iterdir())}


def _left_alone_line(who: str) -> str:
    return (f"This project holds a Snakemake lock and something may still be "
            f"running here ({who}). The lock is left alone. "
            + REMOVE_IF_REFUSED)


def _left_alone_first(who: str) -> str:
    return (f"Snakemake could not lock the project directory. wfc left its "
            f"lock in place because {who} may still be running here. "
            + REMOVE_BY_HAND)


def _refused(argv, **kwargs) -> None:
    """The engine fails on its lock: its captured output says so."""
    if kwargs.get("stderr") is not None:
        kwargs["stderr"].write(ENGINE_LOCK_TEXT)


def _recorded_ids(root) -> list[str]:
    """The pipeline of every engine on record, oldest first."""
    return [entry.pipeline_id for entry in read_engine_entries(root)]


def _cut_off(root_fixture, monkeypatch, pid: str, *, cached: bool = False):
    """The chain sel -> a -> b over two samples, cut off with one a running.

    Args:
        root_fixture: The project root to build in.
        monkeypatch: An active ``pytest.MonkeyPatch``.
        pid: The pipeline's id.
        cached: When True, S1's a completed in an earlier pipeline, so this
            one reads it from the cache and is cut off with S2's a running;
            otherwise it is cut off with S1's a running.

    Returns:
        The built project.
    """
    scenario = Scenario(nodes=[selector(), node("a", inputs=[wire("sel")]),
                               node("b", inputs=[wire("a")])],
                        samples=["S1", "S2"], pipeline_id=pid,
                        prior_runs=[completed("a", sample="S1")] if cached else [])
    obs = run_scenario(scenario, root=root_fixture, monkeypatch=monkeypatch,
                       interrupted=A_S2 if cached else A_S1, pipeline_end=False)
    return obs.project


def _launch(project, pid: str, **run_kwargs) -> BaseException | None:
    """Run the real ``run_pipeline`` for the project; return what it raised."""
    from wfc.execution import run_pipeline

    try:
        run_pipeline(pipeline_path=str(project.pipeline_json),
                     project_root=str(project.root), pipeline_id=pid, **run_kwargs)
    except Exception as exc:  # noqa: BLE001 - the engine's failure, read by the test
        return exc
    return None


def _dead_pipeline(root, pid: str, processes) -> None:
    """Give the cut-off pipeline a record whose owner is gone, for a close-out."""
    write_pipeline_record(root, pid, ENTRY_POINT_CLI, owner=ended_process(processes))


@workflow(purpose="A pipeline cancelled while its owner lives: the owner prints "
                  "its summary only once the cancel has cancelled the running "
                  "rows (every row in a column; status cancelled, or mixed "
                  "when one step was read from the cache before the cancel), "
                  "then, under the engine-start lock and with the rows "
                  "settled, removes the lock files the killed engine left, "
                  "which name the pipeline, says so once, and drops the "
                  "engine from the record")
@pytest.mark.parametrize("cached", [0, 1], ids=["all-cancelled", "one-cached"])
def test_a_cancelled_pipeline_summarises_settled_rows_and_releases_the_lock(
        git_project, monkeypatch, capsys, cached):
    pid = f"lock-cancel-live-owner-{cached}"
    口 = Step(step_num=1, name="Launch a pipeline whose engine holds its lock",
             purpose="One sample's a is in flight (the other's was read from "
                     "the cache, in the cached case); the engine took its "
                     "lock when it started and the owner waits on it")
    project = _cut_off(git_project, monkeypatch, pid, cached=bool(cached))
    root = project.root
    fake_process_table(monkeypatch)
    engine_started, engine_exit = threading.Event(), threading.Event()
    stop_entered, release_stop = threading.Event(), threading.Event()
    owner_done = threading.Event()
    owner_ending: list = []
    cancel_result: list = []
    later_calls: list[tuple[list[str], bool, bool]] = []

    def _engine(argv, **kwargs):
        engine_started.set()
        assert engine_exit.wait(REACH_SECONDS), "the engine was never let go"

    def _own():
        try:
            owner_ending.append(_launch(project, pid))
        finally:
            owner_done.set()

    def _cancel():
        try:
            cancel_result.append(cancel_recorded_pipeline(root, pid))
        except BaseException as exc:  # noqa: BLE001 - reported on the test's thread
            cancel_result.append(exc)

    def _on_docker_call(args):
        if not stop_entered.is_set():
            stop_entered.set()
            assert release_stop.wait(REACH_SECONDS), "the container stop was never let go"
            return
        later_calls.append((_statuses(pid), bool(_lock_files(root)),
                            layout.engine_start_lock_path(root).exists()))

    daemon = fake_container_daemon(monkeypatch)
    daemon.start(container_labels(root, pipeline_id=pid, run_id="1"))
    daemon.on_call = _on_docker_call
    gen_patch, _ = mocked_snakemake(1)
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    owner = threading.Thread(target=_own, name="owner")
    canceller = threading.Thread(target=_cancel, name="canceller")
    with gen_patch, fake_locking_engine(
            returncode=1, launch=_engine, locks_for=pid, killed=True) as engine:
        try:
            owner.start()
            assert engine_started.wait(REACH_SECONDS), owner_ending
            held = _lock_files(root)
            assert sorted(held) == ["0.input.lock", "0.output.lock"]

            口 = Step(step_num=2, name="Cancel, with the container stop held open",
                     purpose="The cancel holds the close-out lock and has not "
                             "yet cancelled the running row")
            canceller.start()
            assert stop_entered.wait(REACH_SECONDS), cancel_result
            assert "running" in _statuses(pid)

            口 = Step(step_num=3, name="The engine exits and the owner ends the run",
                     purpose="While the cancel is under way the owner prints no "
                             "summary and removes nothing")
            engine_exit.set()
            assert not owner_done.wait(OWNER_WATCH_SECONDS)
            assert "PIPELINE SUMMARY" not in capsys.readouterr().out
            assert _lock_files(root) == held
        finally:
            engine_exit.set()
            release_stop.set()
            for thread in (canceller, owner):
                if thread.ident is not None:
                    thread.join(REACH_SECONDS)

    口 = Step(step_num=4, name="The cancel finishes; the owner prints and releases",
             purpose="The summary's status is the pipeline status rule's "
                     "answer for the rows and its counts add up to the "
                     "total; the last container stop asked for is the "
                     "release's own, made after the rows were cancelled, with "
                     "the lock files still there and the engine-start lock "
                     "held; then the lock is gone")
    assert not owner.is_alive() and not canceller.is_alive()
    assert not isinstance(cancel_result[0], BaseException), cancel_result
    assert isinstance(owner_ending[0], RuntimeError), owner_ending
    out = capsys.readouterr().out
    assert "PIPELINE SUMMARY" in out
    status = "mixed" if cached else "cancelled"
    assert [line for line in out.splitlines() if line.startswith("Status: ")] \
        == [f"Status: {status}"]
    [counts] = [line for line in out.splitlines() if line.startswith("Total: ")]
    numbers = dict((name, int(n)) for name, n in re.findall(r"(\w+): (\d+)", counts))
    total = numbers.pop("Total")
    # In the cached case the pipeline also holds the row of the earlier run
    # the cache read came from: five rows, two of them completed.
    assert total == 4 + cached and sum(numbers.values()) == total, counts
    assert numbers["Cancelled"] == 4 - cached, counts
    assert numbers["Cached"] == cached and numbers["Passed"] == cached, counts
    rows, locked, start_lock_held = later_calls[-1]
    assert sorted(rows) == ["cancelled"] * (4 - cached) + ["completed"] * (2 * cached)
    assert status == pipeline_status((row, None) for row in rows)
    assert locked and start_lock_held
    assert _lock_files(root) == {}
    assert out.count(ENGINE_LOCK_RELEASED_LINE) == 1
    assert read_pipeline_record(root, pid) is None
    assert len(engine.launches) == 1 and engine.start_lock_held == [True]
    assert not layout.engine_start_lock_path(root).exists()
    assert read_engine_entries(root) == []


@workflow(purpose="Closing out a pipeline whose owner is gone (the recovery's "
                  "close-out, and a cancel that finds no owner), with its "
                  "engine on record here and gone and its lock files naming "
                  "it: the pipeline's labelled container is stopped while the "
                  "lock files are still there, then exactly those files are "
                  "removed (the lock folder stays), a line says a lock "
                  "was released, and the engine is dropped from the record")
@pytest.mark.parametrize("closer", ["close-out", "cancel"])
def test_a_close_out_releases_the_lock_its_dead_pipeline_left(
        tmp_project, monkeypatch, processes, capsys, closer):
    pid = f"lock-owner-gone-{closer}"
    project = _cut_off(tmp_project, monkeypatch, pid)
    root = project.root
    gone = ended_process(processes)
    write_pipeline_record(root, pid, ENTRY_POINT_CLI, owner=gone)
    add_engine_entry(root, pid, gone.pid)
    fake_process_table(monkeypatch)
    daemon = fake_container_daemon(monkeypatch)
    daemon.start(container_labels(root, pipeline_id=pid, run_id="1"))
    leave_engine_lock(root, pid)
    locked_at_call: list[bool] = []
    daemon.on_call = lambda args: locked_at_call.append(bool(_lock_files(root)))
    capsys.readouterr()

    with fake_locking_engine() as engine:
        if closer == "cancel":
            cancel_recorded_pipeline(root, pid)
        else:
            closed = close_out_pipeline(root, pid)
            assert closed.engine_lock is not None and closed.engine_lock.released

    assert engine.launches == []
    assert len(daemon.killed) == 1 and locked_at_call and all(locked_at_call)
    assert not layout.engine_start_lock_path(root).exists()
    assert _lock_files(root) == {}
    assert read_engine_entries(root) == []
    assert capsys.readouterr().out.count(ENGINE_LOCK_RELEASED_LINE) == 1
    assert "running" not in _statuses(pid)
    assert read_pipeline_record(root, pid) is None


@workflow(purpose="A launch into a project whose lock files name a pipeline "
                  "wfc has on record here with its engine gone stops that "
                  "pipeline's labelled container, removes the lock files, "
                  "says so once and then starts the engine, which meets no "
                  "lock: also when the recorded pipeline's owner is still "
                  "alive, when this machine's boot time reads 35 seconds "
                  "earlier or later than it did at the engine's start, when "
                  "a machine with one process table was restarted since, "
                  "when the process table is the same and the boot time "
                  "reads earlier, when neither side has a machine id, the "
                  "process tables are the same or unreadable on both sides "
                  "and the boot times agree, when the recorded pid now names "
                  "a process created at another time and another time after "
                  "boot, and when an unreadable process is not named like an "
                  "engine. A launch with no lock removes nothing and drops "
                  "the gone engine from the record. Either way the record "
                  "holds the launch's engine alone while it runs")
@pytest.mark.parametrize("case", ["engine-gone", "owner-alive-engine-gone",
                                  *JUDGED_HERE, "pid-reused",
                                  "unreadable-other-name", "no-lock"])
def test_a_launch_releases_a_lock_whose_recorded_engines_are_gone(
        git_project, monkeypatch, processes, capsys, case):
    pid = f"lock-launch-{case}"
    project = _cut_off(git_project, monkeypatch, pid)
    root = project.root
    table = []
    if case == "unreadable-other-name":
        table = [TableProcess(78, ["svchost.exe"], None, cmdline_denied=True)]
    fake_process_table(monkeypatch, table)
    daemon = fake_container_daemon(monkeypatch)
    theirs = daemon.start(container_labels(root, pipeline_id=OTHER, run_id="9"))
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    there, here = JUDGED_HERE.get(case, ({}, {}))
    fake_runs_where(monkeypatch, **there)
    if case == "pid-reused":
        # This process has the recorded pid; the engine on record was
        # created long before it, and as long before it after the boot.
        with monkeypatch.context() as recording:
            shift_recorded_creation(recording, -1000.0)
            add_engine_entry(root, OTHER, os.getpid())
    else:
        add_engine_entry(root, OTHER, ended_process(processes).pid)
    fake_runs_where(monkeypatch, **here)
    if case == "owner-alive-engine-gone":
        # This process stands for the other pipeline's owner, still ending.
        layout.pipeline_run_dir(root, OTHER).mkdir(parents=True)
        write_pipeline_record(root, OTHER, ENTRY_POINT_CLI)
    if case != "no-lock":
        leave_engine_lock(root, OTHER)
    locked_at_call: list[bool] = []
    daemon.on_call = lambda args: locked_at_call.append(bool(_lock_files(root)))
    on_record_while_running: list[list[str]] = []
    capsys.readouterr()

    gen_patch, _ = mocked_snakemake(1)
    with gen_patch, fake_locking_engine(
            returncode=1,
            on_wait=lambda: on_record_while_running.append(_recorded_ids(root)),
    ) as engine:
        ending = _launch(project, pid)

    assert isinstance(ending, RuntimeError), ending
    out = capsys.readouterr().out
    assert len(engine.launches) == 1 and engine.locks_met == [[]]
    if case == "no-lock":
        assert ENGINE_LOCK_RELEASED_LINE not in out
        assert daemon.killed == []
    else:
        assert out.count(ENGINE_LOCK_RELEASED_LINE) == 1
        assert daemon.killed == [theirs] and all(locked_at_call)
        assert _lock_files(root) == {}
    assert all(engine.start_lock_held)
    assert not layout.engine_start_lock_path(root).exists()
    assert on_record_while_running == [[pid]]


def _hold_the_lock(case: str, root, monkeypatch, processes) -> str | None:
    """Leave lock files that must stay, for the reason *case* names.

    Returns:
        Who the left-alone line names, or None for a lock wfc has no record of.
    """
    gone = ended_process(processes).pid
    table = [TableProcess(11, ["python", "-m", "snakemake"], str(root.parent)),
             TableProcess(12, ["python", "-m", "wfc", "canvas"], str(root))]
    who = None
    locked = True
    if case == "engine-alive":
        # This process stands for the other pipeline's live engine; the
        # pipeline's owner is gone.
        layout.pipeline_run_dir(root, OTHER).mkdir(parents=True)
        write_pipeline_record(root, OTHER, ENTRY_POINT_CLI,
                              owner=ended_process(processes))
        add_engine_entry(root, OTHER, os.getpid())
        who = f"pipeline {OTHER}"
    elif case in CLOCK_CORRECTED:
        # The engine lives; since its start the boot time and its creation
        # time both read differently, by the same amount.
        moved = CLOCK_CORRECTED[case]
        with monkeypatch.context() as recording:
            fake_runs_where(recording, booted=THIS_BOOT - moved)
            shift_recorded_creation(recording, -moved)
            add_engine_entry(root, OTHER, os.getpid())
        fake_runs_where(monkeypatch)
        who = f"pipeline {OTHER}"
    elif case in ELSEWHERE:
        there, here = ELSEWHERE[case]
        fake_runs_where(monkeypatch, **there)
        add_engine_entry(root, OTHER, gone)
        fake_runs_where(monkeypatch, **here)
        who = _elsewhere_who(OTHER, there)
    elif case == "entry-without-machine-id-or-process-table":
        # An entry as the ledger stored it before the mark had these parts.
        fake_runs_where(monkeypatch)
        add_engine_entry(root, OTHER, gone)
        ledger = layout.engine_starts_path(root)
        stored = json.loads(ledger.read_text(encoding="utf-8"))
        for entry in stored["entries"]:
            del entry["where"]["machine_id"], entry["where"]["pid_namespace"]
        ledger.write_text(json.dumps(stored), encoding="utf-8")
        who = _cannot_tell(OTHER)
    elif case in ("unrecorded-engine", "unreadable-directory"):
        add_engine_entry(root, OTHER, gone)
        cwd = str(root) if case == "unrecorded-engine" else None
        table.append(TableProcess(
            4242, ["python", "-m", "snakemake", "--cores", "4"], cwd))
        who = "a Snakemake process wfc did not start, pid 4242"
    elif case == "unreadable-python":
        add_engine_entry(root, OTHER, gone)
        table.append(TableProcess(77, ["python.exe"], None, cmdline_denied=True))
        who = "a process wfc cannot read, pid 77"
    elif case == "damaged-ledger":
        ledger = layout.engine_starts_path(root)
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text("{not json", encoding="utf-8")
    elif case == "missing-ledger":
        pass
    elif case == "entry-of-another-pipeline-only":
        # The engine on record here is gone, and it is not the lock's.
        add_engine_entry(root, LIVE, gone)
    elif case == "lock-of-another-workflow":
        # A gone engine is on record; the lock files name nothing of wfc's.
        add_engine_entry(root, OTHER, gone)
        leave_engine_lock(root, paths=OTHER_WORKFLOW)
        locked = False
    elif case == "lock-file-cannot-be-read":
        add_engine_entry(root, OTHER, gone)
        _, output = leave_engine_lock(root, OTHER)
        output.write_bytes(b"\xff\xfe\x00not text\x80")
        locked = False
    elif case == "lock-file-names-two-pipelines":
        add_engine_entry(root, OTHER, gone)
        add_engine_entry(root, LIVE, gone)
        first, _ = leave_engine_lock(root, OTHER)
        second, _ = leave_engine_lock(root, LIVE)
        first.write_bytes(first.read_bytes() + second.read_bytes())
        locked = False
    elif case == "stale-lock-beside-a-live-engines":
        add_engine_entry(root, OTHER, gone)
        add_engine_entry(root, LIVE, os.getpid())
        leave_engine_lock(root, OTHER)
        leave_engine_lock(root, LIVE)
        locked = False
        who = f"pipeline {LIVE}"
    elif case == "stale-lock-beside-one-from-elsewhere":
        fake_runs_where(monkeypatch)
        add_engine_entry(root, OTHER, gone)
        fake_runs_where(monkeypatch, machine="lab-linux-7", system="Linux")
        add_engine_entry(root, LIVE, gone)
        fake_runs_where(monkeypatch)
        leave_engine_lock(root, OTHER)
        leave_engine_lock(root, LIVE)
        locked = False
        who = f"pipeline {LIVE} on lab-linux-7 (Linux)"
    elif case == "stale-lock-beside-one-not-on-record":
        add_engine_entry(root, OTHER, gone)
        leave_engine_lock(root, OTHER)
        leave_engine_lock(root, UNRECORDED)
        locked = False
    else:
        assert case == "stale-lock-beside-another-workflows", case
        add_engine_entry(root, OTHER, gone)
        leave_engine_lock(root, OTHER)
        leave_engine_lock(root, paths=OTHER_WORKFLOW)
        locked = False
    fake_process_table(monkeypatch, table)
    if locked:
        leave_engine_lock(root, OTHER)
    return who


HELD = ["engine-alive", *CLOCK_CORRECTED, *ELSEWHERE,
        "entry-without-machine-id-or-process-table",
        "unrecorded-engine", "unreadable-directory", "unreadable-python",
        "damaged-ledger", "missing-ledger", "entry-of-another-pipeline-only",
        "lock-of-another-workflow", "lock-file-cannot-be-read",
        "lock-file-names-two-pipelines", "stale-lock-beside-a-live-engines",
        "stale-lock-beside-one-from-elsewhere",
        "stale-lock-beside-one-not-on-record",
        "stale-lock-beside-another-workflows"]


@workflow(purpose="A launch into a project that holds lock files wfc may not "
                  "remove (the pipeline they name has an engine on record "
                  "that is alive though its owner is gone, also when its "
                  "creation time and the machine's boot time both read 35 "
                  "seconds earlier or later than at its start; its entry was "
                  "written on another machine or operating system, under "
                  "another machine id, with a machine id readable on one "
                  "side only, with no machine id and boot times that "
                  "disagree, in another process table of a machine with the "
                  "same id and name whatever the boot times read, or before "
                  "the mark carried a machine id; a live engine process "
                  "nothing on record names; a process that cannot be read "
                  "and is named like a Python interpreter; no entry for the "
                  "named pipeline; lock files that name nothing of wfc's, "
                  "cannot be read, or name two pipelines; a gone pipeline's "
                  "lock beside the lock of a live engine, of one from "
                  "elsewhere, of one not on record, or of another workflow) "
                  "removes no file and stops no container at the launch or "
                  "at its own ending, says why and what to do, still starts "
                  "the engine, and when the engine fails on the lock the "
                  "failure's first line says why and what to do")
@pytest.mark.parametrize("case", HELD)
def test_a_launch_leaves_a_lock_alone_unless_the_record_shows_it_free(
        git_project, monkeypatch, processes, capsys, case):
    pid = f"lock-held-{case}"
    project = _cut_off(git_project, monkeypatch, pid)
    root = project.root
    daemon = fake_container_daemon(monkeypatch)
    daemon.start(container_labels(root, pipeline_id=OTHER, run_id="9"))
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    who = _hold_the_lock(case, root, monkeypatch, processes)
    held = _lock_files(root)
    capsys.readouterr()

    gen_patch, _ = mocked_snakemake(1)
    with gen_patch, fake_locking_engine(returncode=1, launch=_refused) as engine:
        ending = _launch(project, pid, capture_output=True)

    assert isinstance(ending, RuntimeError), ending
    assert len(engine.launches) == 1 and engine.locks_met == [sorted(held)]
    assert held and _lock_files(root) == held
    assert daemon.killed == []
    out = capsys.readouterr().out
    first = str(ending).splitlines()[0]
    if who is None:
        assert NO_RECORD_LINE in out.splitlines()
        assert first == NO_RECORD_FIRST
    else:
        assert _left_alone_line(who) in out.splitlines()
        assert first == _left_alone_first(who)
    assert ENGINE_LOCK_RELEASED_LINE not in out
    assert all(engine.start_lock_held)
    assert not layout.engine_start_lock_path(root).exists()


@workflow(purpose="A close-out in a project that holds lock files wfc may not "
                  "remove (the named pipeline's engine on record is alive; "
                  "its entry was written on another machine, or in another "
                  "process table of a machine with the same id and name; no "
                  "entry; lock files of another workflow, or one that cannot "
                  "be read; a gone pipeline's lock beside a live engine's or "
                  "another workflow's) ends the pipeline, removes no file, "
                  "stops no other pipeline's container, drops no entry a "
                  "lock file names, prints no line about the lock, and "
                  "reports who holds it")
@pytest.mark.parametrize("case", [
    "engine-alive", "elsewhere-machine", "elsewhere-process-table-earlier-boot",
    "missing-ledger", "lock-of-another-workflow", "lock-file-cannot-be-read",
    "stale-lock-beside-a-live-engines", "stale-lock-beside-another-workflows"])
def test_a_close_out_leaves_a_lock_alone_unless_the_record_shows_it_free(
        tmp_project, monkeypatch, processes, capsys, case):
    pid = f"lock-close-out-held-{case}"
    project = _cut_off(tmp_project, monkeypatch, pid)
    root = project.root
    daemon = fake_container_daemon(monkeypatch)
    daemon.start(container_labels(root, pipeline_id=OTHER, run_id="9"))
    _dead_pipeline(root, pid, processes)
    who = _hold_the_lock(case, root, monkeypatch, processes)
    recorded = _recorded_ids(root)
    held = _lock_files(root)
    capsys.readouterr()

    with fake_locking_engine() as engine:
        closed = close_out_pipeline(root, pid)

    assert closed.record_removed and "running" not in _statuses(pid)
    assert engine.launches == []
    assert held and _lock_files(root) == held
    assert daemon.killed == []
    named = read_engine_locks(root).mentioned
    assert [p for p in _recorded_ids(root) if p in named] == [
        p for p in recorded if p in named]
    assert closed.engine_lock is not None and not closed.engine_lock.released
    assert closed.engine_lock.running == who
    assert closed.engine_lock.no_record is (who is None)
    captured = capsys.readouterr()
    assert "Snakemake lock" not in captured.out + captured.err


@workflow(purpose="After an engine wfc recorded here has ended by itself and "
                  "given its lock back, lock files that are not that "
                  "engine's (another workflow's, which name nothing of "
                  "wfc's; or a pipeline's that wfc has no entry for) are "
                  "never removed on the strength of the ended engine's "
                  "entry: not at the next launch, which says wfc has no "
                  "record of the lock and what to do, not at the ending of a "
                  "run during which they appeared, and not at a close-out; "
                  "whether the ended engine's entry was dropped at its own "
                  "run's ending, as it is, or is still in the ledger")
@pytest.mark.parametrize("lock", ["of-another-workflow", "of-a-pipeline-not-on-record"])
@pytest.mark.parametrize("entry", ["dropped-at-the-ending", "still-in-the-ledger"])
@pytest.mark.parametrize("stage", ["launch", "ending", "close-out"])
def test_a_lock_met_after_a_recorded_engine_ended_is_left_alone(
        git_project, monkeypatch, processes, capsys, stage, entry, lock):
    pid = "lock-after-a-clean-end"
    earlier = "ended-by-itself"
    project = _cut_off(git_project, monkeypatch, pid)
    root = project.root
    fake_process_table(monkeypatch)
    daemon = fake_container_daemon(monkeypatch)
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    gen_patch, _ = mocked_snakemake(1)

    def _appear(*_args, **_kwargs) -> None:
        if lock == "of-another-workflow":
            leave_engine_lock(root, paths=OTHER_WORKFLOW)
        else:
            leave_engine_lock(root, UNRECORDED)

    口 = Step(step_num=1, name="A recorded engine ends by itself",
             purpose="It held its lock while it ran and gave it back; the "
                     "run's ending drops its entry, as no lock names it")
    on_record_while_running: list[list[str]] = []
    with gen_patch, fake_locking_engine(
            returncode=1, locks_for=earlier,
            on_wait=lambda: on_record_while_running.append(_recorded_ids(root))):
        assert isinstance(_launch(project, earlier), RuntimeError)
    assert on_record_while_running == [[earlier]]
    assert _lock_files(root) == {} and _recorded_ids(root) == []
    if entry == "still-in-the-ledger":
        add_engine_entry(root, earlier, ended_process(processes).pid)
    capsys.readouterr()

    口 = Step(step_num=2, name="Lock files that are not that engine's appear",
             purpose="Before the next launch or close-out, or while the next "
                     "run's engine runs; the launch, the ending or the "
                     "close-out then looks at them")
    if stage == "ending":
        with gen_patch, fake_locking_engine(returncode=1, launch=_appear):
            assert isinstance(_launch(project, pid), RuntimeError)
        held = _lock_files(root)
    elif stage == "launch":
        _appear()
        held = _lock_files(root)
        with gen_patch, fake_locking_engine(returncode=1, launch=_refused):
            ending = _launch(project, pid, capture_output=True)
        assert isinstance(ending, RuntimeError), ending
        assert NO_RECORD_LINE in capsys.readouterr().out.splitlines()
        assert str(ending).splitlines()[0] == NO_RECORD_FIRST
    else:
        _dead_pipeline(root, pid, processes)
        _appear()
        held = _lock_files(root)
        closed = close_out_pipeline(root, pid)
        assert closed.engine_lock is not None and closed.engine_lock.no_record

    口 = Step(step_num=3, name="Nothing was removed",
             purpose="The lock files are there byte for byte, no container "
                     "was stopped and no line says a lock was released")
    assert len(held) == 2 and _lock_files(root) == held
    assert daemon.killed == []
    assert ENGINE_LOCK_RELEASED_LINE not in capsys.readouterr().out


@workflow(purpose="The engine numbers its input and output lock files each on "
                  "its own and writes no input file for a plan that reads "
                  "nothing, so a lock file of another workflow can carry the "
                  "number of a file a gone pipeline of wfc's left. Such a "
                  "file, whose own lines name no pipeline, is never taken "
                  "for that pipeline's: at a launch, at the ending of a run "
                  "during which the files appeared, and at a close-out, no "
                  "file is removed and no container is stopped, and a launch "
                  "says wfc has no record of the lock and what to do")
@pytest.mark.parametrize("stage", ["launch", "ending", "close-out"])
def test_a_lock_file_naming_no_pipeline_is_never_taken_for_a_gone_pipelines(
        git_project, monkeypatch, processes, capsys, stage):
    pid = f"lock-numbered-beside-another-workflows-{stage}"
    project = _cut_off(git_project, monkeypatch, pid)
    root = project.root
    fake_process_table(monkeypatch)
    daemon = fake_container_daemon(monkeypatch)
    daemon.start(container_labels(root, pipeline_id=OTHER, run_id="9"))
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    gen_patch, _ = mocked_snakemake(1)

    def _appear(*_args, **_kwargs) -> None:
        # The other workflow reads nothing and locks first; the pipeline of
        # wfc's, run here, locks after it and its engine is then killed.
        leave_engine_lock(root, paths=["results/foreign.txt"], reads=[])
        add_engine_entry(root, OTHER, ended_process(processes).pid)
        leave_engine_lock(root, OTHER)

    口 = Step(step_num=1, name="The lock files appear, numbered by kind",
             purpose="The other workflow's output file and the gone "
                     "pipeline's input file both carry 0; the gone "
                     "pipeline's output file carries 1. They appear before "
                     "a launch or a close-out, or while a run's engine runs")
    if stage == "ending":
        with gen_patch, fake_locking_engine(returncode=1, launch=_appear):
            assert isinstance(_launch(project, pid), RuntimeError)
    else:
        _appear()
    held = _lock_files(root)
    assert sorted(held) == ["0.input.lock", "0.output.lock", "1.output.lock"]
    assert held["0.output.lock"] == f"results/foreign.txt{os.linesep}".encode()

    口 = Step(step_num=2, name="A close-out looks at the lock",
             purpose="It finds a lock it has no record of and removes nothing")
    if stage == "close-out":
        _dead_pipeline(root, pid, processes)
        closed = close_out_pipeline(root, pid)
        assert closed.engine_lock is not None and closed.engine_lock.no_record

    口 = Step(step_num=3, name="A launch looks at the lock",
             purpose="It removes nothing, says wfc has no record of the lock "
                     "and what to do, and when the engine fails on the lock "
                     "the failure's first line says so")
    earlier = capsys.readouterr().out
    with gen_patch, fake_locking_engine(returncode=1, launch=_refused) as engine:
        ending = _launch(project, pid, capture_output=True)
    assert isinstance(ending, RuntimeError), ending
    out = capsys.readouterr().out
    assert NO_RECORD_LINE in out.splitlines()
    assert str(ending).splitlines()[0] == NO_RECORD_FIRST
    assert engine.locks_met == [sorted(held)]

    口 = Step(step_num=4, name="Nothing was removed",
             purpose="The lock files are there byte for byte, no container "
                     "was stopped and no line says a lock was released")
    assert _lock_files(root) == held
    assert daemon.killed == []
    assert ENGINE_LOCK_RELEASED_LINE not in earlier + out
    assert OTHER in _recorded_ids(root)


@workflow(purpose="An engine recorded somewhere else (another machine) that "
                  "has not taken its lock yet keeps its entry through a "
                  "start here that finds no lock; the lock files it then "
                  "takes, which name its pipeline, are not removed at the "
                  "ending of the run started here or at a close-out, and the "
                  "next launch leaves them alone with a line that names the "
                  "pipeline, the machine and its operating system")
def test_an_engine_recorded_elsewhere_keeps_its_entry_and_its_lock(
        git_project, monkeypatch, processes, capsys):
    pid = "lock-started-beside-one-from-elsewhere"
    closing = "lock-closed-beside-one-from-elsewhere"
    project = _cut_off(git_project, monkeypatch, pid)
    root = project.root
    fake_process_table(monkeypatch)
    daemon = fake_container_daemon(monkeypatch)
    daemon.start(container_labels(root, pipeline_id=OTHER, run_id="9"))
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    gen_patch, _ = mocked_snakemake(1)
    who = f"pipeline {OTHER} on lab-linux-7 (Linux)"

    口 = Step(step_num=1, name="An engine is on record from another machine",
             purpose="Its start-up has not reached its lock: no lock is here")
    fake_runs_where(monkeypatch, machine="lab-linux-7", system="Linux")
    add_engine_entry(root, OTHER, ended_process(processes).pid)
    fake_runs_where(monkeypatch)
    assert _lock_files(root) == {}

    口 = Step(step_num=2, name="A run starts here; the other engine then locks",
             purpose="The start finds no lock and keeps the other entry; the "
                     "other engine's lock files appear while this run's "
                     "engine runs; this run's ending removes nothing")
    on_record_while_running: list[list[str]] = []
    with gen_patch, fake_locking_engine(
            returncode=1, launch=lambda *a, **k: leave_engine_lock(root, OTHER),
            on_wait=lambda: on_record_while_running.append(_recorded_ids(root))):
        assert isinstance(_launch(project, pid), RuntimeError)
    assert on_record_while_running == [[OTHER, pid]]
    held = _lock_files(root)
    assert sorted(held) == ["0.input.lock", "0.output.lock"]
    assert _recorded_ids(root) == [OTHER]

    口 = Step(step_num=3, name="A close-out here removes nothing",
             purpose="It reports who the lock is left for")
    layout.pipeline_run_dir(root, closing).mkdir(parents=True, exist_ok=True)
    _dead_pipeline(root, closing, processes)
    closed = close_out_pipeline(root, closing)
    assert closed.engine_lock is not None and closed.engine_lock.running == who
    assert _lock_files(root) == held and _recorded_ids(root) == [OTHER]
    capsys.readouterr()

    口 = Step(step_num=4, name="The next launch leaves the lock alone and says for whom",
             purpose="The line names the pipeline, the machine and its "
                     "operating system, and what to do")
    with gen_patch, fake_locking_engine(returncode=1, launch=_refused):
        ending = _launch(project, pid, capture_output=True)
    assert isinstance(ending, RuntimeError), ending
    assert _left_alone_line(who) in capsys.readouterr().out.splitlines()
    assert str(ending).splitlines()[0] == _left_alone_first(who)
    assert _lock_files(root) == held and _recorded_ids(root) == [OTHER]
    assert daemon.killed == []


@workflow(purpose="A start and an ending that find no lock keep the entry of "
                  "an engine that is alive, and drop the entries written here "
                  "whose engines are gone")
def test_a_look_with_no_lock_keeps_a_live_engines_entry(
        git_project, monkeypatch, processes):
    pid = "lock-start-beside-a-live-engine"
    project = _cut_off(git_project, monkeypatch, pid)
    root = project.root
    fake_process_table(monkeypatch)
    fake_container_daemon(monkeypatch)
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    # This process stands for the live engine.
    add_engine_entry(root, LIVE, os.getpid())
    add_engine_entry(root, OTHER, ended_process(processes).pid)
    on_record_while_running: list[list[str]] = []

    gen_patch, _ = mocked_snakemake(1)
    with gen_patch, fake_locking_engine(
            returncode=1,
            on_wait=lambda: on_record_while_running.append(_recorded_ids(root))):
        assert isinstance(_launch(project, pid), RuntimeError)

    assert on_record_while_running == [[LIVE, pid]]
    assert _recorded_ids(root) == [LIVE]


@workflow(purpose="Only the lock files wfc read are removed, each only while "
                  "it is as it was read. When one of a gone pipeline's lock "
                  "files is written anew between the read and the removal, "
                  "that file is left as it now is, the release is reported "
                  "as failed with the file's name (printed, never raised), "
                  "the engine stays on record, and a launch whose engine "
                  "then fails on the lock says so first. When another "
                  "engine's lock files appear in that time, they are not "
                  "touched and the lock folder stays, while the files that "
                  "were read are removed")
@pytest.mark.parametrize("change", ["a-read-file-is-written-anew",
                                    "another-lock-is-taken"])
@pytest.mark.parametrize("stage", ["launch", "close-out", "cancel"])
def test_a_lock_file_that_was_not_read_as_it_is_now_is_never_removed(
        git_project, monkeypatch, processes, capsys, stage, change):
    pid = f"lock-changes-{stage}"
    project = _cut_off(git_project, monkeypatch, pid)
    root = project.root
    fake_process_table(monkeypatch)
    daemon = fake_container_daemon(monkeypatch)
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    add_engine_entry(root, OTHER, ended_process(processes).pid)
    read_input, _ = leave_engine_lock(root, OTHER)
    taken: dict[str, bytes] = {}

    def _meanwhile(args) -> None:
        # The release's own container stop, made between its read of the
        # lock files and their removal, under the engine-start lock.
        if taken or not layout.engine_start_lock_path(root).exists():
            return
        if change == "a-read-file-is-written-anew":
            kept = read_input.read_bytes()
            read_input.write_bytes(kept.replace(OTHER.encode(), LIVE.encode()))
            taken[read_input.name] = read_input.read_bytes()
        else:
            for path in leave_engine_lock(root, LIVE):
                taken[path.name] = path.read_bytes()

    daemon.on_call = _meanwhile
    capsys.readouterr()

    gen_patch, _ = mocked_snakemake(1)
    with gen_patch, fake_locking_engine(returncode=1, launch=_refused):
        if stage == "launch":
            ending = _launch(project, pid, capture_output=True)
            assert isinstance(ending, RuntimeError), ending
        else:
            _dead_pipeline(root, pid, processes)
            if stage == "cancel":
                cancel_recorded_pipeline(root, pid)
            else:
                assert close_out_pipeline(root, pid).record_removed

    captured = capsys.readouterr()
    assert taken and _lock_files(root) == taken
    assert "running" not in _statuses(pid)
    assert read_pipeline_record(root, pid) is None
    if change == "a-read-file-is-written-anew":
        assert RELEASE_FAILED in captured.err
        assert "0.input.lock changed after wfc read it" in captured.err
        assert ENGINE_LOCK_RELEASED_LINE not in captured.out
        # The unchanged file of the pair went; the file left names another
        # pipeline. The close-out and the cancel keep the gone engine's
        # entry; the launched run's own ending then drops it, as no lock
        # file names its pipeline any more.
        assert (OTHER in _recorded_ids(root)) is (stage != "launch")
        if stage == "launch":
            assert str(ending).splitlines()[0] == (
                "Snakemake could not lock the project directory. wfc could "
                "not release the lock a finished run left (0.input.lock "
                "changed after wfc read it). " + REMOVE_BY_HAND)
    else:
        assert sorted(taken) == ["1.input.lock", "1.output.lock"]
        assert captured.out.count(ENGINE_LOCK_RELEASED_LINE) == 1
        assert RELEASE_FAILED not in captured.err
        assert OTHER not in _recorded_ids(root)


@workflow(purpose="When the engine's captured output shows it could not lock "
                  "the project directory and the launch met no lock, the "
                  "failure a canvas run reports starts with the sentence for "
                  "another run working on the same files, then carries the "
                  "engine's own text")
def test_an_engine_that_fails_on_its_lock_says_what_to_do_first(
        git_project, monkeypatch):
    pid = "lock-engine-refused"
    project = _cut_off(git_project, monkeypatch, pid)
    fake_process_table(monkeypatch)
    fake_container_daemon(monkeypatch)
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)

    gen_patch, _ = mocked_snakemake(1)
    with gen_patch, fake_locking_engine(returncode=1, launch=_refused):
        ending = _launch(project, pid, capture_output=True)

    assert isinstance(ending, RuntimeError), ending
    lines = str(ending).splitlines()
    assert lines[0] == ("Snakemake could not lock the project directory: another "
                        "run is working on the same files. Wait for it to end or "
                        "stop it, then run again.") == ENGINE_LOCK_REFUSAL
    assert lines[1].startswith("Snakemake pipeline failed (exit 1). See logs in ")
    assert lines[2] == "LockException:"


#: Lock files as the engine was seen to write them for a pipeline of wfc's on
#: Windows (three samples, the restore markers in the input file only) and
#: on Linux (one sample, restored by the plan), cut to a few lines each.
SEEN_ON_WINDOWS = "4017234f-d247-4ad0-b7b4-01d69522ff3e"
WINDOWS_INPUT = (
    b".wfc/runs/sentinels/4017234f-d247-4ad0-b7b4-01d69522ff3e/node_6/__demo__ctrl_01/default/.complete\r\n"
    b".wfc/runs/sentinels/4017234f-d247-4ad0-b7b4-01d69522ff3e/node_2/__demo__ctrl_01/default/.complete\r\n"
    b".wfc/workspace/samples/__demo__ctrl_01/.sample_ready\r\n"
    b".wfc/runs/sentinels/4017234f-d247-4ad0-b7b4-01d69522ff3e/node_5/__demo__treat_01/default/.complete\r\n"
    b".wfc/workspace/samples/__demo__treat_01/.sample_ready\r\n"
    b".wfc/runs/sentinels/4017234f-d247-4ad0-b7b4-01d69522ff3e/node_5/__demo__ctrl_01/default/.complete\r\n")
WINDOWS_OUTPUT = (
    b".wfc/runs/sentinels/4017234f-d247-4ad0-b7b4-01d69522ff3e/node_2/__demo__ctrl_01/default/.complete\r\n"
    b".wfc/runs/sentinels/4017234f-d247-4ad0-b7b4-01d69522ff3e/node_7/__demo__treat_02/default/.complete\r\n")
SEEN_ON_LINUX = "4bd45b9b-52db-4611-8648-b0795f7de8f3"
LINUX_INPUT = (
    b".wfc/runs/sentinels/4bd45b9b-52db-4611-8648-b0795f7de8f3/transform_1/sample_a/default/.complete\n"
    b".wfc/runs/sentinels/4bd45b9b-52db-4611-8648-b0795f7de8f3/heartbeat_1/sample_a/default/.complete\n"
    b".wfc/workspace/samples/sample_a/.sample_ready\n")
LINUX_OUTPUT = (
    b".wfc/runs/sentinels/4bd45b9b-52db-4611-8648-b0795f7de8f3/transform_1/sample_a/default/.complete\n"
    b".wfc/workspace/samples/sample_a/.sample_ready\n"
    b".wfc/runs/sentinels/4bd45b9b-52db-4611-8648-b0795f7de8f3/heartbeat_1/sample_a/default/.complete\n")
ONLY_MARKERS = b".wfc/workspace/samples/sample_a/.sample_ready\n"


def _write_locks(root, files: dict[str, bytes]) -> None:
    locks = root / ".snakemake" / "locks"
    locks.mkdir(parents=True)
    for name, data in files.items():
        (locks / name).write_bytes(data)


@pytest.mark.parametrize("files, pipelines, attributed", [
    ({}, (), True),
    ({"0.input.lock": WINDOWS_INPUT, "0.output.lock": WINDOWS_OUTPUT},
     (SEEN_ON_WINDOWS,), True),
    ({"0.input.lock": LINUX_INPUT, "0.output.lock": LINUX_OUTPUT},
     (SEEN_ON_LINUX,), True),
    ({"0.input.lock": LINUX_INPUT, "0.output.lock": LINUX_OUTPUT,
      "1.input.lock": WINDOWS_INPUT, "1.output.lock": WINDOWS_OUTPUT},
     (SEEN_ON_WINDOWS, SEEN_ON_LINUX), True),
    # A file whose own lines carry no pipeline id (the restore markers
    # alone, or nothing) is not attributed, whatever the file of the other
    # kind with the same number names: the engine numbers each kind on its
    # own, so that file may be another engine's.
    ({"3.input.lock": ONLY_MARKERS, "3.output.lock": LINUX_OUTPUT},
     (SEEN_ON_LINUX,), False),
    ({"3.input.lock": LINUX_INPUT, "3.output.lock": b""}, (SEEN_ON_LINUX,), False),
    ({"0.input.lock": LINUX_INPUT, "0.output.lock": b"results/foreign.txt\n",
      "1.output.lock": LINUX_OUTPUT}, (SEEN_ON_LINUX,), False),
    ({"0.input.lock": ONLY_MARKERS, "1.output.lock": LINUX_OUTPUT},
     (SEEN_ON_LINUX,), False),
    ({"0.input.lock": ONLY_MARKERS, "0.output.lock": ONLY_MARKERS}, (), False),
    ({"0.input.lock": ONLY_MARKERS}, (), False),
    ({"0.input.lock": b"results/a.txt\n", "0.output.lock": b"results/b.txt\n"},
     (), False),
    # A file that names two pipelines.
    ({"0.input.lock": ONLY_MARKERS, "0.output.lock": LINUX_OUTPUT + WINDOWS_OUTPUT},
     (), False),
    ({"0.input.lock": LINUX_INPUT, "0.output.lock": LINUX_OUTPUT + WINDOWS_OUTPUT},
     (SEEN_ON_LINUX,), False),
    ({"0.input.lock": LINUX_INPUT, "0.output.lock": b"\xff\xfe\x80"},
     (SEEN_ON_LINUX,), False),
    # A sentinel path with no pipeline in it, one outside the project's
    # sentinel folder, and an absolute one carry no pipeline id.
    ({"0.input.lock": b".wfc/runs/sentinels/node_2/sample_a/default/.complete\n",
      "0.output.lock": b"elsewhere/.wfc/runs/sentinels/p/n/s/default/.complete\n"},
     (), False),
    ({"0.input.lock": b"/abs/.wfc/runs/sentinels/p/n/s/default/.complete\n",
      "0.output.lock": b".wfc/runs/sentinels/p/n/s/default/.other\n"}, (), False),
    ({"notes.txt": LINUX_INPUT}, (SEEN_ON_LINUX,), True),
    ({"notes.txt": b"hello\n", "0.input.lock": LINUX_INPUT,
      "0.output.lock": LINUX_OUTPUT}, (SEEN_ON_LINUX,), False),
])
def test_the_lock_files_read_name_their_pipelines(tmp_path, files, pipelines, attributed):
    from wfc.orchestration import read_engine_locks

    if files:
        _write_locks(tmp_path, files)

    locks = read_engine_locks(tmp_path)

    assert locks.present is bool(files)
    assert sorted(f.path.name for f in locks.files) == sorted(files)
    assert sorted(locks.pipelines) == sorted(pipelines)
    assert locks.all_attributed is attributed


def test_a_folder_among_the_lock_files_is_not_attributed(tmp_path):
    from wfc.orchestration import read_engine_locks, remove_engine_locks

    _write_locks(tmp_path, {"0.input.lock": LINUX_INPUT, "0.output.lock": LINUX_OUTPUT})
    (tmp_path / ".snakemake" / "locks" / "1.input.lock").mkdir()
    held = _lock_files(tmp_path)

    locks = read_engine_locks(tmp_path)

    assert locks.present and not locks.all_attributed
    assert remove_engine_locks(locks) != []
    assert _lock_files(tmp_path) == held


def test_removing_the_locks_read_takes_exactly_those_files(tmp_path):
    from wfc.orchestration import read_engine_locks, remove_engine_locks

    _write_locks(tmp_path, {"0.input.lock": LINUX_INPUT, "0.output.lock": LINUX_OUTPUT})
    locks = read_engine_locks(tmp_path)
    folder = tmp_path / ".snakemake" / "locks"
    # After the read: one file is written anew, and another engine locks.
    (folder / "0.output.lock").write_bytes(WINDOWS_OUTPUT)
    (folder / "1.input.lock").write_bytes(WINDOWS_INPUT)

    left = remove_engine_locks(locks)

    assert left == ["0.output.lock changed after wfc read it"]
    assert _lock_files(tmp_path) == {"0.output.lock": WINDOWS_OUTPUT,
                                     "1.input.lock": WINDOWS_INPUT}
    # Read again, both name one pipeline: a removal of that read takes them.
    again = read_engine_locks(tmp_path)
    assert remove_engine_locks(again) == [] and _lock_files(tmp_path) == {}


def test_removing_every_lock_read_leaves_the_folder_in_place(tmp_path):
    from wfc.orchestration import read_engine_locks, remove_engine_locks

    _write_locks(tmp_path, {"0.input.lock": WINDOWS_INPUT, "0.output.lock": WINDOWS_OUTPUT})

    assert remove_engine_locks(read_engine_locks(tmp_path)) == []

    # Another engine may have made the folder for its own lock meanwhile;
    # an empty folder is no lock.
    assert (tmp_path / ".snakemake" / "locks").is_dir()
    assert _lock_files(tmp_path) == {}
    assert not read_engine_locks(tmp_path).present


@pytest.mark.parametrize("machine, system, same_place, words", [
    (None, None, False, "pipeline p-1"),
    ("lab-linux-7", "Linux", False, "pipeline p-1 on lab-linux-7 (Linux)"),
    ("this-machine", "Linux", False, "pipeline p-1 on this-machine (Linux)"),
    ("this-machine", "Windows", True,
     "pipeline p-1, recorded on a machine named this-machine that wfc cannot "
     "tell from this one"),
])
def test_who_a_lock_is_left_for_is_named_by_what_tells_it_from_here(
        machine, system, same_place, words):
    from wfc.orchestration import engine_lock_left_line, recorded_engine

    who = recorded_engine("p-1", machine, system, same_place=same_place)

    assert who == words
    assert engine_lock_left_line(who) == _left_alone_line(words)


@pytest.mark.parametrize("argv, expected", [
    (["C:/venv/Scripts/python.exe", "-m", "snakemake", "--cores", "4"], True),
    (["/usr/bin/python3", "/home/u/.venv/bin/snakemake", "--unlock"], True),
    (["snakemake.exe", "--cores", "1"], True),
    (["python", "-m", "wfc", "run-step", "--node", "snakemake"], False),
    (["python", "-m", "wfc", "canvas"], False),
    ([], False),
])
def test_an_engine_is_recognised_by_its_command_line(argv, expected):
    assert is_engine_command(argv) is expected


@pytest.mark.parametrize("name, expected", [
    ("python.exe", True), ("python", True), ("python3", True),
    ("python3.12", True), ("pythonw.exe", True), ("Python.exe", True),
    ("snakemake", True), ("snakemake.exe", True),
    ("svchost.exe", False), ("pythonservice.exe", False), ("", False),
])
def test_a_process_name_that_could_be_an_engine(name, expected):
    assert could_be_engine_name(name) is expected
