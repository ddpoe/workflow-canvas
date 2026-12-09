"""A link that names no input, at every door a document comes in by.

A link names the input it feeds, or its target method declares exactly one
input. ``tests/test_graph_corpus.py`` holds the check and the load to that
rule on values alone. Here the methods are registered in a real project and
the documents come in the way a user's do: ``wfc check-pipeline`` and ``wfc
run-pipeline``, the canvas's Validate, Run and cache-status routes, the
draft preflight, and the one-step document ``wfc try`` and ``wfc run-method``
build. A link naming no input into a method that declares several, or none,
is refused in one set of words at each of them, once per link, and nothing
is launched or written; one into a method that declares exactly one input
is prepared, loaded and keyed as the same link naming that input.

Declared fixture deviations: none. Registration refuses a ``method.yaml``
that declares no inputs, so no registered version declares none; the method
that declares none is a draft whose ``method.yaml`` was edited to an empty
``inputs`` block, which a draft's contract is read from at every door.
Projects are built by the harness through production registration, and the
engine process is the only thing stubbed.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import yaml
from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.fixtures.pipeline_verbs import error_lines, launching, write_document
from tests.fixtures.routes import canvas_client
from tests.harness import (
    Scenario,
    build_project,
    node,
    reference,
    run_target,
    selector,
    wire,
)
from tests.harness.scenario import DEFAULT_MODULE, SELECTOR_ID

M = DEFAULT_MODULE
NAMELESS = "does not name the input it feeds"


def several_inputs_refusal(target: str, source: str, label: str, inputs: str) -> str:
    """The refusal of a link naming no input into a method that declares several."""
    return (f"Node '{target}': the link from '{source}' does not name the input "
            f"it feeds ({label}'s inputs: {inputs}). Name it: set \"target_slot\" "
            f"on the link in the pipeline file, or connect the link to an input "
            f"in the canvas.")


def no_inputs_refusal(target: str, source: str, label: str) -> str:
    """The refusal of a link naming no input into a method that declares none."""
    return (f"Node '{target}': the link from '{source}' does not name the input "
            f"it feeds, and {label} declares no inputs. Remove the link, or "
            f"declare the input in the method's method.yaml.")


def _docker_up(monkeypatch) -> None:
    """Docker said to be up, the stub rung's image present."""
    from tests.fixtures.fakes import stub_readiness_probes
    from tests.fixtures.fakes.docker import (
        stub_docker_image_content,
        stub_docker_image_inspect,
    )
    from tests.harness.project import STUB_DIGEST

    stub_docker_image_inspect(monkeypatch, f"sha256:{STUB_DIGEST}")
    stub_docker_image_content(monkeypatch)
    stub_readiness_probes(monkeypatch, docker="ok")


