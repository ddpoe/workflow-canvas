"""The two spellings of a link's ends, through preparation and the writers.

A link names the output it leaves as ``source_slot`` and the input it feeds
as ``target_slot``; a document may spell them ``sourceHandle`` and
``targetHandle``. The shared graph corpus's link-names family
(``tests/shapes/graph/link-names/``) records what each spelling is read as,
and ``tests/test_graph_corpus.py`` holds the conversion, the check and the
load to it on values alone. Here every contract of the family is registered
in a real project and each entry's document goes through the one
preparation and the cache-status preview; and the document ``wfc try``
builds names its link's input by the slot key.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.harness import build_project
from tests.test_no_slot_link_inputs import _registering_scenario, _rows

LINK_NAMES = Path(__file__).parent / "shapes" / "graph" / "link-names"
HANDLE_KEYS = ("sourceHandle", "targetHandle")


def _entries() -> list[dict]:
    """The family's entries, in file order."""
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(LINK_NAMES.glob("*.json"))]


@workflow(purpose="For every link-names corpus entry, its contracts registered "
                  "in a real project: a document that names a link end by the "
                  "handle key, by the slot key or by both with one value "
                  "prepares to the document its slot-key spelling prepares to, "
                  "with no handle key on any link, and the cache-status "
                  "preview predicts the same key for each target; a document "
                  "that names one end under both keys with two values is "
                  "refused by the preparation in the recorded words")
def test_either_spelling_of_a_link_end_prepares_to_one_document(
        tmp_project, monkeypatch):
    from wfc.execution.prepare import prepare_document
    from wfc.execution.validation import PipelineRefusedError

    entries = _entries()
    assert len(entries) == 8

    口 = Step(step_num=1, name="Register every corpus contract",
             purpose="One method per contract of the link-names family")
    build_project(_registering_scenario(entries[0]["contract_map"]),
                  root=tmp_project, monkeypatch=monkeypatch)

    for entry in entries:
        document, expect = entry["document"], entry["expect"]

        if expect["errors"]:
            口 = Step(step_num=1.1, name="Refuse an end named twice and differently",
                     purpose="The preparation refuses the document in the "
                             "recorded words and prepares nothing")
            with pytest.raises(PipelineRefusedError) as refused:
                prepare_document(document)
            assert refused.value.refusals == expect["errors"], entry["id"]
            assert str(refused.value) == "\n".join(expect["errors"]), entry["id"]
            continue

        口 = Step(step_num=1.2, name="Prepare the document as written and by slot key",
                 purpose="One prepared document whichever key names the end, "
                         "no handle key on any of its links, and preparing it "
                         "again changes nothing")
        by_slot = {**document, "links": expect["links"]}
        prepared = prepare_document(document)
        assert prepared == prepare_document(by_slot), entry["id"]
        for link, want in zip(prepared["links"], expect["links"]):
            assert not any(key in link for key in HANDLE_KEYS), (entry["id"], link)
            assert {k: link.get(k) for k in want} == want, (entry["id"], link)
        assert prepare_document(prepared) == prepared, entry["id"]

        口 = Step(step_num=1.3, name="Preview both spellings",
                 purpose="Row for row the same predicted cache key, none blocked")
        rows, slot_rows = _rows(document), _rows(by_slot)
        assert set(rows) == set(slot_rows), entry["id"]
        for target, row in rows.items():
            assert row.cache_key and row.cache_key == slot_rows[target].cache_key, (
                entry["id"], target)


def _corpus_project(tmp_project, monkeypatch):
    """The family's contracts registered in a project whose Docker is said to be up."""
    from tests.fixtures.fakes import stub_readiness_probes
    from tests.fixtures.fakes.docker import (
        stub_docker_image_content,
        stub_docker_image_inspect,
    )
    from tests.harness.project import STUB_DIGEST

    stub_docker_image_inspect(monkeypatch, f"sha256:{STUB_DIGEST}")
    stub_docker_image_content(monkeypatch)
    stub_readiness_probes(monkeypatch, docker="ok")
    return build_project(_registering_scenario(_entries()[0]["contract_map"]),
                         root=tmp_project, monkeypatch=monkeypatch)


def _by_id() -> dict[str, dict]:
    """The family's entries by id."""
    return {entry["id"]: entry for entry in _entries()}


@pytest.mark.usefixtures("quiet_update_check")
@workflow(purpose="A pipeline file whose link names one end under both keys "
                  "with two values is refused by check-pipeline and by "
                  "run-pipeline in the recorded words, for the input end and "
                  "for the output end, and run-pipeline launches nothing; the "
                  "same file with the two keys agreeing passes the check and "
                  "launches once")
