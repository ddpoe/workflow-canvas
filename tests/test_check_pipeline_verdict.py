"""Catalog case 6: ``wfc check-pipeline`` gives canvas Validate's verdict.

For every refused document the catalogs already exercise (the loader refusal
kinds of case 7 that are documents, the malformed document of the validation
doors, a required input nothing is connected to, and case 4's link to a
slot its node does not declare), ``check-pipeline
--json`` and the canvas's validate route give the same verdict: not valid,
the same errors in the same order. A document ``check-pipeline`` passes is one
``wfc run-pipeline`` accepts and launches. The file-level kinds (a missing
file, bad JSON, a non-object) have no canvas counterpart: the canvas posts a
document, never a file.

Declared fixture deviations: none. The project is built by the harness
through production registration (a second version of ``fit`` with typed
params, a second version of ``pair`` whose ``method.yaml`` adds a required
input); the engine process is the only thing stubbed.
"""
from __future__ import annotations

import json

import pytest
import yaml
from axiom_annotations import Step, workflow

from tests.fixtures.pipeline_verbs import (
    TYPED_PARAMS,
    docker_up_project,
    error_lines,
    fit_document,
    launching,
    malformed_document,
    refusal_kinds,
    undeclared_slot_document,
    write_document,
)
from tests.fixtures.routes import canvas_client, register_again_with_params
from tests.harness import node, wire
from tests.harness.project import method_source_dir
from tests.harness.scenario import DEFAULT_MODULE, SELECTOR_ID

M = DEFAULT_MODULE


def _unwired_document() -> dict:
    """``pair`` fed only ``data``; its newest version also requires ``ref``."""
    return {
        "name": "unwired", "samples": ["S1"],
        "nodes": [{"id": "sel", "type": "input_selector", "fan_mode": "out",
                   "samples": ["S1"]},
                  {"id": "pair", "type": "method", "module": M, "method": "pair",
                   "params": {}}],
        "links": [{"source": "sel", "target": "pair", "targetHandle": "data"}],
    }


# The validator words one of case 7's document refusals differently from the
# loader that refusal_kinds() quotes: it names an unregistered method as
# "Unknown method".
_VALIDATOR_WORDS = {
    "unregistered method": ["Unknown method", f"{M}.", "'missing'"],
}


def _refused_documents() -> dict[str, tuple[dict, list[str]]]:
    """Every refused document the catalogs exercise, by name, with words its errors carry.

    Case 7's document kinds keep the words refusal_kinds() gives them, except
    where the validator words the same refusal its own way (``_VALIDATOR_WORDS``).
    """
    documents = {kind: (content, _VALIDATOR_WORDS.get(kind, words))
                 for kind, (content, words) in refusal_kinds().items()
                 if isinstance(content, dict)}
    documents["malformed params and keys"] = (malformed_document(),
                                              ["unknown top-level key 'bogus_top'"])
    documents["unwired required input"] = (_unwired_document(),
                                           ["Node 'pair'", "'ref'"])
    documents["link to an undeclared slot"] = (undeclared_slot_document(),
                                               ["'fit'", "'table'", "does not declare"])
    return documents


