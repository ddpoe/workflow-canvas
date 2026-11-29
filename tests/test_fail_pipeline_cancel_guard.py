"""``wfc fail_pipeline`` leaves a pipeline alone once a cancel was requested.

The verb is what a generated Snakefile's failure handler calls. Every
invocation runs the real CLI entry point (``cli_main``, through ``run_cli``)
over a recorded running pipeline: the harness's scenario runner leaves the
chain sel -> a -> b cut off with S1's ``a`` in flight, and the pipeline's
record is written the way a launch writes it. The cancel request is set by
``request_cancel``, the first thing a cancel does.

The handler can also run while a cancel is still under way. That case runs
the real ``run_pipeline`` (its engine process faked, held until the test lets
it exit) and the real ``cancel_recorded_pipeline`` on two threads, with the
cancel's container stop held open at the registered ``fake_container_daemon``,
and steps them with events.
"""

from __future__ import annotations

import threading

import pytest
from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.fixtures.conftest import ended_process, mocked_snakemake
from tests.fixtures.fakes import (
    fake_container_daemon,
    fake_engine_process,
    stub_docker_image_inspect,
)
from tests.fixtures.routes.clients import run_cli
from tests.harness import Scenario, node, run_scenario, selector, wire
from wfc import layout
from wfc.execution import cancel_recorded_pipeline, read_pipeline_record
from wfc.execution.lifecycle import PushWorker, fail_unless_cancelled, finish_failed
from wfc.execution.pipeline_record import (
    ENTRY_POINT_CLI,
    request_cancel,
    write_pipeline_record,
)
from wfc.orchestration import EngineOutcome
from wfc.persistence import PipelineRun, Run, get_session

A_S1 = ("a", "S1", "default")
TARGETS = {("a", "S1"), ("a", "S2"), ("b", "S1"), ("b", "S2")}

#: How long a thread is given to reach a point it is expected to reach.
REACH_SECONDS = 60
#: How long the owner is watched while the cancel holds the container stop
#: open. An owner that does not wait for the cancel ends well inside it.
OWNER_WATCH_SECONDS = 3


def _rows(pid: str) -> list[tuple]:
    """Every row of the pipeline, by id, with what a failure would change."""
    with get_session() as s:
        return [(r.node_id, r.sample, r.status, r.cancel_reason, r.error_message,
                 r.error_traceback, r.finished_at)
                for r in s.exec(select(Run).where(Run.pipeline_id == pid)
                                .order_by(Run.id)).all()]


def _stored(pid: str) -> tuple | None:
    """The pipeline's stored status and end, or None with no stored row."""
    with get_session() as s:
        row = s.get(PipelineRun, pid)
        return None if row is None else (row.status, row.ended_at)


def _recorded_running(root_fixture, monkeypatch, processes, pid: str):
    """A pipeline cut off with S1's a running, with its record written.

    Returns:
        The project root.
    """
    scenario = Scenario(nodes=[selector(), node("a", inputs=[wire("sel")]),
                               node("b", inputs=[wire("a")])],
                        samples=["S1", "S2"], pipeline_id=pid)
    obs = run_scenario(scenario, root=root_fixture, monkeypatch=monkeypatch,
                       interrupted=A_S1, pipeline_end=False)
    root = obs.project.root
    write_pipeline_record(root, pid, ENTRY_POINT_CLI, owner=ended_process(processes))
    return root


@workflow(purpose="wfc fail_pipeline on a pipeline whose record carries a cancel "
                  "request changes nothing: the running row keeps its status and "
                  "error fields, the stored pipeline status and the record stay as "
                  "they were, and one line says the pipeline was cancelled")
def test_fail_pipeline_leaves_a_pipeline_with_a_cancel_request_as_it_was(
        tmp_project, monkeypatch, processes):
    pid = "fail-guard-cancelled"
    口 = Step(step_num=1, name="A running pipeline with a cancel request",
             purpose="S1's a is in flight; the cancel has only set the flag")
    root = _recorded_running(tmp_project, monkeypatch, processes, pid)
    assert request_cancel(root, pid).cancel_requested
    rows, stored = _rows(pid), _stored(pid)
    assert [(r[0], r[1], r[2]) for r in rows] == [("a", "S1", "running")]

    口 = Step(step_num=2, name="The failure handler's verb runs",
             purpose="It exits 0 and says the runs were left as they are")
    result = run_cli("fail_pipeline", "--pipeline-id", pid)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"Pipeline {pid} was cancelled: its runs are left as they are"]

    口 = Step(step_num=3, name="Nothing changed",
             purpose="The rows, the stored status and the record are as before")
    assert _rows(pid) == rows
    assert _stored(pid) == stored
    assert read_pipeline_record(root, pid).cancel_requested


