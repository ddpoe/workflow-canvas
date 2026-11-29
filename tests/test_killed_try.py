"""A killed `wfc try` no longer blocks the next try of its draft.

A try that is killed (not interrupted: its own ending never runs) leaves its
pipeline row and its draft step ``running``. The project is built through the
scenario harness and a folder is tried on the CLI; the killed state is then
written by the writers a try itself uses, ``record_draft_step`` for the
step's entry (running, naming a real process that has exited, this process,
or none) and the status helper for the row. The container launch is the
harness's stub rung.

Pins: the Docker image and readiness probes (the draft project's fakes).
Does not prove: a real kill of a real `wfc try` process.
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.conftest import ended_process
from tests.fixtures.draft_project import built_draft_project
from wfc import layout
from wfc.cli import cli_main
from wfc.execution.draft import (
    DEAD_DRAFT_RUN_MESSAGE,
    DRAFT_STEP_PROCESS_KEY,
    read_draft_run,
    record_draft_step,
)
from wfc.execution.pipeline_outcome import store_pipeline_outcome
from wfc.execution.pipeline_record import ProcessIdentity, process_identity
from wfc.execution.validation import check_pipeline

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_SCRIPT = '''\
import json, os
from pathlib import Path

data = json.loads(os.environ["WFC_INPUT_PATHS"])["data"][0]
Path(os.environ["WFC_RUN_DIR"], "result.csv").write_text(
    Path(data).read_text(encoding="utf-8"), encoding="utf-8")
'''


def _folder(parent: Path, env: str, name: str = "alone") -> Path:
    folder = parent / name
    folder.mkdir(parents=True, exist_ok=True)
    slot = "    type: .csv\n    required: true\n"
    (folder / "method.yaml").write_text(
        f"inputs:\n  data:\n{slot}outputs:\n  result:\n{slot}"
        f"executor: local\nenv: {env}\ngpus: false\n", encoding="utf-8")
    (folder / f"{name}.py").write_text(_SCRIPT, encoding="utf-8")
    return folder


@contextmanager
def _launch(tmp_project, scenario, monkeypatch):
    """The stub rung's container launch, for a step outside a scenario's own."""
    from tests.fixtures.fakes.engine import stub_method_process
    from tests.harness.drivers import STUB
    from tests.harness.observe import TargetRun

    project = SimpleNamespace(root=tmp_project, method_scripts={}, scenario=scenario)
    with stub_method_process(project, SimpleNamespace(method_name="alone"),
                             TargetRun(target=("up", "s1", "default")),
                             monkeypatch, STUB):
        yield


def _pipeline_rows() -> dict[str, dict]:
    from tests.harness.observe import _read_rows

    return {row["pipeline_id"]: row for row in _read_rows("PipelineRun")}


def _left_running(root, module: str, method: str, node_id: str, pipeline_id: str,
                  pipeline_name: str | None, entry: dict,
                  process: ProcessIdentity | None) -> None:
    """Write *entry* as a step of *pipeline_id* still running in *process*."""
    step = dict(entry, node_id=node_id, status="running", finished_at=None)
    step.pop(DRAFT_STEP_PROCESS_KEY, None)
    if process is not None:
        step[DRAFT_STEP_PROCESS_KEY] = process.to_json()
    record_draft_step(module, method, pipeline_id=pipeline_id,
                      pipeline_name=pipeline_name, step=step, root=root)
    assert store_pipeline_outcome(root, pipeline_id) == "running"


def _draft_document(tmp_path: Path, module: str) -> Path:
    """A pipeline file whose one method node runs the tried folder's draft."""
    path = tmp_path / "alone.json"
    path.write_text(json.dumps({
        "name": "alone", "samples": ["s1"],
        "nodes": [{"id": "sel", "type": "input_selector", "fan_mode": "out",
                   "samples": ["s1"]},
                  {"id": "alone", "type": "method", "module": module,
                   "method": "alone", "version": "draft", "params": {}}],
        "links": [{"source": "sel", "target": "alone", "target_slot": "data"}],
    }), encoding="utf-8")
    return path


def _stored(root, module: str) -> tuple[bytes, dict]:
    """The draft run's file as it is on disk, and the pipeline rows."""
    return (layout.draft_run_path(root, module, "alone").read_bytes(),
            _pipeline_rows())


@workflow(purpose="The D-474 case: a draft run left running by a wfc try whose "
                  "process is alive, or that recorded no process, still refuses "
                  "the next try and check-pipeline; once the recorded process "
                  "has exited check-pipeline passes writing nothing, the next "
                  "try runs, and nothing of the killed try is left running")
