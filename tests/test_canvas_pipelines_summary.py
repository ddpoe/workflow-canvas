"""History's pipelines summary and the run payload's cancel reasons.

``GET /api/wfc/pipelines`` gives each pipeline its status, by Execution's
one pipeline status rule, and the number of runs its frozen document
expects; the canvas status route takes its terminal word from the same rule.
``GET /api/wfc/runs`` carries each cancelled run's reason and, for an upstream
failure, the failed run's method and sample beside its id.

The rows are produced by running scenarios on the harness's stub rung and
ending them through ``run_pipeline`` with a mocked engine, as in
``tests/test_pipeline_run_records.py``.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.conftest import mocked_snakemake
from tests.fixtures.fakes import bind_provider, stub_docker_image_inspect
from tests.fixtures.routes import canvas_client
from tests.harness import (
    Phase,
    Scenario,
    drive_target,
    exits,
    node,
    run_scenario,
    selector,
    wire,
)

SAMPLES = ["S1", "S2"]
A_S1 = ("a", "S1", "default")
A_S2 = ("a", "S2", "default")
STEP_MAP = {"a": "a", "b": "b", "c": "c"}

#: The scenario env's image is in the Docker daemon: run_pipeline's env
#: pre-flight finds it present. The engine is stubbed, so no container runs.
_IMAGE_PRESENT = lambda ref: ref  # noqa: E731


def _scenario(pid: str, *, fail: bool, fail_all: bool = False) -> Scenario:
    """sel -> a -> b, and sel -> c beside them, over two samples.

    ``fail`` fails a on S1; ``fail_all`` fails a on both samples.
    """
    behaviors = ({"S1": exits(1), "S2": exits(1)} if fail_all
                 else {"S1": exits(1)} if fail else {})
    return Scenario(
        nodes=[selector(),
               node("a", inputs=[wire("sel")], behavior_by_sample=behaviors),
               node("b", inputs=[wire("a")]),
               node("c", inputs=[wire("sel")])],
        samples=list(SAMPLES), pipeline_id=pid,
    )


def _end_pipeline(project, pid: str, monkeypatch, *, exit_code: int,
                  cancelled: bool = False) -> None:
    """End the pipeline through ``run_pipeline`` with a mocked engine."""
    from wfc.execution import run_pipeline

    gen_patch, popen_patch = mocked_snakemake(exit_code)
    stub_docker_image_inspect(monkeypatch, _IMAGE_PRESENT)
    kwargs = {"is_cancelled": (lambda: True)} if cancelled else {}
    with gen_patch, popen_patch:
        try:
            run_pipeline(pipeline_path=str(project.pipeline_json),
                         project_root=str(project.root),
                         pipeline_id=pid, **kwargs)
        except RuntimeError:
            assert exit_code != 0


def _get(root: Path, monkeypatch, path: str):
    """GET ``path`` from a canvas served on ``root``."""
    bind_provider(monkeypatch, None)
    with canvas_client(root, monkeypatch) as client:
        resp = client.get(path)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _two_pipelines(root: Path, monkeypatch):
    """A failed pipeline with a frozen document, and a stopped one without.

    ``p-failed`` fails S1's A while S2's A is in flight, so b is cancelled
    upstream_failed and the never-scheduled c not_run. ``p-stopped`` is one
    step claimed under another pipeline id, with no frozen document, then
    stopped by the user.
    """
    from wfc.execution.lifecycle import cancel_pipeline

    obs = run_scenario(_scenario("p-failed", fail=True), root=root,
                       monkeypatch=monkeypatch, interrupted=A_S2,
                       pipeline_end=False)
    _end_pipeline(obs.project, "p-failed", monkeypatch, exit_code=1)
    stopped = dataclasses.replace(obs.project, pipeline_id="p-stopped")
    drive_target(stopped, ("c", "S1", "default"), monkeypatch=monkeypatch,
                 through=Phase.CLAIM)
    cancel_pipeline("p-stopped", str(root))
    return obs


@workflow(purpose="The pipelines summary gives each pipeline its status by "
                  "the pipeline status rule and the runs its frozen document "
                  "expects, null for a pipeline with no frozen document, and "
                  "the document's node order")
def test_the_pipelines_summary_gives_each_pipeline_its_status_and_expected_count(
    git_project, monkeypatch,
):
    口 = Step(step_num=1, name="Leave a failed and a stopped pipeline",
             purpose="Rows production wrote, under two pipeline ids")
    _two_pipelines(git_project, monkeypatch)

    口 = Step(step_num=2, name="Read the summary",
             purpose="One entry per pipeline")
    summaries = {s["pipelineId"]: s for s in
                 _get(git_project, monkeypatch, "/api/wfc/pipelines")}
    # The name and start are the stored row's, as the launch wrote them; the
    # start names its zone (UTC), so a browser reads the moment it was stored.
    from datetime import UTC, datetime

    from wfc.execution.pipeline_list import pipeline_rows
    rows = pipeline_rows()
    for pid, summary in summaries.items():
        started = rows[pid].started_at
        answered = datetime.fromisoformat(summary.pop("startedAt"))
        assert answered.utcoffset() is not None
        assert answered == started.replace(tzinfo=UTC)
        assert summary.pop("name") == rows[pid].name
    # Neither pipeline ran in draft mode: no drafts, no draft steps.
    recorded_only = {"draftMode": False,
                     "drafts": [], "draftStepCount": 0, "draftSteps": [],
                     "cleared": None}
    assert summaries["p-failed"] == {
        "pipelineId": "p-failed", "status": "failed", "expected": 6, "done": 0,
        "nodeOrder": ["a", "b", "c"], **recorded_only,
    }
    assert summaries["p-stopped"] == {
        "pipelineId": "p-stopped", "status": "cancelled", "expected": None, "done": 0,
        "nodeOrder": None, **recorded_only,
    }


@pytest.mark.parametrize("ending", ["success", "failure", "user_cancel",
                                    "failure_beside_success"])
@workflow(purpose="A finished pipeline's status reads the same from the canvas "
                  "status route and from History's pipelines summary, whatever "
                  "way it ended, including a node that failed on every sample "
                  "beside a branch that succeeded (mixed, which a ranking "
                  "where one failed node fails the pipeline would read failed)")
def test_a_finished_pipeline_reads_the_same_on_the_canvas_and_in_history(
    git_project, monkeypatch, ending,
):
    from wfc.canvas.run_state import CANVAS_OVERALL_STATUS, aggregate_pipeline_status
    from wfc.execution.lifecycle import cancel_pipeline

    pid = f"p-{ending}"
    interrupted = {"failure": A_S2, "user_cancel": A_S1}.get(ending)
    obs = run_scenario(_scenario(pid, fail=ending == "failure",
                                 fail_all=ending == "failure_beside_success"),
                       root=git_project, monkeypatch=monkeypatch,
                       interrupted=interrupted, pipeline_end=False)
    if ending == "user_cancel":
        cancel_pipeline(pid, str(git_project))
    _end_pipeline(obs.project, pid, monkeypatch,
                  exit_code=0 if ending == "success" else 1,
                  cancelled=ending == "user_cancel")

    summary = next(s for s in _get(git_project, monkeypatch, "/api/wfc/pipelines")
                   if s["pipelineId"] == pid)
    canvas = aggregate_pipeline_status(
        pid, STEP_MAP, thread_alive=False,
        error=None if ending == "success" else "engine failed", log_dir=None,
        cancel_requested=ending == "user_cancel")
    assert summary["status"] == {"success": "succeeded", "failure": "failed",
                                 "user_cancel": "cancelled",
                                 "failure_beside_success": "mixed"}[ending]
    assert CANVAS_OVERALL_STATUS[summary["status"]] == canvas.overall_status


@workflow(purpose="A node with a completed and a cancelled sample reads "
                  "cancelled on the status route, with the reason its "
                  "cancelled row records and no cache-hit mark though its "
                  "completed sample was a cache hit; the pipeline's overall "
                  "status is still the one History gives, worked out from "
                  "every row")
def test_a_node_with_a_completed_and_a_cancelled_sample_reads_cancelled(
    git_project, monkeypatch,
):
    from tests.fixtures.fakes import seed_active_job
    from tests.harness import completed, observe_after_pipeline
    from wfc.canvas.run_state import CANVAS_OVERALL_STATUS
    from wfc.execution.lifecycle import cancel_pipeline

    pid = "p-stopped-midway"
    口 = Step(step_num=1, name="Stop the pipeline with a on its second sample",
             purpose="a's S1 is a cache hit on a run seeded ahead; the stop "
                     "catches a's S2 in flight; b and c never start")
    scn = dataclasses.replace(_scenario(pid, fail=False),
                              prior_runs=[completed("a", sample="S1")])
    obs = run_scenario(scn, root=git_project, monkeypatch=monkeypatch,
                       interrupted=A_S2, pipeline_end=False)
    cancel_pipeline(pid, str(git_project))
    _end_pipeline(obs.project, pid, monkeypatch, exit_code=1, cancelled=True)
    a_rows = {(r["sample"], r["status"], r["cache_source_run_id"] is not None)
              for r in observe_after_pipeline(obs).rows_for_node("a")
              if r["id"] > obs.baseline_run_id}
    assert {(s, st) for s, st, _ in a_rows} == {("S1", "completed"),
                                                ("S2", "cancelled")}
    assert ("S1", "completed", True) in a_rows, "the premise: S1 was a cache hit"

    口 = Step(step_num=2, name="Read the status route and History",
             purpose="The job record carries the step map a submission stores")
    summary = next(s for s in _get(git_project, monkeypatch, "/api/wfc/pipelines")
                   if s["pipelineId"] == pid)
    client = canvas_client(git_project, monkeypatch)
    seed_active_job(pid, alive=False, step_map=dict(STEP_MAP))
    resp = client.get(f"/api/workflow/status/{pid}")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    口 = Step(step_num=3, name="The node reads cancelled, stopped by the user",
             purpose="Its completed sample does not make it read completed, "
                     "and the cache-hit mark belongs to a completed node only")
    a = body["node_states"]["a"]
    assert (a["status"], a["cancel_reason"]) == ("cancelled", "user")
    assert not a.get("cache_hit") and not a.get("original_run_id")
    assert a["tally"]["completed"] >= 1 and a["tally"]["cancelled"] == 1

    口 = Step(step_num=4, name="The pipeline reads as History reads it",
             purpose="The overall status comes from every row's status and "
                     "reason, not from the nodes' one word")
    assert summary["status"] == "mixed"
    assert body["overall_status"] == CANVAS_OVERALL_STATUS[summary["status"]]


@workflow(purpose="The status route names, for each node, its newest run that "
                  "started: a node with a completed and a cancelled sample "
                  "gets one, and a node whose rows were all cancelled before "
                  "they started gets none")
def test_the_status_route_names_each_nodes_newest_started_run(
    git_project, monkeypatch,
):
    from sqlmodel import select

    from tests.fixtures.fakes import seed_active_job
    from tests.harness import completed
    from wfc.execution.lifecycle import cancel_pipeline
    from wfc.persistence import Run, get_session

    pid = "p-stopped-with-a-started-run"
    口 = Step(step_num=1, name="Stop the pipeline with a on its second sample",
             purpose="a's S1 completed and its S2 is stopped in flight; b "
                     "never starts, so the pipeline's end writes its rows")
    scn = dataclasses.replace(_scenario(pid, fail=False),
                              prior_runs=[completed("a", sample="S1")])
    obs = run_scenario(scn, root=git_project, monkeypatch=monkeypatch,
                       interrupted=A_S2, pipeline_end=False)
    cancel_pipeline(pid, str(git_project))
    _end_pipeline(obs.project, pid, monkeypatch, exit_code=1, cancelled=True)
    with get_session() as s:
        rows = s.exec(select(Run).where(Run.pipeline_id == pid)).all()
    by_node: dict[str, list[Run]] = {}
    for r in rows:
        by_node.setdefault(r.node_id, []).append(r)
    assert {r.status for r in by_node["a"]} == {"completed", "cancelled"}
    assert by_node["b"] and all(
        r.status == "cancelled" and r.started_at is None for r in by_node["b"]
    ), "the premise: b's rows were cancelled before they started"

    口 = Step(step_num=2, name="Read the status route",
             purpose="The job record carries the step map a submission stores")
    client = canvas_client(git_project, monkeypatch)
    seed_active_job(pid, alive=False, step_map=dict(STEP_MAP))
    resp = client.get(f"/api/workflow/status/{pid}")
    assert resp.status_code == 200, resp.text
    states = resp.json()["node_states"]

    口 = Step(step_num=3, name="a names its newest started run, b names none",
             purpose="Both nodes read cancelled; only a has a run with output")
    started = [r for r in by_node["a"]
               if r.started_at is not None and r.cache_source_run_id is None]
    newest = max(started, key=lambda r: r.started_at)
    assert states["a"]["status"] == "cancelled"
    assert states["a"]["newest_started_run_id"] == str(newest.id)
    assert states["b"]["status"] == "cancelled"
    assert states["b"]["newest_started_run_id"] is None


def _status_states(root: Path, monkeypatch, pid: str) -> dict:
    """The status route's node states for ``pid``, its job record seeded."""
    from tests.fixtures.fakes import seed_active_job

    client = canvas_client(root, monkeypatch)
    seed_active_job(pid, alive=False, step_map=dict(STEP_MAP))
    resp = client.get(f"/api/workflow/status/{pid}")
    assert resp.status_code == 200, resp.text
    return resp.json()["node_states"]