@workflow(purpose="wfc fail_pipeline on the same running pipeline with no cancel "
                  "request on its record fails the running row, with an error "
                  "message and an end time")
def test_fail_pipeline_fails_the_running_rows_without_a_cancel_request(
        tmp_project, monkeypatch, processes):
    pid = "fail-guard-not-cancelled"
    root = _recorded_running(tmp_project, monkeypatch, processes, pid)
    assert not read_pipeline_record(root, pid).cancel_requested

    result = run_cli("fail_pipeline", "--pipeline-id", pid)

    assert result.returncode == 0, result.stderr
    [(node_id, sample, status, reason, message, _tb, finished)] = _rows(pid)
    assert (node_id, sample, status, reason) == ("a", "S1", "failed", None)
    assert message and finished is not None
    assert f"Marked 1 in-flight run(s) as failed for pipeline {pid}" in result.stdout


def test_a_record_that_cannot_be_read_counts_as_no_cancel_and_says_so(
        tmp_project, monkeypatch, processes, capsys):
    """The running row is failed, and stderr names the record that could not be read."""
    pid = "fail-guard-unreadable"
    root = _recorded_running(tmp_project, monkeypatch, processes, pid)
    record_path = layout.pipeline_record_path(root, pid)
    record_path.write_text("{not json", encoding="utf-8")
    capsys.readouterr()

    failed = fail_unless_cancelled(pid, project_root=root)

    assert len(failed) == 1
    assert [(r[0], r[1], r[2]) for r in _rows(pid)] == [("a", "S1", "failed")]
    err = capsys.readouterr().err
    assert f"could not read pipeline {pid}'s record" in err
    assert "no cancel request is assumed" in err and str(record_path) in err


@workflow(purpose="A failure handler that runs while a cancel is still stopping "
                  "the pipeline's containers, after the engine has gone and the "
                  "owner has run its end steps, fails no row: the owner keeps "
                  "the pipeline's record until the cancel has cancelled the "
                  "running rows, so the handler finds the cancel request; then "
                  "the row ends cancelled for the user and the record goes")
def test_a_cancelled_pipeline_keeps_its_record_until_its_rows_are_cancelled(
        git_project, monkeypatch):
    from wfc.environments import container_labels
    from wfc.execution import run_pipeline

    pid = "fail-guard-cancel-under-way"
    口 = Step(step_num=1, name="Launch a pipeline whose engine is running",
             purpose="S1's a is in flight; run_pipeline, on the owner's thread, "
                     "has written the record and waits on its engine")
    scenario = Scenario(nodes=[selector(), node("a", inputs=[wire("sel")]),
                               node("b", inputs=[wire("a")])],
                        samples=["S1", "S2"], pipeline_id=pid)
    obs = run_scenario(scenario, root=git_project, monkeypatch=monkeypatch,
                       interrupted=A_S1, pipeline_end=False)
    project, root = obs.project, obs.project.root
    assert [(r[0], r[1], r[2]) for r in _rows(pid)] == [("a", "S1", "running")]

    engine_started, engine_exit = threading.Event(), threading.Event()
    stop_entered, release_stop = threading.Event(), threading.Event()
    owner_done = threading.Event()
    owner_ending: list[BaseException] = []
    cancel_result: list = []

    def _engine(argv, **kwargs):
        engine_started.set()
        assert engine_exit.wait(REACH_SECONDS), "the engine was never let go"

    def _own():
        try:
            run_pipeline(pipeline_path=str(project.pipeline_json),
                         project_root=str(root), pipeline_id=pid)
        except BaseException as exc:  # noqa: BLE001 - reported on the test's thread
            owner_ending.append(exc)
        finally:
            owner_done.set()

    def _cancel():
        try:
            cancel_result.append(cancel_recorded_pipeline(root, pid))
        except BaseException as exc:  # noqa: BLE001 - reported on the test's thread
            cancel_result.append(exc)

    def _hold_the_stop(args):
        stop_entered.set()
        assert release_stop.wait(REACH_SECONDS), "the container stop was never let go"

    daemon = fake_container_daemon(monkeypatch)
    step_container = daemon.start(container_labels(root, pipeline_id=pid, run_id="1"))
    daemon.on_call = _hold_the_stop
    gen_patch, _ = mocked_snakemake(1)
    stub_docker_image_inspect(monkeypatch, lambda ref: ref)
    owner = threading.Thread(target=_own, name="owner")
    canceller = threading.Thread(target=_cancel, name="canceller")
    with gen_patch, fake_engine_process(returncode=1, only_snakemake=True,
                                        launch=_engine):
        try:
            owner.start()
            assert engine_started.wait(REACH_SECONDS), owner_ending
            assert read_pipeline_record(root, pid) is not None

            口 = Step(step_num=2, name="Cancel, with the container stop held open",
                     purpose="The cancel has set the flag and passed the engine "
                             "kill; it has not yet cancelled the running row")
            canceller.start()
            assert stop_entered.wait(REACH_SECONDS), cancel_result
            assert [(r[0], r[1], r[2]) for r in _rows(pid)
                    if r[2] == "running"] == [("a", "S1", "running")]

            口 = Step(step_num=3, name="The engine exits and the owner ends the run",
                     purpose="The owner runs its end steps, then waits for the "
                             "cancel instead of removing the record")
            engine_exit.set()
            assert not owner_done.wait(OWNER_WATCH_SECONDS), (
                "the owner ended, and removed the pipeline's record, while the "
                "cancel was still stopping containers")
            assert read_pipeline_record(root, pid).cancel_requested

            口 = Step(step_num=4, name="The failure handler runs",
                     purpose="It finds the cancel request and changes no row")
            before = _rows(pid)
            assert fail_unless_cancelled(pid, project_root=root) is None
            assert _rows(pid) == before
            assert ("a", "S1", "running") in [(r[0], r[1], r[2]) for r in before]
        finally:
            engine_exit.set()
            release_stop.set()
            for thread in (canceller, owner):
                if thread.ident is not None:
                    thread.join(REACH_SECONDS)

    口 = Step(step_num=5, name="The stop returns and the cancel finishes",
             purpose="Every target is cancelled for the user, none failed; the "
                     "owner then removed the record and stored the status")
    assert not owner.is_alive() and not canceller.is_alive()
    [outcome] = cancel_result
    assert not isinstance(outcome, BaseException), outcome
    assert outcome.runs_cancelled == 1 and outcome.owner_alive
    assert daemon.killed == [step_container]
    [ending] = owner_ending
    assert isinstance(ending, RuntimeError), ending
    rows = _rows(pid)
    assert {(r[0], r[1]) for r in rows} == TARGETS and len(rows) == 4
    assert {(r[2], r[3]) for r in rows} == {("cancelled", "user")}
    assert read_pipeline_record(root, pid) is None
    assert _stored(pid)[0] == "cancelled"


