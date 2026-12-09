"""A link that names no output, and the line between the check and the claim.

A link out of a method node names the output it reads, unless the method
declares at most one. A link naming none out of a method that declares
several is the document's mistake: the check and the load refuse it,
listing the outputs, in one set of words (Graph's ``unnamed_output_errors``).
The claim keeps its own refusal only for what a document cannot decide: a
run that recorded no output to read.

The property case holds the line over the shared graph corpus and the
refusal sweep's cases: a document the check passes is never refused at the
claim for a reason the document decides.

Declared fixture deviations: none. The verbs' test registers its methods in
a real project through the harness; the property case reads literal
contract maps, as the corpus test does, and drives the upstream runs the
claim reads through production (``tests.fixtures.routes.completed_run``).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.pipeline_verbs import error_lines, launching, write_document
from tests.fixtures.routes import canvas_client
from tests.harness import Scenario, build_project, node, selector, wire
from tests.harness.scenario import DEFAULT_MODULE, SELECTOR_ID

M = DEFAULT_MODULE
CORPUS = Path(__file__).parent / "shapes" / "graph"


def unnamed_output_refusal(source: str, target: str, label: str, outputs: str) -> str:
    """The refusal of a link naming no output of a method that declares several."""
    return (f"Node '{source}': the link to '{target}' names no output, and "
            f"{label} has several outputs: {outputs}. Name the one to use on the "
            f"link: set \"source_slot\" on the link in the pipeline file, or "
            f"connect the link from an output in the canvas.")


def _document(upstream: str) -> dict:
    """The selector feeding ``upstream``, whose link to ``plot`` names no output."""
    return {
        "name": f"from-{upstream}", "samples": ["S1"],
        "nodes": [{"id": "sel", "type": "input_selector", "fan_mode": "out",
                   "samples": ["S1"]},
                  {"id": upstream, "type": "method", "module": M,
                   "method": upstream, "params": {}},
                  {"id": "plot", "type": "method", "module": M, "method": "plot",
                   "params": {}}],
        "links": [{"source": "sel", "target": upstream, "target_slot": "data"},
                  {"source": upstream, "target": "plot", "target_slot": "data"}],
    }


@pytest.mark.usefixtures("quiet_update_check")
@workflow(purpose="A link naming no output out of a method that declares several "
                  "is refused by check-pipeline, by run-pipeline and by the "
                  "canvas's Validate in one message listing the outputs, and "
                  "nothing launches; the same link out of a one-output method "
                  "passes the check and launches once")
def test_a_link_naming_no_output_of_several_is_refused_at_check_and_load(
        cli, tmp_project, monkeypatch, tmp_path):
    from tests.test_nameless_link_refused import _docker_up, _rows_written

    口 = Step(step_num=1, name="Register split (two outputs), fit (one) and plot",
             purpose="The methods come in through production registration")
    _docker_up(monkeypatch)
    project = build_project(
        Scenario(nodes=[selector(),
                        node("split", inputs=[wire(SELECTOR_ID)],
                             outputs={"left": ".csv", "right": ".csv"}),
                        node("fit", inputs=[wire(SELECTOR_ID)]),
                        node("plot", inputs=[wire("fit")])],
                 samples=["S1"]),
        root=tmp_project, monkeypatch=monkeypatch)
    message = unnamed_output_refusal("split", "plot", f"{M}.split", "left, right")
    path = write_document(tmp_path, "from-split", _document("split"))

    口 = Step(step_num=2, name="check-pipeline refuses the file",
             purpose="Exit 1; the one error is the refusal, also as an ERROR: line")
    checked = cli("check-pipeline", "--pipeline", path, "--json")
    assert checked.returncode == 1, checked.stdout
    assert json.loads(checked.stdout)["errors"] == [message]
    assert [line.removeprefix("ERROR: ").strip()
            for line in error_lines(checked.stderr)] == [message]

    口 = Step(step_num=3, name="run-pipeline refuses the file at the load",
             purpose="A non-zero exit carrying the refusal; no engine, no row")
    result, launches = launching(cli, "run-pipeline", "--pipeline", path)
    assert result.returncode != 0 and not launches, result.stderr
    assert message in result.stderr
    assert _rows_written() == 0

    口 = Step(step_num=4, name="The canvas's Validate gives the same words",
             purpose="The validate route's errors carry the one message")
    client = canvas_client(project.root, monkeypatch)
    verdict = client.post("/api/workflow/validate", json=_document("split")).json()
    assert verdict["valid"] is False and message in verdict["errors"], verdict

    口 = Step(step_num=5, name="The same link out of a one-output method",
             purpose="fit declares one output, which the link reads: the check "
                     "passes and run-pipeline launches once")
    path = write_document(tmp_path, "from-fit", _document("fit"))
    checked = cli("check-pipeline", "--pipeline", path, "--json")
    assert checked.returncode == 0, checked.stdout
    result, launches = launching(cli, "run-pipeline", "--pipeline", path)
    assert result.returncode == 0 and len(launches) == 1, result.stderr


# ---------------------------------------------------------------------------
# The property: a document the check passes is never refused at the claim
# for a reason the document decides.
# ---------------------------------------------------------------------------

def _contract(inputs: dict, outputs: dict) -> dict:
    return {"input_slots": inputs, "output_slots": outputs, "env": "container:base"}


def _draft_fed_case() -> dict:
    """The sweep's draft-fed document: a draft node feeding a registered node."""
    version = _contract({"data": {"required": True}}, {"out": {"type": "csv"}})
    entry = {**version, "version": "v1", "label": 1,
             "versions": {"v1": version, "draft": {**version, "folder": "drafts/d"}}}
    return {
        "id": "sweep-draft-fed",
        "document": {
            "name": "draft-fed", "samples": ["s1"],
            "nodes": [{"id": "s", "type": "input_selector", "fan_mode": "out",
                       "samples": ["s1"]},
                      {"id": "d", "type": "method", "module": "mod", "method": "clean",
                       "version": "draft", "params": {}},
                      {"id": "r", "type": "method", "module": "mod", "method": "plot",
                       "params": {}}],
            "links": [{"source": "s", "target": "d", "target_slot": "data"},
                      {"source": "d", "target": "r", "target_slot": "data"}]},
        "contract_map": {"mod.clean": entry, "mod.plot": {**version, "version": "v1",
                                                          "label": 1,
                                                          "versions": {"v1": version}}},
        "reference_outputs": {},
    }


