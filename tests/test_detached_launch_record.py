"""A pipeline ``run-pipeline --detach`` put on record before its own process launched it.

The terminal's process checks the pipeline, writes its row, starts the child
and puts the pipeline on record naming the child, before it prints the id
(``start_detached_pipeline``; here its spawn hands back a process that is
already there instead of starting ``wfc run-pipeline``). Until the child has
frozen the document the pipeline reads ``running``, never ``succeeded``. A
cancel asked first ends it ``cancelled`` before the child's checks; one asked
after them stops the engine the child starts. A child whose own checks refuse
the pipeline ends it ``failed`` with the reason kept; a child that looks
before its record is written waits for it. The engine is a real throwaway
process behind the faked Snakemake spawn, as in
``tests/test_pipeline_recovery.py``.
"""

from __future__ import annotations

import os
import threading
import time

import pytest
from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.fixtures import fakes
from tests.fixtures.conftest import mocked_snakemake, wait_until_gone
from tests.fixtures.routes import canvas_client
from tests.harness import Scenario, build_project, node, selector, wire
from wfc import layout
from wfc.execution import (
    PipelineDocumentError,
    cancel_recorded_pipeline,
    read_pipeline_record,
    run_pipeline,
    start_detached_pipeline,
)
from wfc.execution.pipeline_list import list_pipelines
from wfc.execution.pipeline_outcome import launch_refusal
from wfc.execution.pipeline_record import request_cancel
from wfc.execution.recovery import close_out_pipeline
from wfc.persistence import PipelineRun, Run, get_session

#: The scenario env's image is in the Docker daemon; the engine is stubbed.
_IMAGE_PRESENT = lambda ref: ref  # noqa: E731


def _project(git_project, monkeypatch):
    fakes.stub_docker_image_inspect(monkeypatch, _IMAGE_PRESENT)
    return build_project(Scenario(
        nodes=[selector(), node("a", inputs=[wire("sel")])],
        samples=["S1"], pipeline_id="detached"), root=git_project, monkeypatch=monkeypatch)


def _detach(project, child_pid=None, spawn=None) -> str:
    """``start_detached_pipeline`` with a spawn that names ``child_pid`` as the child."""
    def _named(argv, cwd, log_path):
        return child_pid if child_pid is not None else os.getpid()

    started = start_detached_pipeline(
        str(project.pipeline_json), lambda pid, root: ["never-run", pid],
        project_root=str(project.root), spawn=spawn or _named)
    return started.pipeline_id


def _stored(pid: str) -> PipelineRun | None:
    with get_session() as s:
        return s.get(PipelineRun, pid)


@workflow(purpose="A detached pipeline cancelled at once, before its own process "
                  "launched it: it reads running (never succeeded) until that "
                  "process ends it cancelled without running its checks")
def test_a_cancel_right_after_the_detach_ends_it_cancelled_before_its_checks(
        git_project, monkeypatch):
    project = _project(git_project, monkeypatch)
    root = project.root

    口 = Step(step_num=1, name="Detached and listed",
             purpose="The row and the record are written before the id returns")
    pid = _detach(project)
    assert {p.pipeline_id: p.status for p in list_pipelines(root)}[pid] == "running"

    口 = Step(step_num=2, name="Cancelled at once",
             purpose="The owner is alive, so the cancel sets the flag and stores "
                     "the status: running, not succeeded")
    outcome = cancel_recorded_pipeline(root, pid)
    assert outcome.owner_alive
    assert _stored(pid).status == "running"

    口 = Step(step_num=3, name="The child stops before its checks",
             purpose="Its document path is gone, so a check would refuse it; it "
                     "ends cancelled instead, nothing frozen")
    with pytest.raises(RuntimeError, match="cancelled before its launch"):
        run_pipeline(pipeline_path=str(root / "gone.json"), project_root=str(root),
                     pipeline_id=pid, reserved=True)

    口 = Step(step_num=4, name="Stored and listed cancelled",
             purpose="The record is gone, the ending kept, no run row")
    assert read_pipeline_record(root, pid) is None
    assert not layout.pipeline_doc_path(root, pid).exists()
    stored = _stored(pid)
    assert (stored.status, stored.ended_at is not None) == ("cancelled", True)
    ending = launch_refusal(root, pid)
    assert ending is not None and ending.cancelled
    assert {p.pipeline_id: p.status for p in list_pipelines(root)}[pid] == "cancelled"


def test_a_canvas_started_before_the_child_launches_reads_it_running(
        git_project, monkeypatch):
    """The canvas's start-up pass stores every row's status; a detached
    pipeline whose child has not frozen its document is stored running."""
    project = _project(git_project, monkeypatch)
    pid = _detach(project)

    with canvas_client(project.root, monkeypatch):
        pass

    assert _stored(pid).status == "running"