@workflow(purpose="After a cancel has finished (the rows cancelled for the user, "
                  "the record removed), wfc fail_pipeline changes no row and the "
                  "stored pipeline status stays cancelled")
def test_fail_pipeline_after_a_finished_cancel_changes_nothing(
        tmp_project, monkeypatch, processes):
    pid = "fail-guard-after-cancel"
    root = _recorded_running(tmp_project, monkeypatch, processes, pid)
    cancel_recorded_pipeline(root, pid)
    assert read_pipeline_record(root, pid) is None
    rows, stored = _rows(pid), _stored(pid)
    assert {(r[0], r[1]) for r in rows} == TARGETS
    assert {(r[2], r[3]) for r in rows} == {("cancelled", "user")}
    assert stored[0] == "cancelled"

    result = run_cli("fail_pipeline", "--pipeline-id", pid)

    assert result.returncode == 0, result.stderr
    assert _rows(pid) == rows
    assert _stored(pid) == stored


@workflow(purpose="The failure ending with no cancel probe, on a pipeline whose "
                  "record carries a cancel request: the running row is not "
                  "failed, the targets never started are cancelled for the "
                  "user, and the push worker is stopped without waiting on its "
                  "tail, as for any cancelled run")
def test_the_failure_ending_reads_a_cancel_from_the_record_alone(
        tmp_project, monkeypatch, processes):
    pid = "fail-guard-ending-record"
    root = _recorded_running(tmp_project, monkeypatch, processes, pid)
    assert request_cancel(root, pid).cancel_requested

    # A push worker with a tail still to push: it ends only once told to
    # stop and its tail is through (bounded, so a wait on it shows as a
    # worker that has ended).
    stop, tail_through = threading.Event(), threading.Event()

    def _push_tail():
        stop.wait(REACH_SECONDS)
        tail_through.wait(5)

    thread = threading.Thread(target=_push_tail, name="push-tail", daemon=True)
    thread.start()
    try:
        with pytest.raises(RuntimeError, match="engine stopped"):
            finish_failed(pid, str(root), EngineOutcome(1, None, "engine stopped"),
                          PushWorker(thread=thread, stop=stop))
        assert stop.is_set()
        assert thread.is_alive(), "a cancelled ending does not wait on the push tail"
    finally:
        stop.set()
        tail_through.set()
        thread.join(REACH_SECONDS)

    rows = _rows(pid)
    assert [(r[0], r[1], r[2]) for r in rows if r[2] == "running"] == [("a", "S1", "running")]
    assert {(r[2], r[3]) for r in rows if r[2] != "running"} == {("cancelled", "user")}
    assert {(r[0], r[1]) for r in rows} == TARGETS
