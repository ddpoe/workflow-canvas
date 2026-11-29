"""Run detail: one run's status, metrics, outputs, error, logs and stderr tail.

Execution's ``run_detail`` is what ``wfc show-run`` prints (catalog case 12,
its Execution half): a recorded run is read from its row and its run
archive's logs, a draft string through the draft-run store, in one shape.

Declared fixture deviations: one run-folder output file is deleted from
disk, the way a hand-cleaned run folder leaves it. Projects and runs are
built by the harness through production registration and production
``run_step``; the method process is the stub rung's; outputs are stored by
Storage's archive pass.
"""
from __future__ import annotations

import json

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.fakes.docker import stub_docker_image_content, stub_docker_image_inspect
from tests.harness import Scenario, exits, node, run_scenario, selector, wire
from tests.harness.project import STUB_DIGEST
from tests.harness.scenario import SELECTOR_ID
from wfc import layout
from wfc.execution import RunDetailError, run_detail
from wfc.execution.draft import spell_draft_ref

_LINES = [f"stderr line {i}" for i in range(60)]


def _images(monkeypatch) -> None:
    stub_docker_image_inspect(monkeypatch, f"sha256:{STUB_DIGEST}")
    stub_docker_image_content(monkeypatch)


def _failing(**kwargs) -> Scenario:
    return Scenario(
        nodes=[selector(),
               node("a", inputs=[wire(SELECTOR_ID)],
                    behavior=exits(1, stderr="\n".join(_LINES) + "\n"))],
        samples=["s1"], **kwargs)


@workflow(purpose="Case 12, Execution half: a recorded run whose method failed "
                  "reads back as failed with its error, the paths of its two "
                  "logs in its run archive and the last 40 lines of its stderr; "
                  "the detail is plain JSON")
def test_a_failed_run_reads_back_with_its_error_and_its_stderr_tail(tmp_project,
                                                                    monkeypatch):
    _images(monkeypatch)

    口 = Step(step_num=1, name="Run a method that fails, writing 60 stderr lines",
             purpose="A recorded failed run with a stderr log")
    obs = run_scenario(_failing(), root=tmp_project, monkeypatch=monkeypatch)
    run_id = obs.runs[("a", "s1", "default")].run_id

    口 = Step(step_num=2, name="Read its detail",
             purpose="Status, error, log paths and the stderr tail from the row "
                     "and the run archive")
    detail = run_detail(run_id, tmp_project)
    assert (detail.run, detail.draft, detail.status) == (str(run_id), False, "failed")
    assert detail.error
    assert detail.sample == "s1" and detail.node_id == "a"
    assert detail.stderr_log == layout.run_log_path(tmp_project, run_id, "stderr")
    assert detail.stdout_log == layout.run_archive_dir(tmp_project, run_id) / "stdout.log"
    assert detail.stderr_tail == tuple(_LINES[-40:])

    口 = Step(step_num=3, name="The detail is plain JSON",
             purpose="What --json prints round-trips")
    assert json.loads(json.dumps(detail.as_dict()))["stderr_tail"] == _LINES[-40:]


@workflow(purpose="Case 12, Execution half: a draft string resolves through the "
                  "draft-run store to the same shape: the draft step's status, "
                  "error, its logs in its results folder and its stderr tail")
def test_a_failed_draft_step_reads_back_by_its_draft_string(tmp_project, monkeypatch):
    _images(monkeypatch)

    口 = Step(step_num=1, name="Run the method as a draft that fails",
             purpose="A draft step with an error and a stderr log, no run row")
    scenario = _failing(pipeline_id="pipe-d", name="pipe_d", drafts=("a",))
    run_scenario(scenario, root=tmp_project, monkeypatch=monkeypatch)
    spec = scenario.node_by_id("a")
    ref = spell_draft_ref(spec.module, spec.method_name, "a", "s1")

    口 = Step(step_num=2, name="Read it by its draft string",
             purpose="The store's entry and the results folder's logs")
    detail = run_detail(ref, tmp_project)
    folder = layout.draft_result_dir(tmp_project, spec.module, spec.method_name, "a", "s1")
    assert (detail.run, detail.draft, detail.status) == (ref, True, "failed")
    assert detail.error and detail.traceback is None
    assert detail.stderr_log == folder / "stderr.log"
    assert detail.stderr_tail[-1] == _LINES[-1] and len(detail.stderr_tail) == 40