def test_an_end_named_twice_and_differently_is_refused_by_both_verbs(
        cli, tmp_project, monkeypatch, tmp_path):
    from tests.fixtures.pipeline_verbs import error_lines, launching, write_document

    口 = Step(step_num=1, name="Register every corpus contract",
             purpose="One method per contract of the link-names family, "
                     "Docker said to be up")
    _corpus_project(tmp_project, monkeypatch)
    entries = _by_id()

    for end in ("input", "output"):
        refused = entries[f"link-names-{end}-both-different"]
        (message,) = refused["expect"]["errors"]
        path = write_document(tmp_path, f"{end}-different", refused["document"])

        口 = Step(step_num=1.1, name="check-pipeline refuses the file",
                 purpose="Exit 1; the one error is the recorded message, also "
                         "its ERROR: line")
        checked = cli("check-pipeline", "--pipeline", path, "--json")
        assert checked.returncode == 1, checked.stdout
        assert json.loads(checked.stdout)["errors"] == [message]
        assert error_lines(checked.stderr) == [f"ERROR: {message}"]

        口 = Step(step_num=1.2, name="run-pipeline refuses the file",
                 purpose="A non-zero exit carrying the recorded message; the "
                         "engine is never launched")
        result, launches = launching(cli, "run-pipeline", "--pipeline", path)
        assert result.returncode != 0 and not launches, result.stderr
        assert message in result.stderr

        口 = Step(step_num=1.3, name="The same file with the keys agreeing",
                 purpose="check-pipeline passes it and run-pipeline launches once")
        agreeing = write_document(tmp_path, f"{end}-equal",
                                  entries[f"link-names-{end}-both-equal"]["document"])
        checked = cli("check-pipeline", "--pipeline", agreeing, "--json")
        assert checked.returncode == 0, checked.stderr
        result, launches = launching(cli, "run-pipeline", "--pipeline", agreeing)
        assert result.returncode == 0 and len(launches) == 1, result.stderr


@workflow(purpose="The canvas routes read a posted link by either spelling: "
                  "the validate route passes the slot-key and the handle-key "
                  "document alike and the cache-status route predicts one key "
                  "per target for both; the output a link names by source_slot "
                  "reaches the preview (naming the other output predicts "
                  "another key); a link naming one end twice and differently "
                  "is in the validate route's errors and is a 400 with the "
                  "recorded words from the run and cache-status routes, and "
                  "no job is started")
def test_the_canvas_routes_read_either_spelling_and_refuse_a_contradiction(
        tmp_project, monkeypatch):
    import copy

    from tests.fixtures.routes import canvas_client
    from wfc.canvas.state import _active_jobs

    口 = Step(step_num=1, name="Register every corpus contract",
             purpose="One method per contract of the link-names family, "
                     "Docker said to be up")
    project = _corpus_project(tmp_project, monkeypatch)
    client = canvas_client(project.root, monkeypatch)
    entries = _by_id()

    def keys(document: dict) -> dict[str, str]:
        resp = client.post("/api/wfc/cache-status", json=document)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["blocked_reason"] is None and body["rows"], body
        return {row["key"]: row["cache_key"] for row in body["rows"]}

    for end in ("input", "output"):
        by_slot = entries[f"link-names-{end}-slot-only"]["document"]
        by_handle = entries[f"link-names-{end}-handle-only"]["document"]

        口 = Step(step_num=1.1, name="Validate and preview both spellings",
                 purpose="Both valid; one predicted key per target")
        for document in (by_slot, by_handle):
            verdict = client.post("/api/workflow/validate", json=document).json()
            assert verdict["valid"] is True, (end, verdict)
        slot_keys = keys(by_slot)
        assert all(slot_keys.values()) and keys(by_handle) == slot_keys, end

        口 = Step(step_num=1.2, name="Post the contradicted link",
                 purpose="Validate lists the recorded message; Run and the "
                         "preview answer 400 with it; nothing is started")
        refused = entries[f"link-names-{end}-both-different"]
        (message,) = refused["expect"]["errors"]
        verdict = client.post("/api/workflow/validate", json=refused["document"]).json()
        assert verdict["valid"] is False and verdict["errors"] == [message], verdict
        for route in ("/api/workflow/run", "/api/wfc/cache-status"):
            resp = client.post(route, json=refused["document"])
            assert (resp.status_code, resp.json()["message"]) == (400, message), (
                route, resp.text)
        assert not _active_jobs

    口 = Step(step_num=2, name="Name the other output by source_slot",
             purpose="The link's source_slot reaches the preview: the step it "
                     "feeds is predicted another key")
    right = entries["link-names-output-slot-only"]["document"]
    left = copy.deepcopy(right)
    (link,) = [lnk for lnk in left["links"] if lnk["target"] == "f"]
    assert link["source_slot"] == "right"
    link["source_slot"] = "left"
    right_keys, left_keys = keys(right), keys(left)
    (f_key,) = [key for key in right_keys if key.startswith("f::")]
    assert right_keys[f_key] != left_keys[f_key]


def test_the_one_step_document_names_its_links_input_by_the_slot_key():
    """The document ``wfc try`` builds writes ``target_slot`` on its one link."""
    from wfc.contracts import one_step_document

    contract_map = {"mod.join": {
        "input_slots": {"data": {"required": True}, "other": {"required": True}},
        "output_slots": {"out": {"type": "csv"}},
        "env": "container:base", "version": "v1",
        "versions": {"v1": {
            "input_slots": {"data": {"required": True}, "other": {"required": True}},
            "output_slots": {"out": {"type": "csv"}}, "env": "container:base"}},
    }}

    document = one_step_document("mod.join", "s1", contract_map, fed=["data"])

    (link,) = document["links"]
    assert link == {"source": link["source"], "target": "join", "target_slot": "other"}