def _cases() -> list[dict]:
    entries = [json.loads(p.read_text(encoding="utf-8"))
               for family in ("legality", "projection", "no-slot", "link-names")
               for p in sorted((CORPUS / family).glob("*.json"))]
    return [*entries, _draft_fed_case()]


def _check_passes(case: dict):
    """The check's Graph moments on a document: the loaded definition, or None.

    ``check_document`` runs these and more (the validator's and the draft
    refusals), so a document passing here is a superset of what it passes:
    the property only gets stronger.
    """
    from wfc.contracts import enrich_pipeline
    from wfc.graph import links_named_by_slot, load_pipeline, validate_structure

    if not validate_structure(case["document"], case["contract_map"])["valid"]:
        return None
    try:
        canonical = enrich_pipeline(links_named_by_slot(case["document"]),
                                    case["contract_map"])
        return canonical, load_pipeline(canonical, contract_map=case["contract_map"],
                                        reference_outputs=case["reference_outputs"])
    except ValueError:
        return None


def _seeded_run(root, monkeypatch, outputs, seeded: dict) -> int:
    """A completed run recording every output its method declares.

    Driven through production by ``completed_run``, one run per distinct
    set of output slots: the claim reads only the run's row and its
    recorded outputs, so steps whose upstreams declare the same slots share
    one run.
    """
    from tests.fixtures.routes import completed_run

    slots = tuple(outputs) or ("output",)
    if slots not in seeded:
        name = f"up-{len(seeded)}"
        run = completed_run(root, monkeypatch=monkeypatch,
                            method=f"up_{len(seeded)}",
                            outputs={slot: ".csv" for slot in slots},
                            pipeline_id=name, name=name)
        assert [row["slot"] for row in run.output_rows] == list(slots), run.output_rows
        seeded[slots] = run.run_id
    return seeded[slots]


@workflow(purpose="Over every document of the shared graph corpus and the "
                  "refusal sweep's draft-fed case: a document the check passes "
                  "(structural validation and the load) is never refused at the "
                  "claim for a document-decided reason -- an unnamed link, an "
                  "unnamed output with no one recorded output to read, or an "
                  "unfed required input -- when each upstream run recorded the "
                  "outputs its method declares; a draft-fed step is never claimed")
def test_a_document_the_check_passes_is_never_refused_at_the_claim(tmp_project,
                                                                   monkeypatch):
    from wfc.execution.claim import check_required_inputs, resolve_input_identities
    from wfc.execution.parents import ParentEntry
    from wfc.graph import checked_inbound_wiring, draft_owners, link_inputs

    cases, passed, seeded = _cases(), 0, {}
    assert any(c["id"] == "unnamed-output-several" for c in cases)
    for case in cases:
        checked = _check_passes(case)
        if checked is None:
            continue
        passed += 1
        canonical, pipeline = checked
        # The preparation writes each link's input on it; the claim reads that.
        prepared = {**canonical, "links": [
            {**lnk, "target_slot": slot} if slot else lnk
            for lnk, slot in zip(canonical["links"], link_inputs(
                canonical["nodes"], canonical["links"], case["contract_map"]))]}
        drafted = draft_owners(prepared)
        declared_outputs = {str(n["id"]): n.get("slot_outputs") or {}
                            for n in canonical["nodes"]}
        for step in pipeline.steps:
            if step.node_id in drafted:
                continue  # draft mode: no claim, no key
            entries, wired, keyed = [], {}, []
            for w in checked_inbound_wiring(prepared, step.node_id):
                wired.setdefault(w.target_slot, w.raw_source_id)
                entries.append(ParentEntry(w.target_slot, w.source_slot, 0))
                if w.source_kind == "method":
                    keyed.append(ParentEntry(
                        w.target_slot, w.source_slot,
                        _seeded_run(tmp_project, monkeypatch,
                                    declared_outputs[w.source_id], seeded)))
            resolve_input_identities(keyed, step=f"{case['id']}/{step.node_id}")
            samples = [(step.selector_slot, "s1")] if step.selector_slot else []
            inputs = (case["contract_map"][f"{step.module_name}.{step.method_name}"]
                      .get("input_slots") or {})
            check_required_inputs(inputs, entries, samples, wired,
                                  step_label=step.node_id,
                                  method_name=step.method_name)
    assert passed > 10, passed
