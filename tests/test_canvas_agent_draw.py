"""The canvas's agent routes: tabs, their event stream, the builder read, the draw and the settings.

Every test drives the real app: plain requests through ``httpx.ASGITransport``
and each tab's event stream through the app's ASGI interface, all in one
event loop, so a request answered while a stream is open or a draw waits
proves the loop was free.
"""

from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path

import httpx
import pytest
from axiom_annotations import workflow

from tests.fixtures.canvas_tabs import open_tab
from tests.fixtures.fakes import bind_provider
from tests.fixtures.pipeline_verbs import (
    docker_up_project,
    fit_document,
    undeclared_slot_document,
)
from tests.fixtures.routes import canvas_client, completed_run
from tests.harness import Scenario, node, selector, wire
from tests.harness.scenario import SELECTOR_ID
from wfc import layout
from wfc.canvas.wfc_provider import WfcProvider


def _drive(client, scenario) -> None:
    """Run ``scenario(http, app)`` in one loop over the client's app."""
    async def main():
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport,
                                     base_url="http://testserver") as http:
            await scenario(http, client.app)
    asyncio.run(main())


@pytest.fixture
def served(tmp_project, monkeypatch):
    """A project with ``fit`` registered (Docker said up), served by the canvas app."""
    project = docker_up_project(tmp_project, monkeypatch,
                                node("fit", inputs=[wire(SELECTOR_ID)]))
    client = canvas_client(project.root, monkeypatch)
    return client, project.root


@workflow(purpose="The Builder is the open tab that pushed last: the builder read "
                  "returns its pipeline, selection and stamp and lists the other "
                  "open tabs by id, pipeline name and last activity; a tab whose "
                  "page closed drops out, and with none open the read is refused "
                  "naming start_canvas and the canvas address")
def test_the_active_tab_is_the_last_to_push_and_the_others_are_listed(served):
    client, _root = served

    async def scenario(http, app):
        a, b = await open_tab(app, "tab-a"), await open_tab(app, "tab-b")
        await http.put("/api/canvas/tabs/tab-a", json={
            "pipeline": fit_document(name="alpha"), "selection": ["fit"], "stamp": "s-a"})
        pushed = await http.put("/api/canvas/tabs/tab-b", json={
            "pipeline": fit_document(name="beta"), "stamp": "s-b"})
        assert pushed.json() == {"tabId": "tab-b", "active": True, "tabCount": 2}

        body = (await http.get("/api/canvas/builder")).json()
        assert (body["tabId"], body["name"], body["stamp"], body["tabCount"]) == \
            ("tab-b", "beta", "s-b", 2)
        assert [(t["tabId"], t["name"]) for t in body["otherTabs"]] == [("tab-a", "alpha")]
        assert body["otherTabs"][0]["lastActive"]

        await http.put("/api/canvas/tabs/tab-a", json={
            "pipeline": fit_document(name="alpha"), "selection": ["fit"], "stamp": "s-a2"})
        body = (await http.get("/api/canvas/builder")).json()
        assert (body["tabId"], body["selection"], body["stamp"]) == ("tab-a", ["fit"], "s-a2")
        named = (await http.get("/api/canvas/builder", params={"tab": "tab-b"})).json()
        assert named["tabId"] == "tab-b" and named["pipeline"]["name"] == "beta"

        await a.close()
        body = (await http.get("/api/canvas/builder")).json()
        assert body["tabId"] == "tab-b" and body["tabCount"] == 1 and body["otherTabs"] == []
        await b.close()
        refused = await http.get("/api/canvas/builder")
        assert refused.status_code == 409, refused.text
        assert refused.json()["kind"] == "no_canvas_page"
        assert "start_canvas" in refused.json()["hint"]
        assert "http://testserver" in refused.json()["hint"]

    _drive(client, scenario)


@workflow(purpose="A drawn document reaches only the active tab, carrying the "
                  "stamp the agent read; the draw waits for the tab's answer "
                  "without holding other requests and returns the user's choice "
                  "with the tab's current document, which the builder read then "
                  "returns")
