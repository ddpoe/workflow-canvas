"""A pipeline cancelled on Linux, with the real engine, is recorded as cancelled.

``wfc run-pipeline`` runs in its own process (the pipeline's owner): real
Snakemake, real ``run-step``, a step in a real container. The chain is
input_selector -> heartbeat -> transform over one sample; the heartbeat step
runs for minutes, so when the test cancels, one target is running and one has
not started. The cancel comes from this process, through the pipeline's
record, as ``wfc cancel`` and the canvas send it.

On Linux the engine is terminated, which lets it run the generated
Snakefile's failure handler (``wfc fail_pipeline``) while the cancel is
writing its rows. The test asserts what is recorded, not which write came
first. On Windows the engine's tree is killed outright and no handler runs,
so there is nothing to witness there.
"""

from __future__ import annotations

import subprocess
import sys
import time

import pytest
from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.conftest import requires_docker
from tests.integration.conftest import environ_with_home, turn_update_check_off
from tests.fixtures.conftest import (
    FIXTURE_METHODS_DIR,
    create_sample_csv,
    register_test_method,
)
from wfc import layout
from wfc.environments import container_labels, stop_containers
from wfc.execution import read_pipeline_record
from wfc.execution.lifecycle import PIPELINE_CANCELLED
from wfc.execution.pipeline_record import process_identity
from wfc.execution.recovery import cancel_recorded_pipeline, kill_process_tree
from wfc.persistence import CANCEL_REASON_USER, PipelineRun, Run, get_session

pytestmark = [
    pytest.mark.integration,
    requires_docker,
    pytest.mark.skipif(
        not sys.platform.startswith("linux"),
        reason="Linux only: a cancel terminates the engine there, so its failure "
               "handler runs; the Windows cancel kills the engine's tree "
               "outright and no handler runs"),
]

SAMPLE = "sample_a"


def _rows() -> list[tuple[str, str, str, str | None, str]]:
    """Every run row as (node, sample, status, cancel reason, pipeline id), by id."""
    with get_session() as s:
        return [(r.node_id, r.sample, r.status, r.cancel_reason, r.pipeline_id)
                for r in s.exec(select(Run).order_by(Run.id)).all()]


def _wait_for_running_step(owner: subprocess.Popen, log, timeout_s: float = 600.0) -> str:
    """Wait until a step's row is running and the record names the engine.

    Returns:
        The pipeline's id.
    """
    project = log.parent
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        assert owner.poll() is None, (
            f"wfc run-pipeline ended before a step was running "
            f"(exit {owner.returncode}):\n{log.read_text(errors='replace')}")
        running = [r for r in _rows() if r[2] == "running"]
        if running:
            pid = running[0][4]
            record = read_pipeline_record(project, pid)
            if record is not None and record.engine is not None:
                return pid
        time.sleep(0.5)
    raise AssertionError(
        f"no step was running after {timeout_s:.0f}s:\n"
        f"{log.read_text(errors='replace')}")


def _stop_what_the_launch_started(owner: subprocess.Popen, project,
                                  pipeline_id: str | None) -> None:
    """Clean up after a test that did not see the owner end.

    The owner's process tree (the engine and its steps) is killed, then the
    containers are stopped by label, as a cancel stops them: a step's
    container outlives the processes that started it.

    Args:
        owner: The ``wfc run-pipeline`` process.
        project: The project root.
        pipeline_id: The pipeline, or None when the test never learned it;
            every container of this test's project is stopped then.
    """
    if owner.poll() is None:
        kill_process_tree(process_identity(owner.pid))
    if owner.poll() is None:
        owner.kill()
    owner.wait(timeout=30)
    stopped = stop_containers(container_labels(project, pipeline_id=pipeline_id))
    if stopped.error is not None:
        print(f"[linux-cancel] cleanup: {stopped.error}")


