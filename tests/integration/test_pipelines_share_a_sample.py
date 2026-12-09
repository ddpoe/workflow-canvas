"""Pipelines that read one sample run side by side in one project.

Real Snakemake, real ``run-step``, steps in real containers. A first
``wfc run-pipeline`` runs in its own process with a step that runs for a
while; while that step runs, a second run over the same sample starts and
must run and complete, not be refused for the engine's lock:

1. a different pipeline, from the CLI; both read the registered bytes;
2. the same pipeline again; its shared step waits on the first run's claim
   and reuses its result, so it is computed once;
3. a ``wfc try`` of a draft over the sample, while a pipeline over it ends:
   the try holds the sample's view, so that end leaves it in place;
4. a pipeline submitted through the canvas's run route: the canvas and the
   CLI behave alike.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

import pytest
from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.conftest import pin_project_root, requires_docker
from tests.fixtures.conftest import (
    FIXTURE_METHODS_DIR,
    create_sample_csv,
    register_test_method,
)
from tests.integration.conftest import environ_with_home, turn_update_check_off
from tests.integration.test_linux_engine_cancel import (
    _rows,
    _stop_what_the_launch_started,
    _wait_for_running_step,
)
from wfc import layout

pytestmark = [pytest.mark.integration, requires_docker]

SAMPLE = "sample_a"

#: How long a run over the sample may take to settle.
SETTLE_TIMEOUT_S = 900.0


def _prepare(project) -> bytes:
    """Turn the update check off (committed), register heartbeat, register the sample.

    Returns:
        The sample's registered bytes.
    """
    turn_update_check_off(project)
    subprocess.run(["git", "commit", "-q", "-m", "updates: check off", "--",
                    str(layout.marker_path(project))],
                   cwd=project, check=True, capture_output=True)
    register_test_method(project_dir=project, module_name="test_pipeline",
                         method_dir=FIXTURE_METHODS_DIR / "heartbeat",
                         method_name="heartbeat")
    return create_sample_csv(project, SAMPLE, num_rows=3).read_bytes()


def _chain_nodes(duration_s: float) -> tuple[list[dict], list[dict]]:
    """selector -> heartbeat -> transform over the sample, as nodes and links."""
    nodes = [
        {"id": "selector_1", "type": "input_selector", "samples": [SAMPLE]},
        {"id": "heartbeat_1", "method": "heartbeat", "module": "test_pipeline",
         "params": {"duration_s": duration_s, "stdout_lines": 1, "stderr_every": 0}},
        {"id": "transform_1", "method": "transform", "module": "test_pipeline",
         "params": {"suffix": "_t"}},
    ]
    links = [{"source": "selector_1", "target": "heartbeat_1"},
             {"source": "heartbeat_1", "target": "transform_1"}]
    return nodes, links


def _chain(pipeline_factory, name: str, duration_s: float):
    """Write the chain as a pipeline document; return its path."""
    nodes, links = _chain_nodes(duration_s)
    return pipeline_factory(name=name, nodes=nodes, links=links, samples=[])


def _run_pipeline_argv(pipeline_path, project) -> list[str]:
    """The ``wfc run-pipeline`` command line for one pipeline of *project*."""
    return [sys.executable, "-m", "wfc", "run-pipeline",
            "--pipeline", str(pipeline_path), "--project-root", str(project),
            "--cores", "1"]


def _start_first(project, pipeline_path, env):
    """Start ``wfc run-pipeline`` in its own process; wait until a step runs.

    Returns:
        ``(process, log, pipeline id)``.
    """
    log = project / "first-run.log"
    with log.open("w") as out:
        owner = subprocess.Popen(_run_pipeline_argv(pipeline_path, project),
                                 cwd=project, env=env,
                                 stdout=out, stderr=subprocess.STDOUT)
    try:
        return owner, log, _wait_for_running_step(owner, log)
    except BaseException:
        _stop_what_the_launch_started(owner, project, None)
        raise


def _run_cli(argv: list[str], project, env) -> tuple[int, str]:
    """Run a wfc command line to its end; return its exit code and output."""
    done = subprocess.run(argv, cwd=project, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=SETTLE_TIMEOUT_S)
    return done.returncode, done.stdout + done.stderr


def _heartbeat_runs():
    """Every completed heartbeat run row, by id."""
    from wfc.persistence import Method, Run, get_session

    with get_session() as session:
        return session.exec(
            select(Run).join(Method, Run.method_id == Method.id)
            .where(Method.name == "heartbeat", Run.status == "completed")
            .order_by(Run.id)).all()


@workflow(purpose="With the real engine, a second pipeline over the sample a "
                  "running pipeline reads starts while the first runs, is not "
                  "refused for the engine's lock, and completes; both read the "
                  "sample's registered bytes")
def test_two_pipelines_over_one_sample_run_side_by_side(
        pipeline_factory, register_fixture_methods, subprocess_home):
    from wfc.storage import resolve_output

    project = register_fixture_methods
    registered = _prepare(project)
    env = environ_with_home(subprocess_home)

    口 = Step(step_num=1, name="Start a pipeline whose first step runs a while",
             purpose="wfc run-pipeline in its own process; wait until its "
                     "heartbeat step's row is running")
    owner, log, first = _start_first(project, _chain(pipeline_factory, "first", 60.0), env)
    try:
        口 = Step(step_num=2, name="Run a second pipeline over the same sample",
                 purpose="A different pipeline document over the same sample, "
                         "started and run to its end while the first's step runs")
        code, output = _run_cli(
            _run_pipeline_argv(_chain(pipeline_factory, "second", 1.0), project),
            project, env)
        first_running = owner.poll() is None
        assert "LockException" not in output, output
        assert code == 0, output
        assert first_running, "the second run waited for the first to end"
        assert owner.wait(timeout=SETTLE_TIMEOUT_S) == 0, log.read_text(errors="replace")
    finally:
        if owner.poll() is None:
            _stop_what_the_launch_started(owner, project, first)

    口 = Step(step_num=3, name="Both completed over the same bytes",
             purpose="Every target of both pipelines completed; each heartbeat "
                     "passes its input through, so each pipeline's output is "
                     "the sample's registered bytes")
    rows = sorted((node, sample, status) for node, sample, status, _, _ in _rows())
    assert rows == [("heartbeat_1", SAMPLE, "completed")] * 2 + [
        ("transform_1", SAMPLE, "completed")] * 2
    runs = _heartbeat_runs()
    assert len({run.pipeline_id for run in runs}) == 2
    outputs = [resolve_output(run.id, "output", project_dir=project)[0].read_bytes()
               for run in runs]
    assert outputs == [registered, registered], "a pipeline read other bytes"


@workflow(purpose="With the real engine, the same pipeline started again while "
                  "it runs is not refused: its shared step waits on the first "
                  "run's claim and reuses its result, so it is computed once")
def test_the_same_pipeline_twice_runs_both_times_and_computes_its_step_once(
        pipeline_factory, register_fixture_methods, subprocess_home):
    project = register_fixture_methods
    _prepare(project)
    env = environ_with_home(subprocess_home)
    path = _chain(pipeline_factory, "twice", 40.0)

    口 = Step(step_num=1, name="Start the pipeline",
             purpose="Wait until its heartbeat step's row is running")
    owner, log, first = _start_first(project, path, env)
    try:
        口 = Step(step_num=2, name="Start the same pipeline again",
                 purpose="The same document; its heartbeat claim finds the "
                         "first's running claim, waits, and reuses the result")
        code, output = _run_cli(_run_pipeline_argv(path, project), project, env)
        assert "LockException" not in output, output
        assert code == 0, output
        assert owner.wait(timeout=SETTLE_TIMEOUT_S) == 0, log.read_text(errors="replace")
    finally:
        if owner.poll() is None:
            _stop_what_the_launch_started(owner, project, first)

    口 = Step(step_num=3, name="The heartbeat was computed once",
             purpose="Two completed heartbeat rows, one per pipeline; the "
                     "second's reuses the first's result")
    runs = _heartbeat_runs()
    assert len(runs) == 2 and len({run.pipeline_id for run in runs}) == 2
    computed = [run for run in runs if run.cache_source_run_id is None]
    reused = [run for run in runs if run.cache_source_run_id is not None]
    assert len(computed) == 1 and len(reused) == 1, [
        (run.pipeline_id, run.cache_source_run_id) for run in runs]
    assert reused[0].cache_source_run_id == computed[0].id


@workflow(purpose="With the real engine, a wfc try over a sample and a pipeline "
                  "over it run side by side: the pipeline ends while the try's "
                  "step runs, the try holds the sample's view, so the view stays "
                  "and the try completes; its own end then removes the view")
def test_a_try_and_a_pipeline_over_one_sample_run_side_by_side(
        pipeline_factory, register_fixture_methods, subprocess_home, tmp_path):
    from wfc.storage import sample_data_path

    project = register_fixture_methods
    _prepare(project)
    env = environ_with_home(subprocess_home)
    folder = tmp_path / "beat"
    folder.mkdir()
    shutil.copy(FIXTURE_METHODS_DIR / "heartbeat" / "method.yaml", folder / "method.yaml")
    shutil.copy(FIXTURE_METHODS_DIR / "heartbeat" / "heartbeat.py", folder / "beat.py")
    view = sample_data_path(project, SAMPLE)

    口 = Step(step_num=1, name="Start a try of a draft over the sample",
             purpose="wfc try in its own process, its heartbeat running a "
                     "while; wait until its restore made the view")
    try_log = project / "try.log"
    argv = [sys.executable, "-m", "wfc", "try", str(folder), "--module", "test_pipeline",
            "--sample", SAMPLE, "--params",
            json.dumps({"duration_s": 60.0, "stdout_lines": 1, "stderr_every": 0})]
    with try_log.open("w") as out:
        tried = subprocess.Popen(argv, cwd=project, env=env,
                                 stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + SETTLE_TIMEOUT_S
        while not view.exists():
            assert tried.poll() is None, try_log.read_text(errors="replace")
            assert time.monotonic() < deadline, try_log.read_text(errors="replace")
            time.sleep(0.5)

        口 = Step(step_num=2, name="A pipeline over the sample runs and ends",
                 purpose="It is not refused, and its end leaves the view the "
                         "try holds")
        nodes = [{"id": "selector_1", "type": "input_selector", "samples": [SAMPLE]},
                 {"id": "transform_1", "method": "transform", "module": "test_pipeline",
                  "params": {"suffix": "_p"}}]
        path = pipeline_factory(name="alongside", nodes=nodes,
                                links=[{"source": "selector_1", "target": "transform_1"}],
                                samples=[])
        code, output = _run_cli(_run_pipeline_argv(path, project), project, env)
        assert code == 0, output
        assert tried.poll() is None, "the try ended before the pipeline did"
        assert view.exists(), "the pipeline's end removed the view the try reads"

        口 = Step(step_num=3, name="The try completes, and its end releases the view",
                 purpose="No other pipeline holds the sample then")
        assert tried.wait(timeout=SETTLE_TIMEOUT_S) == 0, try_log.read_text(errors="replace")
    finally:
        if tried.poll() is None:
            _stop_what_the_launch_started(tried, project, None)
    assert not view.exists()


@workflow(purpose="With the real engine, a pipeline submitted through the "
                  "canvas's run route over the sample a CLI pipeline is running "
                  "is not refused and completes, as a second CLI run does")
def test_a_canvas_run_and_a_cli_run_over_one_sample_run_side_by_side(
        pipeline_factory, register_fixture_methods, subprocess_home, monkeypatch):
    from fastapi.testclient import TestClient

    from wfc.canvas.server import app
    from wfc.canvas.state import _active_jobs

    project = register_fixture_methods
    _prepare(project)
    env = environ_with_home(subprocess_home)

    口 = Step(step_num=1, name="Start a CLI pipeline whose first step runs a while",
             purpose="Wait until its heartbeat step's row is running")
    owner, log, first = _start_first(project, _chain(pipeline_factory, "cli", 60.0), env)
    try:
        口 = Step(step_num=2, name="Submit a pipeline over the same sample through the canvas",
                 purpose="POST /api/workflow/run, then poll the status route "
                         "until the job has ended")
        pin_project_root(monkeypatch, project)
        _active_jobs.clear()
        client = TestClient(app, raise_server_exceptions=False)
        nodes, links = _chain_nodes(1.0)
        nodes[0] = {**nodes[0], "params": {}, "source": "registered", "fan_mode": "out"}
        response = client.post("/api/workflow/run", json={
            "name": "canvas", "samples": [SAMPLE], "nodes": nodes,
            "links": [{**link, "sourceHandle": "output", "targetHandle": "data"}
                      for link in links]})
        assert response.status_code == 200, response.text
        job_id = response.json()["job_id"]
        deadline = time.monotonic() + SETTLE_TIMEOUT_S
        body: dict = {}
        while time.monotonic() < deadline:
            body = client.get(f"/api/workflow/status/{job_id}").json()
            if not body["thread_alive"] and body["overall_status"] not in ("pending", "running"):
                break
            time.sleep(1.0)
        first_running = owner.poll() is None
        assert body.get("overall_status") == "completed", body
        assert first_running, "the canvas run waited for the CLI run to end"
        assert owner.wait(timeout=SETTLE_TIMEOUT_S) == 0, log.read_text(errors="replace")
    finally:
        if owner.poll() is None:
            _stop_what_the_launch_started(owner, project, first)

    口 = Step(step_num=3, name="Every target of both completed",
             purpose="Two heartbeat and two transform rows, all completed")
    rows = sorted((node, sample, status) for node, sample, status, _, _ in _rows())
    assert rows == [("heartbeat_1", SAMPLE, "completed")] * 2 + [
        ("transform_1", SAMPLE, "completed")] * 2