def test_a_draw_reaches_the_active_tab_and_returns_the_users_choice(served):
    client, _root = served

    async def scenario(http, app):
        a, b = await open_tab(app, "tab-a"), await open_tab(app, "tab-b")
        await http.put("/api/canvas/tabs/tab-a", json={
            "pipeline": fit_document(name="mine"), "stamp": "s-1"})
        drawn = fit_document(name="agent")
        draw = asyncio.create_task(http.post("/api/canvas/draw", json={
            "document": drawn, "stamp": "s-1", "wait_seconds": 20}))

        event = await a.next_event()
        assert event["type"] == "draw" and event["source"] == "document"
        assert (event["tabId"], event["stamp"], event["document"]) == ("tab-a", "s-1", drawn)
        # The draw waits in a worker thread: another request is answered meanwhile.
        status = await asyncio.wait_for(http.get("/api/wfc/status"), 15)
        assert status.status_code == 200 and not draw.done()

        answered = await http.post(f"/api/canvas/draws/{event['drawId']}/answer", json={
            "outcome": "overwrote_always_allow", "changed": True,
            "document": drawn, "stamp": "s-2"})
        assert answered.json() == {"drawId": event["drawId"],
                                   "outcome": "overwrote_always_allow", "late": False}
        result = (await asyncio.wait_for(draw, 15)).json()
        assert result["status"] == "answered"
        assert (result["outcome"], result["changed"], result["document"], result["tabId"]) == \
            ("overwrote_always_allow", True, drawn, "tab-a")
        assert b.events.empty(), "a tab the draw was not sent to received it"

        body = (await http.get("/api/canvas/builder")).json()
        assert (body["tabId"], body["name"], body["stamp"]) == ("tab-a", "agent", "s-2")
        assert body["lastDraw"] == {"drawId": event["drawId"],
                                    "outcome": "overwrote_always_allow"}
        again = await http.post(f"/api/canvas/draws/{event['drawId']}/answer",
                                json={"outcome": "dismissed"})
        assert again.status_code == 409 and again.json()["kind"] == "already_answered"
        await a.close()
        await b.close()

    _drive(client, scenario)


@workflow(purpose="A draw the user has not answered within its wait says the bar "
                  "is showing and to read builder later; the tab's late answer is "
                  "taken, and a stamp-less draw onto an empty Builder is allowed")
def test_an_unanswered_draw_says_the_bar_is_showing(served):
    client, _root = served

    async def scenario(http, app):
        tab = await open_tab(app, "tab-a")
        result = (await http.post("/api/canvas/draw", json={
            "document": fit_document(), "wait_seconds": 0.2})).json()
        assert result["status"] == "showing", result
        assert "builder" in result["hint"]
        event = await tab.next_event()
        assert event["drawId"] == result["drawId"] and event["stamp"] is None

        pending = (await http.get("/api/canvas/builder")).json()["lastDraw"]
        assert pending == {"drawId": result["drawId"], "outcome": None}
        late = (await http.post(f"/api/canvas/draws/{result['drawId']}/answer",
                                json={"outcome": "dismissed"})).json()
        assert late["late"] is True
        assert (await http.get("/api/canvas/builder")).json()["lastDraw"]["outcome"] == \
            "dismissed"
        await tab.close()

    _drive(client, scenario)


@workflow(purpose="The draw refuses before any tab sees it: not exactly one of a "
                  "document, run id or pipeline id; no page open, naming "
                  "start_canvas and the canvas address; a tab that is not open; "
                  "and no stamp over a non-empty Builder, naming builder")
def test_the_draw_refusals_name_what_to_do_next(served):
    client, _root = served

    async def scenario(http, app):
        none_open = await http.post("/api/canvas/draw", json={"document": fit_document()})
        assert none_open.status_code == 409 and none_open.json()["kind"] == "no_canvas_page"
        assert "start_canvas" in none_open.json()["hint"]

        tab = await open_tab(app, "tab-a")
        for body, words in (({}, "none"),
                            ({"document": fit_document(), "pipeline_id": "p"},
                             "document and pipeline_id")):
            refused = await http.post("/api/canvas/draw", json=body)
            assert refused.status_code == 400, refused.text
            assert refused.json()["kind"] == "invalid_input" and words in \
                refused.json()["message"]

        unknown = await http.post("/api/canvas/draw", json={
            "document": fit_document(), "tab": "tab-z", "stamp": "s"})
        assert unknown.status_code == 404 and unknown.json()["kind"] == "unknown_tab"
        assert unknown.json()["reasons"] == ["open tab: tab-a"]

        await http.put("/api/canvas/tabs/tab-a", json={"pipeline": fit_document(),
                                                       "stamp": "s-1"})
        stampless = await http.post("/api/canvas/draw", json={"document": fit_document()})
        assert stampless.status_code == 409, stampless.text
        assert stampless.json()["kind"] == "stamp_required"
        assert "builder" in stampless.json()["hint"]
        assert tab.events.empty(), "a refused draw reached the tab"
        await tab.close()

    _drive(client, scenario)


@workflow(purpose="A document the check refuses is refused by the draw in the "
                  "check's own words (the validate route's errors and refusals) "
                  "and reaches no tab")