def _edit_draft_inputs(project, method: str, edit) -> None:
    """Rewrite the ``inputs`` block of a draft's ``method.yaml`` in place."""
    from wfc.registration import read_draft

    folder = read_draft(M, method, project.root).folder
    contract = yaml.safe_load((folder / "method.yaml").read_text(encoding="utf-8"))
    contract["inputs"] = edit(contract.get("inputs") or {})
    (folder / "method.yaml").write_text(
        yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")


def register_project(tmp_project, monkeypatch):
    """``fit`` declares one input, ``pair`` two (both required); ``emit``'s draft none."""
    _docker_up(monkeypatch)
    project = build_project(
        Scenario(nodes=[selector(),
                        node("fit", inputs=[wire(SELECTOR_ID)]),
                        node("pair", inputs=[wire(SELECTOR_ID),
                                             wire(SELECTOR_ID, target_slot="ref")]),
                        node("emit", inputs=[wire(SELECTOR_ID)])],
                 samples=["S1"], drafts=("emit",)),
        root=tmp_project, monkeypatch=monkeypatch)
    _edit_draft_inputs(project, "emit", lambda inputs: {})
    return project


def nameless_document(method: str, **node_keys) -> dict:
    """The selector feeding one ``method`` node through a link that names no input."""
    return {
        "name": f"nameless-{method}", "samples": ["S1"],
        "nodes": [{"id": "sel", "type": "input_selector", "fan_mode": "out",
                   "samples": ["S1"]},
                  {"id": method, "type": "method", "module": M, "method": method,
                   "params": {}, **node_keys}],
        "links": [{"source": "sel", "target": method}],
    }


def refused_documents() -> dict[str, tuple[dict, str]]:
    """Each refused document by kind, with the message its link is refused in."""
    return {
        "several inputs": (nameless_document("pair"), several_inputs_refusal(
            "pair", "sel", f"{M}.pair", "data, ref")),
        "no inputs": (nameless_document("emit", version="draft"), no_inputs_refusal(
            "emit", "sel", f"{M}.emit's draft")),
    }


def _link_refusals(lines) -> list[str]:
    """The lines that refuse a link for naming no input, stripped of any prefix."""
    return [line.strip().removeprefix("ERROR: ") for line in lines if NAMELESS in line]


def _rows_written() -> int:
    """How many pipeline rows and run rows the project's database holds."""
    from wfc.persistence import PipelineRun, Run, get_session

    with get_session() as session:
        return (len(session.exec(select(PipelineRun)).all())
                + len(session.exec(select(Run)).all()))


@pytest.mark.usefixtures("quiet_update_check")
@workflow(purpose="A pipeline file whose link names no input into a method that "
                  "declares several inputs, or none, is refused by "
                  "check-pipeline and by run-pipeline in one message per link, "
                  "word for word, with no message about the node's unconnected "
                  "inputs; run-pipeline launches nothing and writes no row; "
                  "the same link into a method that declares exactly one input "
                  "passes the check and launches once")
def test_a_link_naming_no_input_is_refused_by_both_verbs(cli, tmp_project,
                                                        monkeypatch, tmp_path):
    口 = Step(step_num=1, name="Register fit and pair, and emit's draft",
             purpose="One input, two required inputs, and no inputs")
    register_project(tmp_project, monkeypatch)

    for kind, (document, message) in refused_documents().items():
        path = write_document(tmp_path, kind.replace(" ", "-"), document)

        口 = Step(step_num=1.1, name="check-pipeline refuses the file",
                 purpose="Exit 1; the link's refusal is among the errors once, "
                         "also as an ERROR: line, and alone for a registered "
                         "method")
        checked = cli("check-pipeline", "--pipeline", path, "--json")
        assert checked.returncode == 1, (kind, checked.stdout)
        errors = json.loads(checked.stdout)["errors"]
        assert _link_refusals(errors) == [message], (kind, errors)
        assert _link_refusals(error_lines(checked.stderr)) == [message], kind
        assert not [e for e in errors if "nothing is connected to" in e], errors
        if kind == "several inputs":
            assert errors == [message]

        口 = Step(step_num=1.2, name="run-pipeline refuses the file",
                 purpose="A non-zero exit carrying the refusal once; no "
                         "engine, no pipeline row, no run row")
        result, launches = launching(cli, "run-pipeline", "--pipeline", path)
        assert result.returncode != 0 and not launches, (kind, result.stderr)
        assert _link_refusals(result.stderr.splitlines()) == [message], (
            kind, result.stderr)
        assert "nothing is connected to" not in result.stderr, kind
        assert _rows_written() == 0, kind

    口 = Step(step_num=2, name="The same link into a one-input method",
             purpose="check-pipeline passes it and run-pipeline launches once")
    path = write_document(tmp_path, "one-input", nameless_document("fit"))
    checked = cli("check-pipeline", "--pipeline", path, "--json")
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["valid"] is True
    result, launches = launching(cli, "run-pipeline", "--pipeline", path)
    assert result.returncode == 0 and len(launches) == 1, result.stderr


@workflow(purpose="The canvas routes refuse a posted link that names no input "
                  "into a method that declares several inputs, or none: the "
                  "validate route's errors carry the one message, the run and "
                  "cache-status routes answer 400 with it, and no job is "
                  "started")
def test_the_canvas_routes_refuse_a_link_naming_no_input(tmp_project, monkeypatch):
    from wfc.canvas.state import _active_jobs

    口 = Step(step_num=1, name="Register fit and pair, and emit's draft",
             purpose="One input, two required inputs, and no inputs")
    project = register_project(tmp_project, monkeypatch)
    client = canvas_client(project.root, monkeypatch)

    for kind, (document, message) in refused_documents().items():
        口 = Step(step_num=1.1, name="Validate, Run and preview the document",
                 purpose="Validate lists the message once; Run and the preview "
                         "answer 400 with it; nothing is started or written")
        verdict = client.post("/api/workflow/validate", json=document).json()
        assert verdict["valid"] is False, (kind, verdict)
        assert _link_refusals(verdict["errors"]) == [message], (kind, verdict)
        for route in ("/api/workflow/run", "/api/wfc/cache-status"):
            resp = client.post(route, json=document)
            assert resp.status_code == 400, (kind, route, resp.text)
            assert message in str(resp.json()["message"]), (kind, route, resp.text)
        assert not _active_jobs, kind
        assert _rows_written() == 0, kind


@workflow(purpose="The draft preflight reads a draft's method.yaml again: once "
                  "it declares a second input, a link into the draft node that "
                  "names no input is refused naming the node, the link's "
                  "source, the draft and its inputs, with no message about the "
                  "node's unconnected inputs; check-pipeline carries the same "
                  "message")
def test_the_draft_preflight_refuses_a_link_naming_no_input(cli, tmp_project,
                                                           monkeypatch, tmp_path):
    from wfc.execution.draft import DraftLaunchRefusedError, preflight_drafts

    口 = Step(step_num=1, name="A project whose mid node runs a draft",
             purpose="The draft declares one input; the document's link into "
                     "mid names none, and the preflight passes it")
    _docker_up(monkeypatch)
    scenario = Scenario(nodes=[selector(), node("mid", inputs=[wire(SELECTOR_ID)])],
                        samples=["S1"], pipeline_id="drafted", name="drafted",
                        drafts=("mid",))
    project = build_project(scenario, root=tmp_project, monkeypatch=monkeypatch)
    document = json.loads(Path(project.pipeline_json).read_text(encoding="utf-8"))
    (link,) = [lnk for lnk in document["links"] if lnk["target"] == "mid"]
    del link["target_slot"]
    preflight_drafts(copy.deepcopy(document), project.root)

    口 = Step(step_num=2, name="The draft's method.yaml adds a second input",
             purpose="No Update: the preflight's re-read is what sees it")
    _edit_draft_inputs(project, "mid", lambda inputs: {
        **inputs, "ref": {"type": ".csv", "required": True}})
    message = several_inputs_refusal(
        "mid", link["source"], f"{M}.mid's draft", "data, ref")

    口 = Step(step_num=3, name="The preflight and check-pipeline refuse the link",
             purpose="The one message, naming the draft; nothing about an "
                     "unconnected input")
    with pytest.raises(DraftLaunchRefusedError) as refused:
        preflight_drafts(copy.deepcopy(document), project.root)
    assert message in str(refused.value), str(refused.value)
    assert "nothing is connected to" not in str(refused.value)
    path = write_document(tmp_path, "drafted", document)
    checked = cli("check-pipeline", "--pipeline", path, "--json")
    assert checked.returncode == 1, checked.stdout
    errors = json.loads(checked.stdout)["errors"]
    assert message in errors, errors
    assert not [e for e in errors if "nothing is connected to" in e], errors


def test_the_one_step_document_never_writes_a_link_naming_no_input():
    """``wfc try`` and ``wfc run-method`` build a link only with its input named.

    A method that declares no inputs gets the method node alone; one that
    declares an input gets a link carrying ``target_slot``.
    """
    from wfc.contracts import one_step_document

    def contract(inputs: dict) -> dict:
        version = {"input_slots": inputs, "output_slots": {"out": {"type": "csv"}},
                   "env": "container:base"}
        return {**version, "version": "v1", "versions": {"v1": version}}

    contract_map = {"mod.emit": contract({}),
                    "mod.qc": contract({"table": {"required": True}})}

    alone = one_step_document("mod.emit", "s1", contract_map)
    assert alone["links"] == [] and [n["id"] for n in alone["nodes"]] == ["emit"]

    fed = one_step_document("mod.qc", "s1", contract_map)
    (link,) = fed["links"]
    assert link == {"source": link["source"], "target": "qc", "target_slot": "table"}


def _producer() -> Scenario:
    """The referenced run's own pipeline: a selector feeding ``src``."""
    return Scenario(nodes=[selector(), node("src", inputs=[wire("sel")])],
                    pipeline_id="producer", name="producer")


def _consumer(run_id: int) -> Scenario:
    """A second pipeline whose ``sink`` reads run ``run_id`` through ``ref``.

    ``sink`` declares one input, ``table``.
    """
    return Scenario(
        nodes=[selector(), node("src", inputs=[wire("sel")]),
               reference("ref", run_id=str(run_id)),
               node("sink", inputs=[wire("ref", source_slot=None,
                                         target_slot="table")])],
        pipeline_id="consumer", name="consumer")


def _preview_keys(document: dict) -> dict[tuple, str]:
    """The cache-status preview's predicted key per target of a document."""
    from wfc.execution.cache_status import cache_status

    report = cache_status(document)
    assert report.blocked_reason is None, report.blocked_reason
    keys = {(r.node_id, r.sample, r.variant): r.cache_key for r in report.rows}
    assert keys and all(keys.values()), keys
    return keys


@workflow(purpose="A run reference's link that names no input, into a method "
                  "that declares exactly one: the one preparation writes the "
                  "input's name on it, so the prepared document is the one the "
                  "same link naming that input prepares to; the load of it "
                  "carries the referenced run's output under the input's name, "
                  "and the cache-status preview predicts the same key for "
                  "every target. A document whose links all name their inputs "
                  "comes out of the preparation with its links as written")
def test_a_reference_link_naming_no_input_is_prepared_as_its_one_input(
        git_project, monkeypatch):
    from wfc.execution.composer import load_pipeline_from_document
    from wfc.execution.prepare import prepare_document
    from wfc.graph import links_named_by_slot
    from wfc.persistence import RunOutput, get_session

    口 = Step(step_num=1, name="Run src, then build the consumer's project",
             purpose="The referenced run is a real one; sink declares one "
                     "input, table, fed by the reference")
    source = run_target(_producer(), "src", root=git_project,
                        monkeypatch=monkeypatch).runs[("src", "s1", "default")].run_id
    project = build_project(_consumer(source), root=git_project,
                            monkeypatch=monkeypatch)
    named = json.loads(Path(project.pipeline_json).read_text(encoding="utf-8"))
    nameless = copy.deepcopy(named)
    (link,) = [lnk for lnk in nameless["links"] if lnk["source"] == "ref"]
    assert link.pop("target_slot") == "table"
    with get_session() as session:
        (output_path,) = [r.artifact_path for r in session.exec(
            select(RunOutput).where(RunOutput.run_id == source))]

    口 = Step(step_num=2, name="Prepare both documents",
             purpose="One prepared document; the reference's link carries "
                     "target_slot table; the named document's links are as "
                     "written")
    prepared = prepare_document(nameless)
    assert prepared == prepare_document(named)
    (ref_link,) = [lnk for lnk in prepared["links"] if lnk["source"] == "ref"]
    assert ref_link["target_slot"] == "table"
    assert prepared["links"] == links_named_by_slot(named)["links"]

    口 = Step(step_num=3, name="Load the prepared document",
             purpose="sink's reference input is keyed by the input's name")
    sink = next(s for s in load_pipeline_from_document(prepared).pipeline.steps
                if s.node_id == "sink")
    assert sink.run_ref_inputs == {"table": [output_path]}

    口 = Step(step_num=4, name="Preview both documents",
             purpose="Target for target the same predicted cache key")
    assert _preview_keys(nameless) == _preview_keys(named)


def test_the_claim_refuses_an_unchecked_document_s_link_naming_no_input(
        tmp_project, monkeypatch, tmp_path, capsys):
    """A step claimed against a document no door prepared: its link names no input.

    The claim holds no contract, so nothing says which input the link feeds.
    It refuses in the sentence that names the node and the link's source,
    and records no run.
    """
    from wfc.execution.claim import run_claim

    _docker_up(monkeypatch)
    build_project(
        Scenario(nodes=[selector(), node("fit", inputs=[wire(SELECTOR_ID)])],
                 samples=["S1"]),
        root=tmp_project, monkeypatch=monkeypatch)
    path = write_document(tmp_path, "unchecked", nameless_document("fit"))
    capsys.readouterr()

    result = run_claim(node_id="fit", sample="S1", variant="default",
                       method_name=None, module_name=None,
                       params=None, parent_run_ids=None,
                       pipeline_id="unchecked", pipeline_json=str(path),
                       git_commit=None)

    assert result == {"ok": False, "rc": 1}
    assert (
        "Node 'fit': the link from 'sel' does not name the input it feeds, "
        "and nothing here says which input that is. Run the pipeline with wfc "
        "run-pipeline, which names the input or refuses the link; or set "
        "\"target_slot\" on the link."
    ) in capsys.readouterr().err
    assert _rows_written() == 0
