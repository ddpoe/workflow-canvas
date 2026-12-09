"""The list filters on ``GET /api/wfc/runs``, ``GET /api/wfc/pipelines`` and ``wfc pipelines``.

Both routes take ``status``, ``pipeline``, ``method``, ``sample`` and
``limit``; with none they answer as before. ``wfc pipelines`` reads the same
Execution list with the same filters, newest first. Two pipelines are run on
the harness's stub rung: ``p-one`` over S1 succeeds, ``p-two`` over S1 and S2
fails ``a`` on S1 (mixed).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from axiom_annotations import workflow

from tests.fixtures.fakes import bind_provider
from tests.fixtures.routes import canvas_client, run_cli
from tests.harness import Scenario, exits, node, run_scenario, selector, wire


def _scenario(pid: str, samples: list[str], *, fail_s1: bool) -> Scenario:
    """sel -> a -> b, and sel -> c beside them; ``fail_s1`` fails a on S1."""
    return Scenario(
        nodes=[selector(),
               node("a", inputs=[wire("sel")],
                    behavior_by_sample={"S1": exits(1)} if fail_s1 else {}),
               node("b", inputs=[wire("a")]),
               node("c", inputs=[wire("sel")])],
        samples=samples, pipeline_id=pid,
    )


def _two_pipelines(root: Path, monkeypatch) -> None:
    run_scenario(_scenario("p-one", ["S1"], fail_s1=False), root=root,
                 monkeypatch=monkeypatch)
    run_scenario(_scenario("p-two", ["S1", "S2"], fail_s1=True), root=root,
                 monkeypatch=monkeypatch)


def _answers(root: Path, monkeypatch, path: str, queries: list[dict]) -> list:
    """GET ``path`` once per query on one canvas; each answer as (status, body)."""
    bind_provider(monkeypatch, None)
    with canvas_client(root, monkeypatch) as client:
        return [(r.status_code, r.json())
                for r in (client.get(path, params=q) for q in queries)]


@workflow(purpose="The pipelines route keeps exactly the pipelines each filter "
                  "names, gives each its completed steps of the steps expected, "
                  "lists every pipeline with no filter, and refuses a method not "
                  "named with its module and a limit below 1")
def test_the_pipelines_route_keeps_exactly_the_matching_pipelines(git_project,
                                                                 monkeypatch):
    _two_pipelines(git_project, monkeypatch)
    module = _answers(git_project, monkeypatch, "/api/wfc/runs", [{}])[0][1][0]["module"]
    queries = [{}, {"status": "mixed"}, {"status": "succeeded"},
               {"pipeline": "p-one"}, {"method": f"{module}.b"},
               {"method": f"{module}.nothing"}, {"sample": "S2"}, {"limit": 1},
               {"sample": "S1", "status": "mixed"},
               {"method": "b"}, {"limit": 0}]
    answers = _answers(git_project, monkeypatch, "/api/wfc/pipelines", queries)
    ids = [[p["pipelineId"] for p in body] if code == 200 else code
           for code, body in answers]
    assert ids == [["p-one", "p-two"], ["p-two"], ["p-one"], ["p-one"],
                   ["p-one", "p-two"], [], ["p-two"], ["p-two"], ["p-two"],
                   400, 400]
    every = {p["pipelineId"]: p for p in answers[0][1]}
    assert (every["p-one"]["done"], every["p-one"]["expected"]) == (3, 3)
    assert (every["p-two"]["done"], every["p-two"]["expected"]) == (4, 6)
    refused = answers[-2][1]
    assert refused["kind"] == "invalid_input" and "module.method" in refused["message"]


@workflow(purpose="The runs route keeps exactly the runs each filter names, "
                  "status as listed, method as module.method, the newest by "
                  "run id under a limit, and lists every run with no filter")
def test_the_runs_route_keeps_exactly_the_matching_runs(git_project, monkeypatch):
    _two_pipelines(git_project, monkeypatch)
    every = _answers(git_project, monkeypatch, "/api/wfc/runs", [{}])[0][1]
    module = every[0]["module"]
    queries = [{"status": "failed"}, {"pipeline": "p-one"},
               {"method": f"{module}.b"}, {"sample": "S2"}, {"limit": 2},
               {"pipeline": "p-two", "sample": "S1", "method": f"{module}.a"},
               {"method": "b"}]
    answers = _answers(git_project, monkeypatch, "/api/wfc/runs", queries)

    def ids(runs) -> list[str]:
        return [r["id"] for r in runs]

    newest = sorted(ids(every), key=int)[-2:]
    assert [ids(body) if code == 200 else code for code, body in answers] == [
        ids(r for r in every if r["status"] == "failed"),
        ids(r for r in every if r["pipelineId"] == "p-one"),
        ids(r for r in every if r["method"] == "b"),
        ids(r for r in every if r["dataSource"] == "S2"),
        [i for i in ids(every) if i in newest],
        ids(r for r in every if (r["pipelineId"], r["dataSource"], r["method"])
            == ("p-two", "S1", "a")),
        400,
    ]
    assert len(answers[0][1]) == 1 and answers[0][1][0]["method"] == "a"


def _items(stdout: str) -> list[dict]:
    data = json.loads(stdout)
    return data["items"] if isinstance(data, dict) else data


@workflow(purpose="wfc pipelines lists the pipelines newest first with their "
                  "steps done of total, filters as the pipelines route does, "
                  "prints the same rows with --json, and refuses a bare method")
def test_wfc_pipelines_lists_and_filters_as_the_route_does(git_project, monkeypatch):
    _two_pipelines(git_project, monkeypatch)
    listed = run_cli("pipelines")
    assert listed.returncode == 0, listed
    lines = [line.split() for line in listed.stdout.splitlines() if line.strip()]
    assert lines[0] == ["PIPELINE", "NAME", "STATUS", "STARTED", "STEPS"]
    assert [(row[0], row[2], row[-1]) for row in lines[1:]] == [
        ("p-two", "mixed", "4/6"), ("p-one", "succeeded", "3/3")]

    as_json = run_cli("pipelines", "--json")
    assert as_json.returncode == 0, as_json
    route = _answers(git_project, monkeypatch, "/api/wfc/pipelines", [{}])[0][1]
    assert [(i["pipeline_id"], i["status"], i["done"], i["expected"],
             i["started_at"]) for i in _items(as_json.stdout)] == [
        (p["pipelineId"], p["status"], p["done"], p["expected"], p["startedAt"])
        for p in reversed(route)]

    for args, kept in ((("--sample", "S2"), ["p-two"]),
                       (("--status", "succeeded"), ["p-one"]),
                       (("--limit", "1"), ["p-two"])):
        result = run_cli("pipelines", *args, "--json")
        assert result.returncode == 0, result
        assert [i["pipeline_id"] for i in _items(result.stdout)] == kept, args

    bare = run_cli("pipelines", "--method", "b")
    assert bare.returncode == 1, bare
    assert "module.method" in bare.stderr


@workflow(purpose="A pipeline launched again starts last though its row came "
                  "first: wfc pipelines lists it first and the pipelines route "
                  "last, both ordering by start, not by the rows' stored order")
def test_pipelines_are_ordered_by_start_not_by_row_order(git_project, monkeypatch):
    from wfc.execution.pipeline_outcome import record_pipeline_launch

    _two_pipelines(git_project, monkeypatch)
    time.sleep(0.05)
    record_pipeline_launch("p-one", None)

    listed = run_cli("pipelines", "--json")
    assert listed.returncode == 0, listed
    assert [i["pipeline_id"] for i in _items(listed.stdout)] == ["p-one", "p-two"]
    route = _answers(git_project, monkeypatch, "/api/wfc/pipelines", [{}])[0][1]
    assert [p["pipelineId"] for p in route] == ["p-two", "p-one"]