@pytest.mark.parametrize("ending", ["cancel", "close-out"])
def test_a_detached_pipeline_whose_child_died_before_launching_ends_as_closed(
        git_project, monkeypatch, processes, ending):
    """The child is gone before it launched: a cancel closes it out cancelled,
    the recovery's close-out failed; never succeeded."""
    project = _project(git_project, monkeypatch)
    child = processes()
    pid = _detach(project, child_pid=child.pid)
    child.kill()
    child.wait()
    wait_until_gone(child.pid)

    if ending == "cancel":
        cancel_recorded_pipeline(project.root, pid)
    else:
        close_out_pipeline(project.root, pid)

    assert read_pipeline_record(project.root, pid) is None
    assert _stored(pid).status == ("cancelled" if ending == "cancel" else "failed")


@workflow(purpose="A cancel asked after the child's checks, before its engine "
                  "starts: the engine it starts is stopped, and every step ends "
                  "cancelled by the user")
def test_a_cancel_after_the_childs_checks_stops_the_engine_it_starts(
        git_project, monkeypatch, processes):
    project = _project(git_project, monkeypatch)
    root = project.root
    pid = _detach(project)

    口 = Step(step_num=1, name="The child launches it; the cancel comes meanwhile",
             purpose="Set while the Snakefile is written, after the checks and "
                     "before the engine starts; the engine is a real process")
    engine = processes()
    gen_patch, popen_patch = mocked_snakemake(1)
    gen_patch.kwargs["side_effect"] = lambda *a, **k: (request_cancel(root, pid),
                                                       "# fake")[1]
    proc = popen_patch.kwargs["return_value"]
    proc.pid = engine.pid
    proc.wait.side_effect = lambda *a, **k: (engine.wait(timeout=10), 1)[1]
    with gen_patch, popen_patch, pytest.raises(RuntimeError):
        run_pipeline(pipeline_path=str(project.pipeline_json),
                     project_root=str(root), pipeline_id=pid, reserved=True)

    口 = Step(step_num=2, name="Stopped, and cancelled by the user",
             purpose="The engine is gone, every row is cancelled with reason user, "
                     "the record is gone and the pipeline is stored cancelled")
    assert engine.poll() is not None, "the engine was stopped"
    with get_session() as s:
        rows = list(s.exec(select(Run).where(Run.pipeline_id == pid)).all())
    assert rows and {(r.status, r.cancel_reason) for r in rows} == {("cancelled", "user")}
    assert read_pipeline_record(root, pid) is None
    assert _stored(pid).status == "cancelled"


@workflow(purpose="A detached pipeline whose child's own checks refuse it ends "
                  "failed with the reason kept beside it and no record left, so "
                  "the id the terminal printed is listed and explained")
def test_a_child_refused_at_its_checks_ends_the_pipeline_failed(git_project, monkeypatch):
    project = _project(git_project, monkeypatch)
    root = project.root
    pid = _detach(project)

    with pytest.raises(PipelineDocumentError) as raised:
        run_pipeline(pipeline_path=str(root / "gone.json"), project_root=str(root),
                     pipeline_id=pid, reserved=True)

    assert read_pipeline_record(root, pid) is None
    stored = _stored(pid)
    assert stored is not None and stored.status == "failed"
    assert stored.ended_at is not None
    refusal = launch_refusal(root, pid)
    assert refusal is not None and refusal.reason == str(raised.value)
    assert not refusal.cancelled
    listed = {p.pipeline_id: p.status for p in list_pipelines(root)}
    assert listed[pid] == "failed"


def test_a_child_that_looks_before_its_record_is_written_waits_for_it(
        git_project, monkeypatch):
    """The child starts before the terminal writes its record; it waits for
    it, so its refusal ends the pipeline failed and no record is left."""
    project = _project(git_project, monkeypatch)
    root = project.root
    raised: list[BaseException] = []

    def _child(pid: str) -> None:
        try:
            run_pipeline(pipeline_path=str(root / "gone.json"), project_root=str(root),
                         pipeline_id=pid, reserved=True)
        except BaseException as exc:  # noqa: BLE001 - read below
            raised.append(exc)

    threads: list[threading.Thread] = []

    def _spawn_first(argv, cwd, log_path):
        # The child runs, and looks for its record, before this returns.
        threads.append(threading.Thread(target=_child, args=(argv[1],)))
        threads[0].start()
        time.sleep(0.5)
        return os.getpid()

    pid = _detach(project, spawn=_spawn_first)
    threads[0].join(timeout=30)

    assert raised and isinstance(raised[0], PipelineDocumentError)
    assert read_pipeline_record(root, pid) is None
    assert _stored(pid).status == "failed"