def _register_project(tmp_project, monkeypatch):
    """fit v2 declares typed params; pair v2 adds a required input ``ref``."""
    project = docker_up_project(tmp_project, monkeypatch,
                       node("fit", inputs=[wire(SELECTOR_ID)]),
                       node("pair", inputs=[wire(SELECTOR_ID)]))
    register_again_with_params(project.root, project.scenario.node_by_id("fit"),
                               TYPED_PARAMS)
    from wfc.registration import register_method

    spec = project.scenario.node_by_id("pair")
    method_dir = method_source_dir(project.root, spec)
    contract = yaml.safe_load((method_dir / "method.yaml").read_text(encoding="utf-8"))
    contract["inputs"] = {**(contract.get("inputs") or {}),
                          "ref": {"type": ".csv", "required": True}}
    (method_dir / "method.yaml").write_text(
        yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")
    register_method(method_dir=method_dir, module_name=spec.module, assume_yes=True)
    return project


@pytest.mark.parametrize("kind", sorted(_refused_documents()))
@workflow(purpose="Case 6: for a refused document the catalogs exercise, "
                  "check-pipeline --json and canvas Validate give one verdict: "
                  "not valid, the same errors in the same order, each also an "
                  "ERROR: line on check-pipeline's stderr; each error comes "
                  "with the node it is about as data, the same at both doors")
def test_check_pipeline_gives_canvas_validates_verdict(kind, cli, tmp_project,
                                                       monkeypatch, tmp_path):
    口 = Step(step_num=1, name="Register fit and pair",
             purpose="Production registration; fit v2 declares typed params, "
                     "pair v2 requires a second input")
    project = _register_project(tmp_project, monkeypatch)
    document, words = _refused_documents()[kind]

    口 = Step(step_num=2, name="Canvas Validate",
             purpose="The validate route's verdict on the document")
    resp = canvas_client(project.root, monkeypatch).post(
        "/api/workflow/validate", json=document)
    assert resp.status_code == 200, resp.text
    canvas = resp.json()
    assert canvas["valid"] is False, canvas
    assert any(all(w in e for w in words) for e in canvas["errors"]), canvas

    口 = Step(step_num=3, name="check-pipeline",
             purpose="Exit 1; the same verdict and errors, each an ERROR: line")
    result = cli("check-pipeline", "--pipeline", write_document(tmp_path, "doc", document),
                 "--json")
    assert result.returncode == 1, result.stderr
    checked = json.loads(result.stdout)
    assert checked["valid"] is False
    assert checked["errors"] == canvas["errors"]
    assert error_lines(result.stderr) == [f"ERROR: {e}" for e in canvas["errors"]]

    口 = Step(step_num=4, name="Each error names its node as data",
             purpose="One refusal entry per error, its words unchanged; an "
                     "error naming a node of the document carries that node's "
                     "id, and check-pipeline --json carries the same entries")
    assert [r["message"] for r in canvas["refusals"]] == canvas["errors"]
    assert checked["refusals"] == canvas["refusals"]
    ids = [str(n["id"]) for n in document["nodes"]]
    for refusal in canvas["refusals"]:
        named = [i for i in ids if f"'{i}'" in refusal["message"]]
        if named:
            assert refusal["nodeId"] in named, refusal
        if refusal["nodeId"] is None:
            continue
        # The canvas words name no node by its id: each node they name is
        # data, the canvas shows its label.
        texts = [p["text"] for p in refusal["messageParts"] if p["text"] is not None]
        assert texts, refusal
        assert not [i for i in ids for t in texts if f"'{i}'" in t], refusal
        assert refusal["otherNodeId"] in (None, *ids), refusal


def _link(source: str, target: str, key: str | None, slot: str = "data") -> dict:
    """A link whose fed slot is written under ``key``, or left out for None."""
    link = {"source": source, "target": target}
    if key:
        link[key] = slot
    return link


def _fan_document(target: dict, key: str | None, second_slot: str = "data") -> dict:
    """Two ``fit`` steps feeding one node: ``fitA`` at ``data``, ``fitB`` at ``second_slot``."""
    def fit(node_id: str) -> dict:
        return {"id": node_id, "type": "method", "module": M, "method": "fit",
                "params": {"count": 2}}
    return {
        "name": "slots", "samples": ["S1"],
        "nodes": [{"id": "sel", "type": "input_selector", "fan_mode": "out",
                   "samples": ["S1"]}, fit("fitA"), fit("fitB"), target],
        "links": [_link("sel", "fitA", key), _link("sel", "fitB", key),
                  _link("fitA", target["id"], key),
                  _link("fitB", target["id"], key, second_slot)],
    }


@pytest.mark.usefixtures("quiet_update_check")
@workflow(purpose="A link gets one verdict from check-pipeline and run-pipeline "
                  "whichever key names its slot: two links into two slots pass "
                  "the check and launch whether written as targetHandle or "
                  "target_slot; two links into one slot, written as target_slot, "
                  "as targetHandle or with the slot left out, are refused by "
                  "each verb in one set of words")
def test_a_links_slot_key_does_not_change_either_verbs_verdict(cli, tmp_project,
                                                              monkeypatch, tmp_path):
    _register_project(tmp_project, monkeypatch)
    pair = {"id": "pair", "type": "method", "module": M, "method": "pair",
            "params": {}}
    last_fit = {"id": "fitC", "type": "method", "module": M, "method": "fit",
                "params": {"count": 2}}

    for key in ("targetHandle", "target_slot"):
        path = write_document(tmp_path, f"two-slots-{key}",
                              _fan_document(pair, key, second_slot="ref"))
        checked = cli("check-pipeline", "--pipeline", path, "--json")
        assert checked.returncode == 0, (key, checked.stderr)
        assert json.loads(checked.stdout)["valid"] is True
        result, launches = launching(cli, "run-pipeline", "--pipeline", path)
        assert result.returncode == 0, (key, result.stderr)
        assert len(launches) == 1, key

    checks, runs = {}, {}
    for key in ("targetHandle", "target_slot", None):
        path = write_document(tmp_path, f"one-slot-{key}", _fan_document(last_fit, key))
        checked = cli("check-pipeline", "--pipeline", path, "--json")
        assert checked.returncode == 1, (key, checked.stdout)
        checks[key] = json.loads(checked.stdout)["errors"]
        result, launches = launching(cli, "run-pipeline", "--pipeline", path)
        assert result.returncode != 0 and not launches, (key, result.stderr)
        runs[key] = error_lines(result.stderr)
    assert checks["targetHandle"] == [
        "Input slot 'data' on node 'fitC' has 2 incoming edges; only one edge "
        "per slot is supported. Sources: fitA, fitB."]
    assert checks["target_slot"] == checks[None] == checks["targetHandle"]
    assert len(runs["targetHandle"]) == 1
    assert "Input 'data' on node 'fitC' takes one file" in runs["targetHandle"][0]
    assert runs["target_slot"] == runs[None] == runs["targetHandle"]


@pytest.mark.usefixtures("quiet_update_check")
@workflow(purpose="Case 6: a document check-pipeline passes is one run-pipeline "
                  "accepts: check-pipeline exits 0 and canvas Validate agrees, "
                  "then run-pipeline launches the engine once and exits 0")
def test_a_document_check_pipeline_passes_runs(cli, tmp_project, monkeypatch, tmp_path):
    口 = Step(step_num=1, name="Register fit and pair",
             purpose="The same project the refused documents are checked in")
    project = _register_project(tmp_project, monkeypatch)
    document = fit_document()
    document["nodes"][1]["params"] = {"count": 2}
    path = write_document(tmp_path, "good", document)

    口 = Step(step_num=2, name="check-pipeline and canvas Validate pass it",
             purpose="Exit 0, valid, no errors; the validate route agrees")
    result = cli("check-pipeline", "--pipeline", path, "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["valid"] is True
    resp = canvas_client(project.root, monkeypatch).post(
        "/api/workflow/validate", json=document)
    assert resp.json()["valid"] is True, resp.text

    口 = Step(step_num=3, name="run-pipeline accepts it",
             purpose="Exit 0 and the engine launched once")
    result, launches = launching(cli, "run-pipeline", "--pipeline", path)
    assert result.returncode == 0, result.stderr
    assert len(launches) == 1


@pytest.mark.usefixtures("quiet_update_check")
@workflow(purpose="A link from a node the document does not hold is refused "
                  "naming both ends, about the end that is a node: the same "
                  "words at canvas Validate, check-pipeline and run-pipeline, "
                  "and nothing launched")
def test_a_link_from_an_unknown_node_is_refused_naming_both_ends(
        cli, tmp_project, monkeypatch, tmp_path):
    project = _register_project(tmp_project, monkeypatch)
    document, _ = refusal_kinds()["Graph refusal"]
    document["nodes"][1]["params"] = {"count": 2}
    expected =("Node 'fit': the link from 'nowhere' comes from no node of the "
                "pipeline ('nowhere' is not a node). Remove the link, or add the "
                "node 'nowhere'.")

    canvas = canvas_client(project.root, monkeypatch).post(
        "/api/workflow/validate", json=document).json()
    assert canvas["errors"] == [expected], canvas
    assert canvas["refusals"] == [{
        "message": expected, "nodeId": "fit", "otherNodeId": None,
        "messageParts": [{"text": expected.removeprefix("Node 'fit': "),
                          "nodeId": None}]}]

    path = write_document(tmp_path, "dangling", document)
    checked = cli("check-pipeline", "--pipeline", path, "--json")
    assert json.loads(checked.stdout)["errors"] == [expected]
    result, launches = launching(cli, "run-pipeline", "--pipeline", path)
    assert result.returncode != 0 and not launches
    assert expected in result.stderr, result.stderr


@workflow(purpose="Case 13: Validate with predict_cache predicts each target's "
                  "cache status for a document that passes, and nothing for a "
                  "refused one; without it the verdict carries no prediction")
def test_validate_predicts_the_cache_only_for_a_passing_document(tmp_project,
                                                                monkeypatch):
    project = _register_project(tmp_project, monkeypatch)
    client = canvas_client(project.root, monkeypatch)
    good = fit_document()
    good["nodes"][1]["params"] = {"count": 2}

    passing = client.post("/api/workflow/validate?predict_cache=true", json=good)
    assert passing.status_code == 200, passing.text
    verdict = passing.json()
    assert verdict["valid"] is True
    rows = verdict["cachePrediction"]["rows"]
    assert [(r["node_id"], r["sample"]) for r in rows] == [("fit", "S1")]
    assert rows[0]["status"] == "new_step_changed", rows
    assert rows[0]["cache_key"]

    plain = client.post("/api/workflow/validate", json=good).json()
    assert plain["valid"] is True and plain["cachePrediction"] is None

    refused = client.post("/api/workflow/validate?predict_cache=true",
                          json=undeclared_slot_document()).json()
    assert refused["valid"] is False and refused["cachePrediction"] is None


def test_validate_answers_503_with_a_kind_when_the_database_is_unreachable(
        tmp_project, monkeypatch):
    """An unreachable database is not a verdict: a 503 naming its kind."""
    from wfc.persistence import reset_engine

    project = _register_project(tmp_project, monkeypatch)
    client = canvas_client(project.root, monkeypatch)
    monkeypatch.setenv("DATABASE_URL",
                       f"sqlite:///{tmp_project.as_posix()}/no-such-dir/x.db")
    reset_engine()
    try:
        resp = client.post("/api/workflow/validate", json=fit_document())
    finally:
        reset_engine()
    assert resp.status_code == 503, resp.text
    body = resp.json()
    assert body["kind"] == "database_unreachable"
    assert body["message"].startswith("The project database is unreachable")
    assert body["reasons"] == [] and body["hint"]