@workflow(purpose="An output with no local file to point at carries no path: a "
                  "stored directory output (no checkout is built to have one) "
                  "and an output whose run-folder file is gone. show-run prints "
                  "a dash for each and one hint naming wfc export --path")
def test_an_output_with_no_local_file_has_no_path_and_a_hint(tmp_project, monkeypatch):
    from pathlib import Path

    from tests.fixtures.routes import completed_run
    from tests.harness.scenario import Behavior
    from wfc.cli_render import show_run_lines
    from wfc.storage import archive_outputs, output_records

    口 = Step(step_num=1, name="A stored run with a directory and a file output",
             purpose="Both are local in the cache; only the file has a path to read")
    stored = completed_run(
        tmp_project, monkeypatch=monkeypatch, method="treemeth", sample="s1",
        outputs={"tree": "directory", "table": ".csv"},
        output_files={"tree": "tree", "table": "table.csv"},
        behavior=Behavior(outputs={"tree": {"a.txt": "a", "b.txt": "b"},
                                   "table": "x\n1\n"})).run_id
    archive_outputs(tmp_project, run_id=stored)
    tree_hash = next(r.content_hash for r in output_records(stored, project_dir=tmp_project)
                     if r.slot == "tree")
    detail = run_detail(stored, tmp_project)
    by_slot = {o.slot: o for o in detail.outputs}
    assert (by_slot["tree"].state, by_slot["tree"].path) == ("local", None)
    assert by_slot["table"].state == "local" and Path(by_slot["table"].path).is_file()
    assert not layout.checkout_dir(tmp_project, tree_hash).exists()
    lines = show_run_lines(detail)
    assert any(line.split() == ["tree", "local", "-"] for line in lines)
    assert (f"No local file for: tree; `wfc export --run {stored} --slot tree --path` "
            f"gives its path.") in lines

    口 = Step(step_num=2, name="A run whose run-folder file is gone",
             purpose="Not stored and no longer in the run folder: missing, no path")
    lost = completed_run(
        tmp_project, monkeypatch=monkeypatch, method="lostmeth", sample="s1",
        outputs={"left": ".csv", "right": ".csv"},
        output_files={"left": "left.csv", "right": "right.csv"}).run_id
    recorded = {r.slot: Path(r.artifact_path)
                for r in output_records(lost, project_dir=tmp_project)}
    gone = recorded["right"] if recorded["right"].is_absolute() \
        else tmp_project / recorded["right"]
    gone.chmod(0o666)  # collect leaves a run's outputs read-only
    gone.unlink()
    detail = run_detail(lost, tmp_project)
    by_slot = {o.slot: o for o in detail.outputs}
    assert (by_slot["right"].state, by_slot["right"].path) == ("missing", None)
    assert Path(by_slot["left"].path).is_file()
    assert detail.as_dict()["outputs"][1] == {"slot": "right", "path": None,
                                              "state": "missing"}
    lines = show_run_lines(detail)
    assert (f"No local file for: right; `wfc export --run {lost} --slot right --path` "
            f"gives its path.") in lines
    assert sum(line.startswith("No local file for") for line in lines) == 1


def test_an_id_or_string_naming_no_run_is_refused(tmp_project):
    """An unknown id, a non-number and a draft string with no draft each say why."""
    with pytest.raises(RunDetailError, match="Run 999 not found"):
        run_detail(999, tmp_project)
    with pytest.raises(RunDetailError, match="not a run id or a draft string"):
        run_detail("abc", tmp_project)
    with pytest.raises(RunDetailError, match="has no draft"):
        run_detail("draft:m.x/x@s1", tmp_project)
