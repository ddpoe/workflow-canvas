"""``wfc run-pipeline --detach`` with the real engine and Docker.

A detached pipeline is checked in the terminal's process, then runs in a
process of its own; the terminal gets its id back at once. ``wfc cancel``
stops it from another process and leaves nothing running: no engine process
and no container. A pipeline the checks refuse exits non-zero before
anything is detached, printing the same ``ERROR:`` lines as a run in the
terminal, and starts nothing.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time

import pytest
from axiom_annotations import Step, workflow

from tests.conftest import requires_docker
from tests.fixtures.conftest import (
    FIXTURE_METHODS_DIR,
    create_sample_csv,
    register_test_method,
)
from tests.integration.conftest import environ_with_home, turn_update_check_off
from tests.integration.test_linux_engine_cancel import _rows
from wfc import layout
from wfc.environments import container_labels, stop_containers
from wfc.environments.containers import list_containers
from wfc.execution import new_pipeline_id, read_pipeline_record
from wfc.execution.lifecycle import PIPELINE_CANCELLED
from wfc.execution.recovery import _engine_process_in, cancel_recorded_pipeline
from wfc.persistence import PipelineRun, get_session

pytestmark = [pytest.mark.integration, requires_docker]

SAMPLE = "sample_a"


def _committed_project(project) -> None:
    """Turn the update check off and commit it: a run refuses a changed tracked file."""
    turn_update_check_off(project)
    subprocess.run(["git", "commit", "-q", "-m", "updates: check off", "--",
                    str(layout.marker_path(project))],
                   cwd=project, check=True, capture_output=True)


def _wfc(project, env, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    """Run one ``wfc`` command in *project* and wait for it to return."""
    return subprocess.run([sys.executable, "-m", "wfc", *args], cwd=project, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _run_dirs(project) -> list[str]:
    """The names of the pipeline run directories the project holds."""
    runs = layout.pipeline_run_dir(project, new_pipeline_id()).parent
    return sorted(p.name for p in runs.iterdir()) if runs.is_dir() else []


def _wait_until_running(project, pipeline_id: str, log_dir, timeout_s: float = 600.0) -> None:
    """Wait until a step of *pipeline_id* runs and its record names the engine."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if any(r[2] == "running" and r[4] == pipeline_id for r in _rows()):
            record = read_pipeline_record(project, pipeline_id)
            if record is not None and record.engine is not None:
                return
        time.sleep(0.5)
    log = layout.detached_log_path(project, pipeline_id)
    raise AssertionError(
        f"no step of {pipeline_id} was running after {timeout_s:.0f}s; "
        f"{log_dir} holds {sorted(p.name for p in log_dir.iterdir())}:\n"
        f"{log.read_text(errors='replace') if log.exists() else '(no detached log)'}")