@workflow(purpose="With the real engine on Linux, a running pipeline cancelled "
                  "through its record from another process leaves every target "
                  "that had not completed cancelled for the user's reason, no "
                  "row failed, and the stored pipeline status cancelled")
def test_a_cancelled_pipeline_is_recorded_as_cancelled_not_failed(
        pipeline_factory, register_fixture_methods, subprocess_home):
    project = register_fixture_methods
    # The owner process below would start wfc's update check. The setting is
    # committed: a run refuses a tree with a changed tracked file.
    turn_update_check_off(project)
    subprocess.run(["git", "commit", "-q", "-m", "updates: check off", "--",
                    str(layout.marker_path(project))],
                   cwd=project, check=True, capture_output=True)

    口 = Step(step_num=1, name="Launch a pipeline whose first step runs for minutes",
             purpose="wfc run-pipeline in its own process; wait until the "
                     "heartbeat step's row is running and the engine is recorded")
    register_test_method(project_dir=project, module_name="test_pipeline",
                         method_dir=FIXTURE_METHODS_DIR / "heartbeat",
                         method_name="heartbeat")
    create_sample_csv(project, SAMPLE, num_rows=3)
    pipeline_path = pipeline_factory(
        name="linux_cancel",
        nodes=[
            {"id": "selector_1", "type": "input_selector", "samples": [SAMPLE]},
            {"id": "heartbeat_1", "method": "heartbeat", "module": "test_pipeline",
             "params": {"duration_s": 600.0, "stdout_lines": 600, "stderr_every": 0}},
            {"id": "transform_1", "method": "transform", "module": "test_pipeline",
             "params": {"suffix": "_t"}},
        ],
        links=[{"source": "selector_1", "target": "heartbeat_1"},
               {"source": "heartbeat_1", "target": "transform_1"}],
        samples=[],
    )
    log = project / "run-pipeline.log"
    with log.open("w") as out:
        owner = subprocess.Popen(
            [sys.executable, "-m", "wfc", "run-pipeline",
             "--pipeline", str(pipeline_path), "--project-root", str(project),
             "--cores", "1"],
            cwd=project, env=environ_with_home(subprocess_home),
            stdout=out, stderr=subprocess.STDOUT)
    pid: str | None = None
    ended = False
    try:
        pid = _wait_for_running_step(owner, log)

        口 = Step(step_num=2, name="Cancel through the pipeline's record",
                 purpose="From this process, not the owner's; then wait for the "
                         "owner to end")
        outcome = cancel_recorded_pipeline(project, pid)
        exit_code = owner.wait(timeout=300)
        ended = True
    finally:
        if not ended:
            _stop_what_the_launch_started(owner, project, pid)
    output = log.read_text(errors="replace")
    print(f"[linux-cancel] engine_killed={outcome.engine_killed} "
          f"owner_alive={outcome.owner_alive} runs_cancelled={outcome.runs_cancelled}")
    print(f"[linux-cancel] wfc run-pipeline exit code: {exit_code}")
    print(f"[linux-cancel] archive pass ran: "
          f"{'Archiving pipeline outputs' in output}")
    print(f"[linux-cancel] run-pipeline output:\n{output}")

    口 = Step(step_num=3, name="Every unfinished target is cancelled for the user",
             purpose="Both targets have one row, cancelled with the user's "
                     "reason; none is failed; the stored status is cancelled")
    rows = [(node, sample, status, reason) for node, sample, status, reason, p in _rows()
            if p == pid]
    assert outcome.engine_killed, output
    assert sorted(rows) == [
        ("heartbeat_1", SAMPLE, "cancelled", CANCEL_REASON_USER),
        ("transform_1", SAMPLE, "cancelled", CANCEL_REASON_USER),
    ], output
    with get_session() as s:
        stored = s.get(PipelineRun, pid)
        assert stored is not None and stored.status == PIPELINE_CANCELLED, output
    assert read_pipeline_record(project, pid) is None
