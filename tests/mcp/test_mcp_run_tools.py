"""The run tools against the real app: run, its wait and its one retry, and cancel (US-3).

A project with ``fit`` registered (Docker said up) is served by the real
canvas app; each tool is called through the SDK's in-memory client
(``tests/mcp/harness.py``). A pipeline that must stay running is the
submission's handoff held open (``stub_pipeline_submission``); a pipeline
that must leave runs is driven through production's run step from the
engine's launch (``fake_engine_process``).
"""

from __future__ import annotations

import dataclasses
import re
import threading
import time
import uuid

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures import fakes
from tests.fixtures.fakes import fake_engine_process, mocked_snakemake, stub_pipeline_submission
from tests.fixtures.pipeline_verbs import docker_up_project, fit_document
from tests.fixtures.routes import canvas_client
from tests.harness import drive_target, node, wire
from tests.harness.scenario import SELECTOR_ID
from tests.mcp.harness import WrappedCanvas, call_tools, text_of
from wfc.canvas.state import _active_jobs
from wfc.execution import ENGINE_NOT_STOPPED_HINT
from wfc.mcp.calls import Limits
from wfc.mcp.canvas import STATUS_PATH

RUN_PATH = "/api/workflow/run"
#: A deadline (7.5 s) shorter than the wait that outlasts it below. The wait bounds the
#: headroom: a request may take 7 s, and the call has 7.5 s beyond its wait, so a loaded
#: machine that answers slowly still answers in time.
WAITING = Limits(connect=1.0, read=7.0, long=7.0, other=7.0, margin=0.5)
#: A wait longer than WAITING's deadline.
OUTLASTING_WAIT = 8


@pytest.fixture
def served(tmp_project, monkeypatch):
    """A project with ``fit`` registered, served by the canvas app; ``(app, root, project)``."""
    project = docker_up_project(tmp_project, monkeypatch, node("fit", inputs=[wire(SELECTOR_ID)]))
    client = canvas_client(project.root, monkeypatch)
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    yield client.app, project.root, project
    for job in list(_active_jobs.values()):
        if job.get("thread") is not None:
            job["thread"].join(timeout=10)
    _active_jobs.clear()


def _the_job():
    """The one pipeline id in the server's job table."""
    (pipeline_id,) = list(_active_jobs)
    return pipeline_id


@workflow(purpose="run starts a pipeline under an id wfc-mcp minted and waits for it to end; "
                  "status then gives each step's runs and logs a run's own output")
def test_run_starts_a_pipeline_that_status_and_logs_follow(served, monkeypatch):
    app, root, project = served
    driven = []

    def engine_runs_fit(argv, **_kwargs):
        moved = dataclasses.replace(project, pipeline_id=_the_job())
        obs = drive_target(moved, "fit", monkeypatch=monkeypatch)
        driven.extend(str(r.run_id) for r in obs.runs.values())

    Step(step_num=1, name="Run the document and wait for it",
         purpose="The engine's launch drives fit's target under the minted id")
    gen_patch, _ = mocked_snakemake(0)
    with gen_patch, fake_engine_process(only_snakemake=True, launch=engine_runs_fit):
        (ran,) = call_tools(app, root, [("run", {"document": fit_document(name="alpha"),
                                             "wait_seconds": 40})])
    assert not ran.is_error, text_of(ran)
    pipeline_id = text_of(ran).split()[1]
    assert f"Pipeline {pipeline_id} started." in text_of(ran)
    assert "still running" not in text_of(ran) and "Engine: not running" in text_of(ran)

    Step(step_num=2, name="status and logs read what it left",
         purpose="status lists fit with its run id; logs reads that run")
    (run_id,) = driven
    status, logs = call_tools(app, root, [("status", {"id": pipeline_id}),
                                      ("logs", {"id": run_id})])
    assert f"Pipeline: {pipeline_id}" in text_of(status)
    fit_line = next(line for line in text_of(status).splitlines() if line.startswith("fit"))
    assert run_id in fit_line
    assert not logs.is_error and "stderr:" in text_of(logs)


@workflow(purpose="A run whose connection drops is sent once more with the same id; after a "
                  "canvas restart between the two, the second answers the pipeline the first "
                  "started and nothing starts twice")