def _nothing_running(project, pipeline_id: str, timeout_s: float = 120.0) -> tuple:
    """Wait until no engine runs in *project* and no container of the pipeline runs.

    Returns:
        The engine process still seen (None when none) and the container ids
        still running, read last.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        engine = _engine_process_in(project)
        containers = list_containers(container_labels(project, pipeline_id=pipeline_id))
        if (engine is None and not containers) or time.monotonic() > deadline:
            return engine, containers
        time.sleep(1.0)


@workflow(purpose="With the real engine, wfc run-pipeline --detach --json returns at "
                  "once printing only {ok, pipelineId, logDir}; the pipeline runs in "
                  "its own process, and wfc cancel stops it leaving no engine "
                  "process and no container running, the pipeline recorded "
                  "cancelled")
def test_a_detached_pipeline_cancelled_leaves_nothing_running(
        pipeline_factory, register_fixture_methods, subprocess_home):
    project = register_fixture_methods
    _committed_project(project)
    register_test_method(project_dir=project, module_name="test_pipeline",
                         method_dir=FIXTURE_METHODS_DIR / "heartbeat",
                         method_name="heartbeat")
    create_sample_csv(project, SAMPLE, num_rows=3)
    env = environ_with_home(subprocess_home)

    口 = Step(step_num=1, name="Detach a long pipeline",
             purpose="Its one step beats for ten minutes; the command returns "
                     "with the JSON alone on stdout")
    path = pipeline_factory(
        name="detached_long",
        nodes=[
            {"id": "selector_1", "type": "input_selector", "samples": [SAMPLE]},
            {"id": "heartbeat_1", "method": "heartbeat", "module": "test_pipeline",
             "params": {"duration_s": 600.0, "stdout_lines": 600, "stderr_every": 0}},
        ],
        links=[{"source": "selector_1", "target": "heartbeat_1"}],
        samples=[],
    )
    started = time.monotonic()
    detached = _wfc(project, env, "run-pipeline", "--pipeline", str(path),
                    "--project-root", str(project), "--cores", "1",
                    "--detach", "--json", timeout=300)
    took = time.monotonic() - started
    assert detached.returncode == 0, detached.stdout + detached.stderr
    printed = json.loads(detached.stdout)
    assert detached.stdout.strip() == json.dumps(printed)
    assert set(printed) == {"ok", "pipelineId", "logDir"} and printed["ok"] is True
    pipeline_id = printed["pipelineId"]
    log_dir = layout.pipeline_run_dir(project, pipeline_id)
    assert printed["logDir"] == str(log_dir)
    print(f"[detach] the command returned after {took:.1f}s with {printed}")

    ended = False
    try:
        口 = Step(step_num=2, name="The pipeline runs on its own",
                 purpose="A step of the printed pipeline runs and the record names "
                         "its engine, after the command has returned")
        _wait_until_running(project, pipeline_id, log_dir)

        口 = Step(step_num=3, name="Cancel it with wfc cancel",
                 purpose="From another process, answering yes")
        cancelled = _wfc(project, env, "cancel", pipeline_id, "--yes", timeout=300)
        print(f"[detach] wfc cancel exit {cancelled.returncode}:\n"
              f"{cancelled.stdout}{cancelled.stderr}")
        assert cancelled.returncode == 0, cancelled.stdout + cancelled.stderr

        口 = Step(step_num=4, name="Nothing is left running",
                 purpose="No engine process in the project, no container of the "
                         "pipeline, and the pipeline stored as cancelled")
        engine, containers = _nothing_running(project, pipeline_id)
        assert engine is None, engine
        assert containers == [], containers
        ended = True
    finally:
        if not ended:
            cancel_recorded_pipeline(project, pipeline_id)
            stop_containers(container_labels(project, pipeline_id=pipeline_id))
    with get_session() as s:
        stored = s.get(PipelineRun, pipeline_id)
        assert stored is not None and stored.status == PIPELINE_CANCELLED


@workflow(purpose="With the real engine, a detached pipeline is listed by wfc "
                  "pipelines the moment --detach returns, and a wfc cancel issued "
                  "at once (before its own process has launched it) stops it: no "
                  "engine process and no container left, the pipeline stored "
                  "cancelled")
def test_a_detached_pipeline_cancelled_at_once_is_listed_and_stopped(
        pipeline_factory, register_fixture_methods, subprocess_home):
    project = register_fixture_methods
    _committed_project(project)
    register_test_method(project_dir=project, module_name="test_pipeline",
                         method_dir=FIXTURE_METHODS_DIR / "heartbeat",
                         method_name="heartbeat")
    create_sample_csv(project, SAMPLE, num_rows=3)
    env = environ_with_home(subprocess_home)
    path = pipeline_factory(
        name="detached_cancelled_at_once",
        nodes=[
            {"id": "selector_1", "type": "input_selector", "samples": [SAMPLE]},
            {"id": "heartbeat_1", "method": "heartbeat", "module": "test_pipeline",
             "params": {"duration_s": 600.0, "stdout_lines": 600, "stderr_every": 0}},
        ],
        links=[{"source": "selector_1", "target": "heartbeat_1"}],
        samples=[],
    )

    口 = Step(step_num=1, name="Detach it",
             purpose="The command returns the id")
    detached = _wfc(project, env, "run-pipeline", "--pipeline", str(path),
                    "--project-root", str(project), "--cores", "1",
                    "--detach", "--json", timeout=300)
    assert detached.returncode == 0, detached.stdout + detached.stderr
    pipeline_id = json.loads(detached.stdout)["pipelineId"]

    ended = False
    try:
        口 = Step(step_num=2, name="Listed at once",
                 purpose="wfc pipelines --json names it, running")
        listed = _wfc(project, env, "pipelines", "--json", timeout=120)
        assert listed.returncode == 0, listed.stdout + listed.stderr
        assert pipeline_id in listed.stdout, listed.stdout

        口 = Step(step_num=3, name="Cancelled at once",
                 purpose="wfc cancel --yes, without waiting for a step to run")
        cancelled = _wfc(project, env, "cancel", pipeline_id, "--yes", timeout=300)
        print(f"[detach] wfc cancel exit {cancelled.returncode}:\n"
              f"{cancelled.stdout}{cancelled.stderr}")
        assert cancelled.returncode == 0, cancelled.stdout + cancelled.stderr

        口 = Step(step_num=4, name="Nothing is left running",
                 purpose="Once the child has ended: no record, no engine, no "
                         "container, the pipeline stored cancelled")
        deadline = time.monotonic() + 600
        while (read_pipeline_record(project, pipeline_id) is not None
               and time.monotonic() < deadline):
            time.sleep(1.0)
        engine, containers = _nothing_running(project, pipeline_id)
        assert engine is None, engine
        assert containers == [], containers
        ended = True
    finally:
        if not ended:
            cancel_recorded_pipeline(project, pipeline_id)
            stop_containers(container_labels(project, pipeline_id=pipeline_id))
    with get_session() as s:
        stored = s.get(PipelineRun, pipeline_id)
        assert stored is not None and stored.status == PIPELINE_CANCELLED


@workflow(purpose="A pipeline the checks refuse makes wfc run-pipeline --detach exit "
                  "non-zero before detaching, with the same ERROR: lines a run in "
                  "the terminal prints, and starts no run")
def test_a_refused_pipeline_is_not_detached(
        pipeline_factory, register_fixture_methods, subprocess_home):
    project = register_fixture_methods
    _committed_project(project)
    create_sample_csv(project, SAMPLE, num_rows=3)
    env = environ_with_home(subprocess_home)
    path = pipeline_factory(
        name="refused",
        nodes=[
            {"id": "selector_1", "type": "input_selector", "samples": [SAMPLE]},
            {"id": "missing_1", "method": "no_such_method", "module": "test_pipeline",
             "params": {}},
        ],
        links=[{"source": "selector_1", "target": "missing_1"}],
        samples=[],
    )
    before = _run_dirs(project)

    口 = Step(step_num=1, name="Run it in the terminal, then detached",
             purpose="The same document, the same switches, with and without "
                     "--detach")
    argv = ["run-pipeline", "--pipeline", str(path), "--project-root", str(project),
            "--cores", "1"]
    in_terminal = _wfc(project, env, *argv)
    detached = _wfc(project, env, *argv, "--detach")
    print(f"[detach] refused in the terminal:\n{in_terminal.stderr}")
    print(f"[detach] refused detached:\n{detached.stderr}")

    口 = Step(step_num=2, name="Both refuse alike and nothing starts",
             purpose="Exit 1 each, the same ERROR: lines, no pipeline id printed, "
                     "no run directory made")

    def errors(proc: subprocess.CompletedProcess) -> list[str]:
        return [line for line in (proc.stdout + proc.stderr).splitlines()
                if line.startswith("ERROR:")]

    assert in_terminal.returncode == 1, in_terminal.stdout + in_terminal.stderr
    assert detached.returncode == 1, detached.stdout + detached.stderr
    assert errors(in_terminal), in_terminal.stdout + in_terminal.stderr
    assert errors(detached) == errors(in_terminal)
    assert "Started pipeline" not in detached.stdout
    assert _run_dirs(project) == before