def _rows_by_node(pid: str) -> dict:
    """The pipeline's run rows, by node id."""
    from sqlmodel import select

    from wfc.persistence import Run, get_session

    with get_session() as s:
        rows = s.exec(select(Run).where(Run.pipeline_id == pid)).all()
    by_node: dict[str, list] = {}
    for r in rows:
        by_node.setdefault(r.node_id, []).append(r)
    return by_node


@workflow(purpose="A pipeline run again: a node whose one row reused a run and "
                  "whose other was cancelled before it ran names no newest "
                  "started run, since the reuse ran nothing; a node every one "
                  "of whose rows reused a run reads completed with the "
                  "cache-hit mark")
def test_a_reused_row_is_not_a_started_run_and_an_all_reused_node_is_marked(
    git_project, monkeypatch,
):
    口 = Step(step_num=1, name="Run the pipeline twice",
             purpose="a fails on S1 both times; the second time a's S2, b's "
                     "S2 and both of c's samples reuse the first time's runs, "
                     "and b's S1 is cancelled by a's failure before it starts")
    run_scenario(_scenario("p-first", fail=True), root=git_project,
                 monkeypatch=monkeypatch)
    run_scenario(_scenario("p-again", fail=True), root=git_project,
                 monkeypatch=monkeypatch)
    rows = _rows_by_node("p-again")
    b_rows = {(r.sample, r.status, r.cache_source_run_id is not None,
               r.started_at is not None) for r in rows["b"]}
    assert b_rows == {("S2", "completed", True, True),
                      ("S1", "cancelled", False, False)}, "the premise"
    assert all(r.cache_source_run_id is not None for r in rows["c"]), "the premise"

    口 = Step(step_num=2, name="Read the status route",
             purpose="The job record carries the step map a submission stores")
    states = _status_states(git_project, monkeypatch, "p-again")

    口 = Step(step_num=3, name="b names no started run; c is a cache hit",
             purpose="b reads cancelled and the page then says the node did "
                     "not run; c reads completed with the mark")
    assert states["b"]["status"] == "cancelled"
    assert states["b"]["newest_started_run_id"] is None
    assert not states["b"].get("cache_hit")
    assert states["c"]["status"] == "completed"
    assert states["c"]["cache_hit"] is True
    assert states["c"]["original_run_id"] in {
        str(r.cache_source_run_id) for r in rows["c"]}