def test_a_dropped_run_is_sent_once_more_and_starts_nothing_twice_across_a_restart(
        served, monkeypatch):
    app, root, _project = served
    started: list[str] = []

    def restart():
        for job in list(_active_jobs.values()):
            job["thread"].join(timeout=10)
        canvas_client(root, monkeypatch)

    wrapped = WrappedCanvas(app, drop={RUN_PATH}, on_drop=restart)
    with stub_pipeline_submission(run_pipeline=lambda **kw: started.append(kw["pipeline_id"])):
        (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="alpha")})])

    assert not ran.is_error, text_of(ran)
    assert len(started) == 1
    assert f"Pipeline {started[0]} was already started with this id; nothing new" in text_of(ran)


@workflow(purpose="A run whose start and its one retry both lose their answers starts one "
                  "pipeline and names the id it was sent with, so the agent asks status "
                  "instead of starting a second")
def test_a_run_unanswered_after_its_retry_names_its_id_for_status(served):
    app, root, _project = served
    started: list[str] = []
    wrapped = WrappedCanvas(app, drop={RUN_PATH}, drops=2)
    with stub_pipeline_submission(run_pipeline=lambda **kw: started.append(kw["pipeline_id"])):
        (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="alpha")})])
    assert ran.is_error
    assert len(started) == 1
    assert f"It was sent with the id {started[0]}: status with that id" in text_of(ran)


@workflow(purpose="A run whose connection drops and whose canvas is still down at the one "
                  "retry says the canvas is down and names the id the start carried, so the "
                  "agent asks status instead of starting a second pipeline")
def test_a_retry_that_meets_the_canvas_down_names_its_id_for_status(served):
    app, root, _project = served
    started: list[str] = []
    wrapped = WrappedCanvas(app, drop={RUN_PATH})
    wrapped.on_drop = wrapped.go_down
    with stub_pipeline_submission(run_pipeline=lambda **kw: started.append(kw["pipeline_id"])):
        (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="alpha")})])
    assert ran.is_error
    assert len(started) == 1
    assert "The canvas is not running" in text_of(ran)
    # One piece of advice: start the canvas, then ask status; never "try again".
    assert (f"It was sent with the id {started[0]}: call start_canvas to start the canvas; "
            f"then status with that id") in text_of(ran)
    assert "try again" not in text_of(ran).lower()


@workflow(purpose="A run whose canvas goes down while the call waits for the pipeline it "
                  "started says it started, says the wait failed, and gives one piece of "
                  "advice: start the canvas, then follow the id with status, and do not "
                  "call run again (never 'try again'), so the agent starts nothing twice")
def test_a_wait_that_fails_after_the_start_keeps_the_started_id(served):
    app, root, _project = served
    release = threading.Event()
    wrapped = WrappedCanvas(app, down_after={RUN_PATH})
    try:
        with stub_pipeline_submission(run_pipeline=lambda **_kw: release.wait(30)):
            (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="a"),
                                                         "wait_seconds": 5})])
    finally:
        release.set()

    text = text_of(ran)
    assert ran.is_error
    pipeline_id = _the_job()
    assert len(_active_jobs) == 1
    before, down, after = text.partition("The canvas is not running")
    assert down, text
    assert f"Pipeline {pipeline_id} started." in before, text
    assert f"status with {pipeline_id}" in after, text
    # One piece of advice: start the canvas first, then status; never "try again".
    assert "try again" not in text.lower(), text
    assert after.index("start_canvas") < after.index(f"status with {pipeline_id}"), text
    assert "Do not call run again." in after, text


#: A deadline (4 s plus a 1 s wait) that passes before one request's limit (8 s): a
#: status request held unanswered during the wait outlasts the call, not its own limit.
STALLED_WAIT = Limits(connect=1.0, read=8.0, long=8.0, other=8.0, margin=-4.0)


@workflow(purpose="A run whose call deadline passes while it waits for the pipeline it "
                  "started opens with the start's notice and names the id for status, "
                  "with no 'try again' and no 'may still finish the change'")