def test_a_document_the_check_refuses_reaches_no_tab(served):
    client, _root = served
    document = undeclared_slot_document()
    verdict = client.post("/api/workflow/validate", json=document).json()
    assert verdict["valid"] is False

    async def scenario(http, app):
        tab = await open_tab(app, "tab-a")
        refused = await http.post("/api/canvas/draw", json={"document": document})
        assert refused.status_code == 400, refused.text
        body = refused.json()
        assert body["kind"] == "document_refused"
        assert body["reasons"] == verdict["errors"]
        assert body["refusals"] == verdict["refusals"]
        assert "check" in body["hint"]
        assert tab.events.empty(), "a refused document reached the tab"
        await tab.close()

    _drive(client, scenario)


@workflow(purpose="A document that is not a pipeline document at all is refused by "
                  "the draw as the validate route refuses it (422 invalid_request, "
                  "one reason per field, the same hint), the fields named where "
                  "the draw request holds them, and reaches no tab")
def test_a_document_that_does_not_parse_is_refused_as_validate_refuses_it(served):
    client, _root = served
    document = {"nodes": "not a list of nodes"}
    validated = client.post("/api/workflow/validate", json=document)
    assert validated.status_code == 422, validated.text

    async def scenario(http, app):
        tab = await open_tab(app, "tab-a")
        refused = await http.post("/api/canvas/draw", json={"document": document})
        assert refused.status_code == 422, refused.text
        body, verdict = refused.json(), validated.json()
        assert (body["kind"], body["hint"]) == (verdict["kind"], verdict["hint"])
        assert body["reasons"] == [reason.replace("body.", "body.document.", 1)
                                   for reason in verdict["reasons"]]
        assert body["message"].startswith(verdict["message"].split(":")[0])
        assert tab.events.empty(), "a document that does not parse reached the tab"
        await tab.close()

    _drive(client, scenario)