@workflow(purpose="A completed node one of whose samples reused a run and one "
                  "ran carries no cache-hit mark, and names the row that ran "
                  "as its newest started run")
def test_a_completed_node_one_of_whose_samples_ran_is_not_marked_a_cache_hit(
    git_project, monkeypatch,
):
    pid = "p-half-reused"
    口 = Step(step_num=1, name="Run the pipeline over S1, then over both samples",
             purpose="The first pipeline runs a on S1 alone; the second "
                     "reuses that run for S1 and runs a on S2")
    run_scenario(dataclasses.replace(_scenario("p-half-reused-first", fail=False),
                                     samples=["S1"]),
                 root=git_project, monkeypatch=monkeypatch)
    run_scenario(_scenario(pid, fail=False), root=git_project, monkeypatch=monkeypatch)
    # Every row of a the route reads: the reuse and the run that ran.
    a_rows = _rows_by_node(pid)["a"]
    [ran] = [r for r in a_rows if r.cache_source_run_id is None]
    assert sorted((r.sample, r.status, r.cache_source_run_id is not None)
                  for r in a_rows) == [("S1", "completed", True),
                                       ("S2", "completed", False)], "the premise"

    口 = Step(step_num=2, name="Read the status route",
             purpose="The job record carries the step map a submission stores")
    states = _status_states(git_project, monkeypatch, pid)

    口 = Step(step_num=3, name="a reads completed, unmarked, naming the run that ran",
             purpose="The mark means nothing ran for the node; its Output "
                     "tab shows the log of the sample that ran")
    a = states["a"]
    assert a["status"] == "completed"
    assert not a.get("cache_hit")
    assert a.get("original_run_id") is None and a.get("cache_key") is None
    assert a["newest_started_run_id"] == str(ran.id)