def test_a_killed_try_does_not_block_the_next_one(tmp_project, monkeypatch, capsys,
                                                  tmp_path, processes):
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-tried", scenario.env_name)
    argv = ["try", str(folder), "--module", module, "--sample", "s1"]
    document = _draft_document(tmp_path, module)
    capsys.readouterr()

    口 = Step(step_num=1, name="Try the folder",
             purpose="The draft has a draft run, in the try's own pipeline")
    with _launch(tmp_project, scenario, monkeypatch):
        assert cli_main(argv) == 0, capsys.readouterr().err
    first = read_draft_run(module, "alone", tmp_project)
    killed, name = first["pipeline_id"], first["pipeline_name"]
    entry = first["steps"]["alone"]["s1"]

    for label, process in [
            ("the process is alive", process_identity(os.getpid())),
            ("no process was recorded", None)]:
        口 = Step(step_num=2.1, name="Left running: still in progress",
                 purpose="The try's step is running and its process is alive, or "
                         "none was recorded: the next try and check-pipeline are "
                         "refused naming the running pipeline; nothing is written")
        _left_running(tmp_project, module, "alone", "alone", killed, name, entry, process)
        before = _stored(tmp_project, module)
        with _launch(tmp_project, scenario, monkeypatch):
            rc = cli_main(argv)
        err = capsys.readouterr().err
        assert rc == 1, label
        assert f"{module}.alone's draft run is still in progress in pipeline {name}" in err
        verdict = check_pipeline(document, tmp_project)
        assert [r["kind"] for r in verdict["draftRefusals"]] == ["draft_in_use"], label
        assert _stored(tmp_project, module) == before, label

    口 = Step(step_num=3, name="The try's process has exited",
             purpose="The same entry, naming a real process that was killed: "
                     "check-pipeline no longer refuses, and writes nothing")
    _left_running(tmp_project, module, "alone", "alone", killed, name, entry,
                  ended_process(processes))
    before = _stored(tmp_project, module)
    verdict = check_pipeline(document, tmp_project)
    assert verdict["draftRefusals"] == [] and verdict["valid"] is True, verdict
    assert _stored(tmp_project, module) == before
    assert before[1][killed]["status"] == "running"

    口 = Step(step_num=4, name="The next try runs",
             purpose="It replaces the killed try's draft run; no pipeline row and "
                     "no draft step is left running")
    with _launch(tmp_project, scenario, monkeypatch):
        assert cli_main(argv) == 0, capsys.readouterr().err
    later = read_draft_run(module, "alone", tmp_project)
    assert later["pipeline_id"] != killed
    assert later["steps"]["alone"]["s1"]["status"] == "completed"
    # A replaced try that recorded nothing keeps no row (the clearing's rule).
    assert killed not in _pipeline_rows()


@workflow(purpose="A dead draft run with running entries in two drafts' records: "
                  "the launch that replaces one draft's run ends the other "
                  "draft's entry as cancelled, saying its process ended, and the "
                  "dead pipeline's stored status reads cancelled")
def test_replacing_a_dead_run_cancels_its_steps_in_the_other_drafts(
        tmp_project, monkeypatch, capsys, processes):
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    sources = tmp_project.parent / f"{tmp_project.name}-tried"
    argv = ["try", str(_folder(sources, scenario.env_name)),
            "--module", module, "--sample", "s1"]
    beside = ["try", str(_folder(sources, scenario.env_name, "beside")),
              "--module", module, "--sample", "s1"]
    capsys.readouterr()

    # Two drafts, each tried once; then both entries are left running in the
    # first try's pipeline by a process that has exited.
    with _launch(tmp_project, scenario, monkeypatch):
        assert cli_main(argv) == 0, capsys.readouterr().err
        assert cli_main(beside) == 0, capsys.readouterr().err
    first = read_draft_run(module, "alone", tmp_project)
    dead_run, name = first["pipeline_id"], first["pipeline_name"]
    gone = ended_process(processes)
    beside_entry = read_draft_run(module, "beside", tmp_project)["steps"]["beside"]["s1"]
    _left_running(tmp_project, module, "alone", "alone", dead_run, name,
                  first["steps"]["alone"]["s1"], gone)
    _left_running(tmp_project, module, "beside", "beside", dead_run, name,
                  beside_entry, gone)

    with _launch(tmp_project, scenario, monkeypatch):
        assert cli_main(argv) == 0, capsys.readouterr().err

    assert read_draft_run(module, "alone", tmp_project)["pipeline_id"] != dead_run
    other = read_draft_run(module, "beside", tmp_project)
    assert other["pipeline_id"] == dead_run
    step = other["steps"]["beside"]["s1"]
    assert (step["status"], step["cancel_reason"]) == ("cancelled", "user")
    assert step["error_message"] == DEAD_DRAFT_RUN_MESSAGE
    assert step["finished_at"] is not None
    assert _pipeline_rows()[dead_run]["status"] == "cancelled"
