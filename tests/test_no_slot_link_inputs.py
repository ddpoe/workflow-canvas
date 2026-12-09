"""A link that names no slot, through preparation and the cache-status preview.

The shared graph corpus's no-slot family (``tests/shapes/graph/no-slot/``)
records, for every method contract the corpus carries, what a link naming
no slot means: the method's input when the method declares exactly one, and
otherwise a refusal, recorded word for word. ``tests/test_graph_corpus.py``
holds the check and the load to it on values alone. Here every contract of
the family is registered in a real project, and each entry's document goes
through the one preparation and the preview: for an accepted entry the
prepared document names the input on the link, and the preview predicts the
key it predicts for the same document with the input named; a refused entry
is refused by both in the recorded words.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from axiom_annotations import Step, workflow

from tests.harness import Scenario, build_project, node, selector, wire
from tests.harness.scenario import SELECTOR_ID

NO_SLOT = Path(__file__).parent / "shapes" / "graph" / "no-slot"


def _entries() -> list[dict]:
    """The family's entries this module's project can hold, in file order.

    The package answers them, every contract they carry declares an input
    (the harness registers no method without one), and they reference no
    earlier run. The entries left out are held to the check and the load by
    ``tests/test_graph_corpus.py`` and reach the doors in
    ``tests/test_nameless_link_refused.py``.
    """
    entries = [json.loads(p.read_text(encoding="utf-8"))
               for p in sorted(NO_SLOT.glob("*.json"))]
    return [e for e in entries
            if e["package"]["answers"] and not e["reference_outputs"]
            and all(c.get("input_slots") for c in e["contract_map"].values())]


def _registering_scenario(contract_map: dict) -> Scenario:
    """A scenario whose build registers one method per corpus contract.

    Each method declares the contract's inputs in the contract's order,
    required as the contract says, and its outputs.
    """
    nodes = [selector()]
    for qualified, contract in contract_map.items():
        module, method = qualified.split(".", 1)
        inputs = contract["input_slots"]
        nodes.append(node(
            method, module=module,
            inputs=[wire(SELECTOR_ID, target_slot=name) for name in inputs],
            optional_inputs=tuple(name for name, spec in inputs.items()
                                  if spec.get("required") is False),
            outputs={name: f".{spec['type']}"
                     for name, spec in contract["output_slots"].items()},
        ))
    return Scenario(nodes=nodes, samples=["s1"], pipeline_id="no-slot",
                    name="no_slot")


def _named(document: dict, expected: list[dict]) -> dict:
    """The document with each expected link naming the input it feeds."""
    named = copy.deepcopy(document)
    for want in expected:
        (link,) = [lnk for lnk in named["links"]
                   if (lnk["source"], lnk["target"]) == (want["source"], want["target"])]
        link["targetHandle"] = want["input"]
    return named


def _rows(document: dict) -> dict:
    """The preview's rows for a document, keyed by target; none blocked."""
    from wfc.execution.cache_status import cache_status

    report = cache_status(document)
    assert report.blocked_reason is None, report.blocked_reason
    rows = {(r.node_id, r.sample, r.variant): r for r in report.rows}
    assert rows, "the preview expanded no targets"
    for row in rows.values():
        assert row.status != "blocked", (row.node_id, row.reason)
    return rows


@workflow(purpose="For every method contract in the shared corpus, registered "
                  "in a real project: the one preparation writes on a link "
                  "naming no slot the input the corpus records (the method's "
                  "input when it declares exactly one), preparing again "
                  "changes nothing, and the cache-status preview predicts "
                  "for it the key it predicts for the same document with the "
                  "input named; a link naming no slot into a method that "
                  "declares several inputs is refused by the preparation and "
                  "by the preview in the recorded words")
def test_a_no_slot_link_is_prepared_and_previewed_as_the_recorded_input(
        tmp_project, monkeypatch):
    import pytest

    from wfc.execution.cache_status import cache_status
    from wfc.execution.prepare import prepare_document
    from wfc.execution.validation import PipelineRefusedError

    entries = _entries()

    口 = Step(step_num=1, name="Register every corpus contract",
             purpose="One method per contract of the no-slot family, its "
                     "inputs declared in the contract's order")
    # The family's entries share their contracts; an entry may carry one
    # the others do not (a method with several outputs), so all are joined.
    contracts = {key: contract for entry in entries
                 for key, contract in entry["contract_map"].items()}
    build_project(_registering_scenario(contracts),
                  root=tmp_project, monkeypatch=monkeypatch)

    for entry in entries:
        document, expected = entry["document"], entry["expect"]["links"]
        refusals = [want["refused"] for want in expected if want.get("refused")]

        if refusals:
            口 = Step(step_num=1.3, name="Refuse a link that feeds no input",
                     purpose="The preparation and the preview refuse the "
                             "document in the recorded words, one per link")
            for door in (prepare_document, cache_status):
                with pytest.raises(PipelineRefusedError) as refused:
                    door(document)
                assert refused.value.refusals == refusals, entry["id"]
            continue

        口 = Step(step_num=1.1, name="Prepare the document",
                 purpose="Every expected link carries the recorded input as "
                         "its target_slot; a second preparation is a no-op")
        prepared = prepare_document(document)
        for want in expected:
            (link,) = [lnk for lnk in prepared["links"]
                       if (lnk["source"], lnk["target"])
                       == (want["source"], want["target"])]
            assert link["target_slot"] == want["input"], entry["id"]
        assert prepare_document(prepared) == prepared, entry["id"]

        口 = Step(step_num=1.2, name="Compare with the document that names the input",
                 purpose="The same prepared document, and row for row the "
                         "same predicted key, none blocked")
        named = _named(document, expected)
        assert prepare_document(named) == prepared, entry["id"]
        rows, named_rows = _rows(document), _rows(named)
        assert set(rows) == set(named_rows), entry["id"]
        for target, row in rows.items():
            assert row.cache_key and row.cache_key == named_rows[target].cache_key, (
                entry["id"], target)
