"""The shared shape corpus, pytest half (Graph unit, testing requirement
"Agreement: the shared shape corpus").

Two families of literal shape fixtures live under ``tests/shapes/graph/``
and are read by this module and by the Vitest half
(``wfc/canvas/static/src/lib/graph/__tests__/graph.corpus.test.ts``). Each
entry
carries the sparse canvas document (what ``exportPipeline()`` emits), a
literal contract map, literal reference outputs where the shape needs them,
and per-side verdicts. Neither side derives its own expectation.

Entry schema (``legality/<id>.json``)::

    {"id", "case", "note", "document", "contract_map", "reference_outputs",
     "package": {"validation": "accept"|"refuse"|null,
                 "load": "accept"|"refuse"|null},
     "client": {"answers": true, "candidate": <link>, "verdict": ...}
             | {"answers": false, "reason": ...}}

Entry schema (``projection/<id>.json``)::

    {"id", "case", "note", "document", "contract_map", "reference_outputs",
     "expect": {"collapsed": [node ids], "bundle": [samples],
                "rows": [{"node", "sample", "variant", "reused"}, ...]},
     "client": {"answers": true[, "divergesUntilCommitB": true]}
             | {"answers": false, "reason": ...}}

Entry schema (``no-slot/<id>.json``)::

    {"id", "case", "note", "document", "contract_map", "reference_outputs",
     "expect": {"links": [{"source", "target", "input"}
                          | {"source", "target", "input": null, "refused"}, ...],
                "errors": [<refusal>, ...]},
     "package": {"answers": true} | {"answers": false, "reason": ...},
     "client": {"answers": true} | {"answers": false, "reason": ...}}

``expect.links`` names, for every link of the document that names no slot
and targets a method node, the input it feeds; a link that feeds none
carries ``"input": null`` and its refusal's words under ``refused``. An
entry about a link that names its slot lists that link too, with the input
it names. ``expect.errors`` is structural validation's whole error list for
the document. Every method contract any corpus entry carries is the target of
one such link.

Entry schema (``link-names/<id>.json``)::

    {"id", "case", "note", "document", "contract_map", "reference_outputs",
     "expect": {"links": [<the document's links, each end named by its slot
                           key>], "errors": [<refusal>, ...]},
     "package": {"answers": true}, "client": {"answers": true}}

``expect.links`` is the document's links as the conversion returns them; a
link that names one end under both keys with two values is left as written
and ``expect.errors`` holds its refusal. This module reads the family; the
Vitest half does not read it.

A ``null`` moment on the package side is not asserted. The corpus grows by
entries, not tests.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from axiom_annotations import workflow

from wfc.contracts import enrich_pipeline
from wfc.graph import (
    expand_step_combos,
    link_inputs,
    link_name_errors,
    links_named_by_slot,
    load_pipeline,
    mark_reused,
    resolve_variant_model,
    validate_structure,
)

CORPUS = Path(__file__).parent / "shapes" / "graph"


def _entries(family: str) -> list[Path]:
    return sorted((CORPUS / family).glob("*.json"))


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Package calls: the structural core on the sparse document; the load on the
# enriched document (Contracts' enrichment is the one owner of the sparse ->
# canonical translation, exactly as production does).
# ---------------------------------------------------------------------------

def _load(document: dict, contract_map: dict, reference_outputs: dict):
    """Enrich the sparse document (the production translation) and load it."""
    canonical = enrich_pipeline(links_named_by_slot(document), contract_map)
    return load_pipeline(canonical, contract_map=contract_map,
                         reference_outputs=reference_outputs)


def _rows(pipeline) -> tuple[list[str], list[str], list[dict]]:
    """Collapsed ids, the bundle and the marked per-step row list for a definition."""
    model = resolve_variant_model(pipeline)
    scheduled = expand_step_combos(
        pipeline.steps, pipeline.samples, model.tables, pipeline.explicit_combos
    )
    marks = mark_reused(pipeline.steps, scheduled, model.tables)
    rows = [
        {"node": step.node_id, "sample": combo["sample"],
         "variant": combo["variant"], "reused": reused}
        for (step, combo), reused in zip(scheduled, marks)
    ]
    collapsed = [s.node_id for s in pipeline.steps if s.sample_collapsed]
    bundle = next(
        (list(s.collapsed_samples) for s in pipeline.steps if s.sample_collapsed), []
    )
    return collapsed, bundle, rows


# ---------------------------------------------------------------------------
# Legality family
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("entry_path", _entries("legality"), ids=lambda p: p.stem)
@workflow(purpose="Every legality corpus entry gets the recorded verdict from "
                  "the package: structural validation on the sparse document "
                  "and the literal contract map, and the load on the enriched "
                  "document, each moment asserted where the entry records one")
def test_corpus_legality(entry_path):
    entry = _read(entry_path)
    package = entry["package"]

    if package.get("validation") is not None:
        result = validate_structure(entry["document"], entry["contract_map"])
        expected_valid = package["validation"] == "accept"
        assert result["valid"] is expected_valid, (
            f"{entry['id']}: validation {result['errors']}"
        )

    if package.get("load") is not None:
        if package["load"] == "accept":
            _load(entry["document"], entry["contract_map"], entry["reference_outputs"])
        else:
            with pytest.raises(ValueError):
                _load(entry["document"], entry["contract_map"],
                      entry["reference_outputs"])


# ---------------------------------------------------------------------------
# Projection family
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("entry_path", _entries("projection"), ids=lambda p: p.stem)
@workflow(purpose="Every projection corpus entry gets the recorded collapsed "
                  "ids, bundle and per-step row list from the package: the "
                  "sparse document through Contracts' enrichment, the load, "
                  "the variant derivation, per-step expansion and the reuse mark")
def test_corpus_projection(entry_path):
    entry = _read(entry_path)
    pipeline = _load(entry["document"], entry["contract_map"],
                     entry["reference_outputs"])
    collapsed, bundle, rows = _rows(pipeline)

    expect = entry["expect"]
    assert sorted(collapsed) == sorted(expect["collapsed"])
    assert bundle == expect["bundle"]
    expected_rows = [
        {"node": r["node"], "sample": r["sample"], "variant": r["variant"],
         "reused": r["reused"]}
        for r in expect["rows"]
    ]
    assert rows == expected_rows


# ---------------------------------------------------------------------------
# No-slot family
# ---------------------------------------------------------------------------

def _package_no_slot_entries() -> list[Path]:
    return [p for p in _entries("no-slot") if _read(p)["package"]["answers"]]


@pytest.mark.parametrize("entry_path", _package_no_slot_entries(),
                         ids=lambda p: p.stem)
@workflow(purpose="Every no-slot corpus entry's link is read as recorded by "
                  "the check and by the load: it feeds the target method's "
                  "input when the method declares exactly one (a selector's "
                  "link, a method's and a run reference's alike), and the "
                  "document is accepted at both moments; otherwise it feeds "
                  "no input, the check's whole error list is the recorded "
                  "refusals (one per link, no unwired-input message for the "
                  "node) and the load refuses in the first one's words")
def test_corpus_no_slot_link_feeds_the_recorded_input(entry_path):
    entry = _read(entry_path)
    document, contract_map = entry["document"], entry["contract_map"]
    expected = {(e["source"], e["target"]): e["input"]
                for e in entry["expect"]["links"]}
    refused = [e["refused"] for e in entry["expect"]["links"] if e.get("refused")]
    assert expected, f"{entry['id']}: no expected link"

    # The check: the input it counts each link under, and its verdict.
    links = links_named_by_slot(document)["links"]
    fed = link_inputs(document["nodes"], links, contract_map)
    read = {(lnk["source"], lnk["target"]): slot for lnk, slot in zip(links, fed)}
    methods = {n["id"] for n in document["nodes"] if n["type"] == "method"}
    nameless = {(lnk["source"], lnk["target"]) for lnk in links
                if not lnk.get("target_slot") and lnk["target"] in methods}
    assert nameless <= set(expected), entry["id"]
    assert {pair: read[pair] for pair in expected} == expected
    result = validate_structure(document, contract_map)
    assert result["errors"] == entry["expect"]["errors"], entry["id"]
    assert refused == entry["expect"]["errors"], entry["id"]

    if refused:
        # The load: refused in the check's words.
        with pytest.raises(ValueError) as refusal:
            _load(document, contract_map, entry["reference_outputs"])
        assert str(refusal.value) == refused[0], entry["id"]
        return

    # The load: the step's wiring carries the link under the same input. A
    # reference's link is carried as the referenced run's output; the label
    # it is delivered under is the preparation's to write.
    pipeline = _load(document, contract_map, entry["reference_outputs"])
    steps = {step.node_id: step for step in pipeline.steps}
    for (source, target), slot in expected.items():
        step = steps[target]
        if source in steps:
            assert source in step.inputs.get(slot, []), (entry["id"], step.inputs)
        elif source in entry["reference_outputs"]:
            paths = entry["reference_outputs"][source]["output_paths"].values()
            carried = [p for files in step.run_ref_inputs.values() for p in files]
            assert carried == list(paths), (entry["id"], step.run_ref_inputs)
        else:
            assert step.selector_slot == slot, (entry["id"], step.selector_slot)


# ---------------------------------------------------------------------------
# Link-names family
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("entry_path", _entries("link-names"), ids=lambda p: p.stem)
@workflow(purpose="Every link-names corpus entry's links come out of the "
                  "conversion as recorded (a handle key read as its slot key, "
                  "both keys with one value kept as the slot key, both with "
                  "two values left as written), converting again changes "
                  "nothing, and the check and the load give the recorded "
                  "errors: none, or the refusal of the end named twice and "
                  "differently, word for word")
def test_corpus_link_names_are_read_as_slot_keys(entry_path):
    entry = _read(entry_path)
    document, contract_map = entry["document"], entry["contract_map"]
    expect = entry["expect"]

    # The conversion: the recorded links, the input untouched, idempotent.
    written = json.loads(json.dumps(document))
    named = links_named_by_slot(document)
    assert named["links"] == expect["links"], entry["id"]
    assert document == written, entry["id"]
    assert links_named_by_slot(named) == named, entry["id"]
    assert link_name_errors(named["links"]) == expect["errors"], entry["id"]

    # The check, on the document as written.
    result = validate_structure(document, contract_map)
    assert result["errors"] == expect["errors"], entry["id"]
    assert result["valid"] is (not expect["errors"]), entry["id"]

    # The load, on the enriched nodes with the links as written.
    enriched = {**enrich_pipeline(named, contract_map), "links": document["links"]}
    if expect["errors"]:
        with pytest.raises(ValueError) as refused:
            load_pipeline(enriched, contract_map=contract_map,
                          reference_outputs=entry["reference_outputs"])
        assert str(refused.value) == expect["errors"][0], entry["id"]
        return
    pipeline = load_pipeline(enriched, contract_map=contract_map,
                             reference_outputs=entry["reference_outputs"])
    steps = {step.node_id: step for step in pipeline.steps}
    for link in expect["links"]:
        step = steps[link["target"]]
        if link["source"] in steps:
            feeds = step.inputs[link["target_slot"]]
            at = feeds.index(link["source"])
            assert step.input_source_slots[link["target_slot"]][at] == link.get(
                "source_slot"), (entry["id"], step.input_source_slots)
        else:
            assert step.selector_slot == link["target_slot"], (
                entry["id"], step.selector_slot)


def test_every_corpus_method_contract_has_a_no_slot_case():
    """The no-slot family reaches every method contract the corpus carries."""
    carried: set[str] = set()
    for family in ("legality", "projection", "no-slot"):
        for path in _entries(family):
            carried.update(_read(path)["contract_map"])
    covered: set[str] = set()
    for path in _package_no_slot_entries():
        entry = _read(path)
        methods = {n["id"]: f"{n['module']}.{n['method']}"
                   for n in entry["document"]["nodes"] if n["type"] == "method"}
        covered.update(methods[e["target"]] for e in entry["expect"]["links"])
    assert carried <= covered, sorted(carried - covered)