def test_a_deadline_that_passes_during_the_wait_keeps_the_started_id(served):
    app, root, _project = served
    release = threading.Event()
    wrapped = WrappedCanvas(app, stall_after={RUN_PATH})
    try:
        with stub_pipeline_submission(run_pipeline=lambda **_kw: release.wait(30)):
            (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="a"),
                                                         "wait_seconds": 1})],
                                limits=STALLED_WAIT)
    finally:
        release.set()

    text = text_of(ran)
    assert ran.is_error
    pipeline_id = _the_job()
    before, deadline, after = text.partition("run did not finish within 5 s")
    assert deadline, text
    assert f"Pipeline {pipeline_id} started." in before, text
    assert f"status with {pipeline_id}" in after and "Do not call run again." in after, text
    assert "try again" not in text.lower() and "finish the change" not in text, text


@workflow(purpose="A run whose status poll during the wait gets an error the canvas does not "
                  "explain says what failed and gives only the wait's advice: status with the "
                  "id, and do not call run again; never the error's own 'try again'")
def test_an_unexplained_error_during_the_wait_gives_only_the_waits_advice(served):
    app, root, _project = served
    release = threading.Event()
    wrapped = WrappedCanvas(app, fail_after={RUN_PATH})
    try:
        with stub_pipeline_submission(run_pipeline=lambda **_kw: release.wait(30)):
            (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="a"),
                                                         "wait_seconds": 5})])
    finally:
        release.set()

    text = text_of(ran)
    assert ran.is_error
    pipeline_id = _the_job()
    before, failed, after = text.partition("with HTTP 500 and no explanation.")
    assert failed, text
    assert f"Pipeline {pipeline_id} started." in before, text
    assert after == (f" It had started before that: call status with {pipeline_id} to follow "
                     f"it. Do not call run again."), text


@workflow(purpose="A run whose connection drops and whose one retry finds something other "
                  "than this project's canvas at the address says what answers there, then "
                  "gives one piece of advice: ask the user to stop it or to point "
                  "WFC_CANVAS_URL in wfc-mcp's configuration at this project's canvas; "
                  "when they have, start_canvas, then status with the id the start "
                  "carried; never 'try again'")
def test_a_retry_that_meets_a_wrong_canvas_gives_one_piece_of_advice(served):
    app, root, _project = served
    started: list[str] = []
    wrapped = WrappedCanvas(app, drop={RUN_PATH})
    wrapped.on_drop = lambda: wrapped.fail.add(STATUS_PATH)
    with stub_pipeline_submission(run_pipeline=lambda **kw: started.append(kw["pipeline_id"])):
        (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="alpha")})])

    text = text_of(ran)
    assert ran.is_error
    assert len(started) == 1
    assert (f"is not a wfc canvas that says which project it serves (HTTP 500). It was sent "
            f"with the id {started[0]}: ask the user to stop what answers at "
            f"http://canvas.test, or to point WFC_CANVAS_URL in wfc-mcp's MCP configuration "
            f"at this project's canvas and restart wfc-mcp; when they have, call "
            f"start_canvas; then status with that id tells whether it started. Call this "
            f"tool again only if status says no such id exists.") in text, text
    assert "try again" not in text.lower(), text


#: A call deadline (1 s) shorter than one request's limit (3 s): a start and its one
#: retry together can outlast the call's deadline the same way.
OUTLASTED = Limits(connect=1.0, read=3.0, long=3.0, other=3.0, margin=-2.0)


@workflow(purpose="A run whose start outlasts the call's deadline says it did not finish "
                  "in time and names the id its start carried, for status")
def test_a_run_past_its_deadline_names_the_id_its_start_carried(served):
    app, root, _project = served
    wrapped = WrappedCanvas(app, stall={RUN_PATH})
    (ran,) = call_tools(wrapped, root, [("run", {"document": fit_document(name="alpha")})],
                    limits=OUTLASTED)
    assert ran.is_error
    assert "run did not finish within 1 s" in text_of(ran)
    sent = re.search(r"It was sent with the id (\S+): status with that id", text_of(ran))
    assert sent is not None, text_of(ran)
    uuid.UUID(sent.group(1))


@pytest.mark.parametrize("tool", ["run", "cancel"])
@workflow(purpose="A changing call whose deadline passes while it is still finding the "
                  "canvas, before it sent anything, says to try again: it names no id and "
                  "never says the canvas may still finish the change")
