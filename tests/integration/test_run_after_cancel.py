"""After a pipeline is cancelled, the next run in the same project starts.

Real Snakemake, real ``run-step``, steps in real containers, on Linux and on
Windows. ``wfc run-pipeline`` runs in its own process and is cancelled through
its record while a step runs, as ``wfc cancel`` and the canvas cancel it. The
engine keeps a lock in the project while it works, and a cancel stops the
engine without letting it give the lock back. A second ``wfc run-pipeline`` in
the same project must then start and complete: the engine must not refuse it
for a lock the cancelled pipeline left.
"""

from __future__ import annotations

import subprocess
import sys

import pytest
from axiom_annotations import Step, workflow

from tests.conftest import requires_docker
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
from wfc.execution.lifecycle import PIPELINE_CANCELLED
from wfc.execution.engine_ledger import Written, read_engine_entries, where_this_runs
from wfc.execution.recovery import (
    _engine_process_in,
    _recorded_engine_running,
    cancel_recorded_pipeline,
)
from wfc.orchestration import ENGINE_STATE_DIR_NAME, read_engine_locks
from wfc.persistence import PipelineRun, get_session

pytestmark = [pytest.mark.integration, requires_docker]

SAMPLE = "sample_a"


def _chain(pipeline_factory, name: str, duration_s: float, ticks: int):
    """Write selector -> heartbeat -> transform over one sample; return its path."""
    return pipeline_factory(
        name=name,
        nodes=[
            {"id": "selector_1", "type": "input_selector", "samples": [SAMPLE]},
            {"id": "heartbeat_1", "method": "heartbeat", "module": "test_pipeline",
             "params": {"duration_s": duration_s, "stdout_lines": ticks,
                        "stderr_every": 0}},
            {"id": "transform_1", "method": "transform", "module": "test_pipeline",
             "params": {"suffix": "_t"}},
        ],
        links=[{"source": "selector_1", "target": "heartbeat_1"},
               {"source": "heartbeat_1", "target": "transform_1"}],
        samples=[],
    )


def _run_pipeline_argv(pipeline_path, project) -> list[str]:
    """The ``wfc run-pipeline`` command line for one pipeline of *project*."""
    return [sys.executable, "-m", "wfc", "run-pipeline",
            "--pipeline", str(pipeline_path), "--project-root", str(project),
            "--cores", "1"]


def _engine_lock_entries(project) -> list[str]:
    """The names in the engine's lock folder of *project*; empty when there is none."""
    locks = project / ENGINE_STATE_DIR_NAME / "locks"
    return sorted(p.name for p in locks.iterdir()) if locks.is_dir() else []


@workflow(purpose="With the real engine, after a running pipeline is cancelled "
                  "through its record, a second wfc run-pipeline in the same "
                  "project starts, is not refused for the engine's lock, and "
                  "completes every step")
def test_a_run_after_a_cancelled_pipeline_starts_and_completes(
        pipeline_factory, register_fixture_methods, subprocess_home):
    project = register_fixture_methods
    # The owner processes below would start wfc's update check. The setting is
    # committed: a run refuses a tree with a changed tracked file.
    turn_update_check_off(project)
    subprocess.run(["git", "commit", "-q", "-m", "updates: check off", "--",
                    str(layout.marker_path(project))],
                   cwd=project, check=True, capture_output=True)
    register_test_method(project_dir=project, module_name="test_pipeline",
                         method_dir=FIXTURE_METHODS_DIR / "heartbeat",
                         method_name="heartbeat")
    create_sample_csv(project, SAMPLE, num_rows=3)
    env = environ_with_home(subprocess_home)

    口 = Step(step_num=1, name="Cancel a pipeline while a step runs",
             purpose="wfc run-pipeline in its own process, its first step "
                     "running for minutes; cancel through the record from this "
                     "process and wait for the owner to end")
    first_path = _chain(pipeline_factory, "cancelled_first", 600.0, 600)
    log = project / "run-pipeline.log"
    with log.open("w") as out:
        owner = subprocess.Popen(_run_pipeline_argv(first_path, project),
                                 cwd=project, env=env,
                                 stdout=out, stderr=subprocess.STDOUT)
    first: str | None = None
    ended = False
    try:
        first = _wait_for_running_step(owner, log)
        locked_while_running = _engine_lock_entries(project)
        locks = read_engine_locks(project)
        engine_seen = _engine_process_in(project)
        on_record = read_engine_entries(project)
        recorded_alive = _recorded_engine_running(on_record)
        print(f"[run-after-cancel] lock files read while the step ran: "
              f"{[(f.path.name, f.pipeline_id) for f in locks.files]}")
        print(f"[run-after-cancel] engine process seen while the step ran: "
              f"{engine_seen}")
        print(f"[run-after-cancel] engines on record while the step ran: "
              f"{[entry.to_json() for entry in on_record]}")
        print(f"[run-after-cancel] recorded engine read alive: {recorded_alive}")
        # What a release reads, against a real engine: the lock files name
        # the pipeline, the ledger holds its entry from here and reads its
        # engine alive, and the process table names the engine working here.
        assert locks.files and locks.all_attributed
        assert locks.pipelines == (first,)
        assert [entry.pipeline_id for entry in on_record] == [first]
        assert on_record[0].where.written(where_this_runs()) is Written.HERE
        assert recorded_alive == f"pipeline {first}"
        assert engine_seen is not None and "Snakemake process" in engine_seen
        cancel_recorded_pipeline(project, first)
        owner.wait(timeout=300)
        ended = True
    finally:
        if not ended:
            _stop_what_the_launch_started(owner, project, first)
    first_output = log.read_text(errors="replace")
    released = "Released a Snakemake lock"
    print(f"[run-after-cancel] engine lock while the step ran: {locked_while_running}")
    print(f"[run-after-cancel] engine lock after the cancelled owner ended: "
          f"{_engine_lock_entries(project)}")
    print(f"[run-after-cancel] cancelled run printed the released line: "
          f"{released in first_output}")
    print(f"[run-after-cancel] cancelled run's output:\n{first_output}")
    with get_session() as s:
        stored = s.get(PipelineRun, first)
        assert stored is not None and stored.status == PIPELINE_CANCELLED, first_output

    口 = Step(step_num=2, name="Run a second pipeline in the same project",
             purpose="The same chain with a step of one second; nothing is "
                     "done to the engine's lock by hand in between")
    second_path = _chain(pipeline_factory, "second_run", 1.0, 1)
    second = subprocess.run(_run_pipeline_argv(second_path, project),
                            cwd=project, env=env, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=900)
    second_output = second.stdout + second.stderr
    print(f"[run-after-cancel] second run exit code: {second.returncode}")
    print(f"[run-after-cancel] second run printed the released line: "
          f"{released in second_output}")
    print(f"[run-after-cancel] engine lock after the second run: "
          f"{_engine_lock_entries(project)}")
    print(f"[run-after-cancel] second run's output:\n{second_output}")

    口 = Step(step_num=3, name="The second run started and completed",
             purpose="Exit 0, no lock refusal from the engine, and both of its "
                     "steps completed")
    assert "LockException" not in second_output, second_output
    assert second.returncode == 0, second_output
    after = sorted((node, sample, status) for node, sample, status, _, p in _rows()
                   if p != first)
    assert after == [
        ("heartbeat_1", SAMPLE, "completed"),
        ("transform_1", SAMPLE, "completed"),
    ], second_output