def _write_editable(root: Path, pipeline_id: str, document: dict) -> None:
    """Write a pipeline's editable form where the run route writes it."""
    path = layout.pipeline_editable_doc_path(root, pipeline_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


@workflow(purpose="A pipeline-id draw checks the pipeline's editable form (what "
                  "Open in Canvas reads) and sends the tab an event naming the "
                  "pipeline and whether it still runs; an editable form the check "
                  "now refuses is refused pointing to return_lineage")
def test_a_pipeline_id_draw_names_the_pipeline_for_the_tab_to_open(served, monkeypatch):
    client, root = served
    bind_provider(monkeypatch, WfcProvider(str(root)))
    _write_editable(root, "pipe-good", fit_document())
    _write_editable(root, "pipe-bad", undeclared_slot_document())

    async def scenario(http, app):
        tab = await open_tab(app, "tab-a")
        result = (await http.post("/api/canvas/draw", json={
            "pipeline_id": "pipe-good", "wait_seconds": 0})).json()
        assert result["status"] == "showing", result
        event = await tab.next_event()
        assert (event["source"], event["pipelineId"], event["running"]) == \
            ("pipeline", "pipe-good", False)

        refused = await http.post("/api/canvas/draw", json={"pipeline_id": "pipe-bad"})
        assert refused.status_code == 400 and "return_lineage" in refused.json()["hint"]
        missing = await http.post("/api/canvas/draw", json={"pipeline_id": "pipe-none"})
        assert missing.status_code == 404 and missing.json()["kind"] == "not_found"
        assert tab.events.empty()
        await tab.close()

    _drive(client, scenario)


@workflow(purpose="A stored editable form that is not a pipeline document is "
                  "refused 400 document_refused (it is the stored form, not the "
                  "agent's request, that is wrong), its reasons named and the "
                  "hint pointing to return_lineage, and reaches no tab")
def test_a_stored_form_that_does_not_parse_is_refused_pointing_to_return_lineage(
        served, monkeypatch):
    client, root = served
    bind_provider(monkeypatch, WfcProvider(str(root)))
    _write_editable(root, "pipe-garbled", {"nodes": "not a list of nodes"})

    async def scenario(http, app):
        tab = await open_tab(app, "tab-a")
        refused = await http.post("/api/canvas/draw", json={"pipeline_id": "pipe-garbled"})
        assert refused.status_code == 400, refused.text
        body = refused.json()
        assert body["kind"] == "document_refused"
        assert body["message"].startswith(
            "The pipeline read for this draw is not a pipeline document: ")
        assert body["reasons"] and body["reasons"][0] in body["message"]
        assert any("nodes" in reason for reason in body["reasons"]), body["reasons"]
        assert "return_lineage" in body["hint"]
        assert tab.events.empty(), "a stored form that does not parse reached the tab"
        await tab.close()

    _drive(client, scenario)


@workflow(purpose="A run-id draw sends the tab the run's lineage as History's "
                  "lineage route synthesizes it, every earlier step included")
def test_a_run_id_draw_sends_the_runs_lineage(tmp_project, monkeypatch):
    chain = Scenario(nodes=[selector(), node("load", inputs=[wire("sel")]),
                            node("filter", inputs=[wire("load")], params={"min": 0.5})],
                     samples=["s1"], pipeline_id="p1", name="lineage")
    completed_run(tmp_project, monkeypatch=monkeypatch, scenario=chain, target="load")
    filter_run = completed_run(tmp_project, monkeypatch=monkeypatch,
                               scenario=chain, target="filter")
    client = canvas_client(tmp_project, monkeypatch)
    provider = WfcProvider(str(tmp_project))
    provider.load()
    bind_provider(monkeypatch, provider)
    lineage = client.get(f"/api/runs/{filter_run.run_id}/lineage-pipeline").json()

    async def scenario(http, app):
        tab = await open_tab(app, "tab-a")
        result = await http.post("/api/canvas/draw", json={
            "run_id": filter_run.run_id, "wait_seconds": 0})
        assert result.status_code == 200, result.text
        event = await tab.next_event()
        assert (event["source"], event["runId"]) == ("run", str(filter_run.run_id))
        # Synthesis mints fresh node ids on every read; the steps are the same.
        def steps(document):
            return sorted((n["method"], n.get("version"), json.dumps(n.get("params")))
                          for n in document["nodes"] if n.get("type") == "method")
        assert steps(event["document"]) == steps(lineage)
        assert [m for m, _v, _p in steps(event["document"])] == ["filter", "load"]
        await tab.close()

    _drive(client, scenario)


@workflow(purpose="The agent settings round-trip through ~/.wfc/settings.toml: "
                  "defaults with no file (tidy after draw on), only the settings "
                  "that changed written as flat booleans and read back, and an "
                  "unreadable file refused "
                  "naming it")
def test_the_agent_settings_round_trip_through_the_settings_file(served):
    client, _root = served
    path = layout.user_settings_path(Path.home())

    first = client.get("/api/canvas/settings").json()
    assert first == {"load_without_asking": False, "always_allow": False,
                     "tidy_after_draw": True, "path": str(path)}
    changed = client.patch("/api/canvas/settings", json={"load_without_asking": False,
                                                         "always_allow": True,
                                                         "tidy_after_draw": False})
    assert changed.status_code == 200, changed.text
    # Only what changed is written: a setting sent at its default stays unset.
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {
        "always_allow": True, "tidy_after_draw": False}
    assert client.get("/api/canvas/settings").json() == {
        "load_without_asking": False, "always_allow": True,
        "tidy_after_draw": False, "path": str(path)}

    path.write_text("always_allow = 'yes'\n", encoding="utf-8")
    refused = client.get("/api/canvas/settings")
    assert refused.status_code == 409 and refused.json()["kind"] == "settings_unreadable"
    assert str(path) in refused.json()["message"]


@workflow(purpose="A settings change writes only the setting that changed and keeps "
                  "what the user's settings file holds that the canvas does not own "
                  "(comments, other keys, tables), pinning no default the user never "
                  "set; a change that changes nothing leaves the file as it is, or "
                  "uncreated")
def test_a_settings_change_keeps_the_rest_of_the_file_and_a_no_change_writes_nothing(served):
    client, _root = served
    path = layout.user_settings_path(Path.home())

    unchanged = client.patch("/api/canvas/settings", json={"always_allow": False,
                                                           "tidy_after_draw": True})
    assert unchanged.status_code == 200, unchanged.text
    assert not path.exists(), "a change to the defaults created the settings file"

    path.parent.mkdir(parents=True, exist_ok=True)
    others = ('# my own notes\n'
              'theme = "dark"\n'
              'always_allow = false\n'
              'beta_features = true\n'
              '\n'
              '[editor]\n'
              'tab_width = 4\n')
    path.write_text(others, encoding="utf-8")
    changed = client.patch("/api/canvas/settings", json={"always_allow": True})
    assert changed.status_code == 200, changed.text
    text = path.read_text(encoding="utf-8")
    assert "# my own notes" in text
    # The defaults the user never set stay unset, so a later default still applies.
    assert tomllib.loads(text) == {
        "theme": "dark", "always_allow": True, "beta_features": True,
        "editor": {"tab_width": 4}}

    written = path.stat().st_mtime_ns
    again = client.patch("/api/canvas/settings", json={"always_allow": True})
    assert again.status_code == 200 and again.json()["always_allow"] is True
    assert path.stat().st_mtime_ns == written, "a change that changed nothing rewrote the file"