def test_a_deadline_before_anything_was_sent_says_try_again(served, tool):
    app, root, _project = served
    arguments = ({"document": fit_document(name="alpha")} if tool == "run"
                 else {"id": str(uuid.uuid4())})
    wrapped = WrappedCanvas(app, stall={STATUS_PATH})
    (ended,) = call_tools(wrapped, root, [(tool, arguments)], limits=OUTLASTED)

    text = text_of(ended)
    assert ended.is_error
    assert (f"{tool} did not finish within 1 s (it was waiting on GET {STATUS_PATH}). "
            f"Try again") in text, text
    assert "finish the change" not in text and "It was sent" not in text, text


@workflow(purpose="run's wait_seconds holds the call past its own deadline until the pipeline "
                  "ends, or says it is still running when the wait runs out; a wait over 45 s "
                  "starts nothing")
def test_run_waits_for_the_end_past_its_deadline_or_says_it_still_runs(served):
    app, root, _project = served
    release = threading.Event()

    def held(**_kwargs):
        release.wait(30)

    with stub_pipeline_submission(run_pipeline=held):
        Step(step_num=1, name="A wait longer than the deadline that runs out",
             purpose="The deadline is 7.5 s; the wait 8 s ends with the pipeline running")
        (still,) = call_tools(app, root, [("run", {"document": fit_document(name="a"),
                                               "wait_seconds": OUTLASTING_WAIT})],
                          limits=WAITING)
        first = _the_job()
        release.set()
        _active_jobs[first]["thread"].join(timeout=10)
        release.clear()

        Step(step_num=2, name="A pipeline that ends inside the wait",
             purpose="Released after 1 s; the call returns its end well before 20 s")
        threading.Timer(1.0, release.set).start()
        began = time.monotonic()
        ended, too_long = call_tools(app, root, [
            ("run", {"document": fit_document(name="b"), "wait_seconds": 20}),
            ("run", {"document": fit_document(name="c"), "wait_seconds": 46})], limits=WAITING)
        took = time.monotonic() - began

    assert not still.is_error, text_of(still)
    assert WAITING.other + WAITING.margin < OUTLASTING_WAIT
    assert f"Pipeline {first} is still running after {OUTLASTING_WAIT} s" in text_of(still)
    assert "Engine: running" in text_of(still)
    assert not ended.is_error, text_of(ended)
    assert "Engine: not running" in text_of(ended) and "still running" not in text_of(ended)
    assert took < 15
    assert too_long.is_error and "at most 45 s" in text_of(too_long)
    assert len(_active_jobs) == 2


@pytest.mark.parametrize("kill", ["works", "denied"])
@workflow(purpose="cancel stops a running pipeline's engine; a kill the system refuses comes "
                  "back as the canvas's refusal, saying nothing was cancelled")
def test_cancel_stops_a_running_pipeline_or_says_it_could_not(served, monkeypatch, processes,
                                                              kill):
    app, root, _project = served
    engines = []

    def engine_running(**kwargs):
        engine = processes()
        engines.append(engine)
        kwargs["process_registry"](engine)
        engine.wait()

    if kill == "denied":
        fakes.deny_process_kill(monkeypatch)
    with stub_pipeline_submission(run_pipeline=engine_running):
        ran, = call_tools(app, root, [("run", {"document": fit_document(name="a")})])
        pipeline_id = _the_job()
        while not engines:
            time.sleep(0.05)
        cancelled, unknown = call_tools(app, root, [("cancel", {"id": pipeline_id}),
                                                ("cancel", {"id": "not-a-pipeline"})])
        if kill == "denied":
            engines[0].kill()

    assert not ran.is_error, text_of(ran)
    assert unknown.is_error and "Unknown job: not-a-pipeline" in text_of(unknown)
    if kill == "works":
        assert text_of(cancelled) == f"Pipeline {pipeline_id} is cancelled: it was stopped."
    else:
        assert cancelled.is_error
        assert f"The engine of pipeline {pipeline_id} could not be stopped" in text_of(cancelled)
        assert ENGINE_NOT_STOPPED_HINT in text_of(cancelled)