@workflow(purpose="A pipeline that ended with fewer rows than its frozen "
                  "document expects (one recorded before every run got a row) "
                  "counts no pending runs and takes its status from its rows "
                  "while it has no pipeline record; with a record its missing "
                  "runs count as pending and it reads running")
def test_pending_runs_count_only_for_a_pipeline_with_a_record(git_project, monkeypatch):
    from wfc.execution.pipeline_record import ENTRY_POINT_CLI, write_pipeline_record

    pid = "p-missing-rows"
    口 = Step(step_num=1, name="Leave an ended pipeline missing a row",
             purpose="a fails on S1, so b on S1 never runs; the run stops "
                     "before the pipeline-end walk, as a pipeline from before "
                     "every expected run got a row did")
    run_scenario(_scenario(pid, fail=True), root=git_project,
                 monkeypatch=monkeypatch, pipeline_end=False)
    from wfc.persistence import Run, get_session
    from sqlmodel import select
    with get_session() as s:
        rows = s.exec(select(Run).where(Run.pipeline_id == pid)).all()
    assert len(rows) == 5 and all(r.status != "running" for r in rows), (
        "the premise: five ended rows of six expected")

    口 = Step(step_num=2, name="Without a record: no pending runs",
             purpose="The status comes from the rows alone: a failure beside "
                     "completed runs reads mixed")
    summary = next(s for s in _get(git_project, monkeypatch, "/api/wfc/pipelines")
                   if s["pipelineId"] == pid)
    assert (summary["status"], summary["expected"]) == ("mixed", 6)

    口 = Step(step_num=3, name="With a record: the missing run is pending",
             purpose="The server's start stores every pipeline's status again, "
                     "the record read then; the pipeline reads running")
    write_pipeline_record(git_project, pid, ENTRY_POINT_CLI)
    summary = next(s for s in _get(git_project, monkeypatch, "/api/wfc/pipelines")
                   if s["pipelineId"] == pid)
    assert (summary["status"], summary["expected"]) == ("running", 6)


@workflow(purpose="The runs payload carries each cancelled run's reason, its "
                  "node, and for an upstream failure the failed run's id, "
                  "method and sample")
def test_the_runs_payload_says_why_each_run_was_cancelled(git_project, monkeypatch):
    obs = _two_pipelines(git_project, monkeypatch)
    a_s1 = str(obs.runs[A_S1].run_id)

    runs = _get(git_project, monkeypatch, "/api/wfc/runs")
    by_key = {(r["pipelineId"], r["nodeId"], r["dataSource"]): r for r in runs}

    upstream = by_key[("p-failed", "b", "S1")]
    assert (upstream["status"], upstream["cancelReason"]) == ("cancelled",
                                                              "upstream_failed")
    assert (upstream["cancelledDueToRunId"], upstream["cancelledDueToMethod"],
            upstream["cancelledDueToSample"]) == (a_s1, "a", "S1")

    not_run = by_key[("p-failed", "c", "S2")]
    assert not_run["cancelReason"] == "not_run"
    assert (not_run["cancelledDueToRunId"], not_run["cancelledDueToMethod"],
            not_run["cancelledDueToSample"]) == (None, None, None)

    stopped = by_key[("p-stopped", "c", "S1")]
    assert stopped["cancelReason"] == "user"

    failed = by_key[("p-failed", "a", "S1")]
    assert failed["cancelReason"] is None
