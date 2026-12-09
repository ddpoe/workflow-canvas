"""``draw`` and ``reopen_lineage`` over the real app, a tab answering on its event stream (US-2).

Each tool is called through the SDK's in-memory client over the real canvas
app; a canvas tab is its event stream (``tests/fixtures/canvas_tabs.py``),
answering a draw as the browser does. A draw waits half its request limit:
the tests that need the bar still showing give the server a short limit.
"""

from __future__ import annotations

import asyncio
import threading

import httpx
import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.canvas_tabs import open_tab
from tests.fixtures.fakes import bind_provider, fake_engine_process, mocked_snakemake
from tests.fixtures.pipeline_verbs import docker_up_project, fit_document, undeclared_slot_document
from tests.fixtures.routes import canvas_client, completed_run
from tests.harness import Scenario, node, selector, wire
from tests.harness.scenario import SELECTOR_ID
from tests.mcp.harness import run_session, server_for, text_of
from wfc.canvas.state import _active_jobs
from wfc.canvas.wfc_provider import WfcProvider
from wfc.mcp.calls import Limits

#: A draw under these waits half a second for the user's answer.
SHORT = Limits(long=1.0)
URL = "http://canvas.test"


@pytest.fixture
def served(tmp_project, monkeypatch):
    """A project with ``fit`` registered (Docker said up), served by the canvas app."""
    project = docker_up_project(tmp_project, monkeypatch, node("fit", inputs=[wire(SELECTOR_ID)]))
    client = canvas_client(project.root, monkeypatch)
    monkeypatch.setenv("WFC_CANVAS_URL", URL)
    return client.app, project.root


def _session(app, root, scenario, **kw):
    """Run ``scenario(client, http)`` with a plain HTTP client to the same app beside it."""
    async def main(client):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url=URL) as http:
            return await scenario(client, http)
    return run_session(server_for(root, app, **kw), main)


@workflow(purpose="draw sends the whole document with the stamp to the active tab and "
                  "returns the user's choice with the Builder's document as it is now, "
                  "saying the user had changed it, and with two tabs open names the tab")
def test_draw_returns_the_users_choice_with_the_current_document(served):
    app, root = served
    drawn = fit_document(name="agent")

    async def scenario(client, http):
        other = await open_tab(app, "tab-b")
        tab = await open_tab(app, "tab-a")
        await http.put("/api/canvas/tabs/tab-b", json={"pipeline": fit_document(name="other"),
                                                       "stamp": "s-b"})
        await http.put("/api/canvas/tabs/tab-a", json={"pipeline": fit_document(name="mine"),
                                                       "stamp": "s-1"})
        call = asyncio.create_task(client.call_tool("draw", {"document": drawn, "stamp": "s-1"}))
        event = await tab.next_event(timeout=30)
        await http.post(f"/api/canvas/draws/{event['drawId']}/answer", json={
            "outcome": "loaded_from_bar", "changed": True, "document": drawn, "stamp": "s-2"})
        result = await asyncio.wait_for(call, 30)
        untouched = other.events.empty()
        await tab.close()
        await other.close()
        return event, result, untouched

    event, result, untouched = _session(app, root, scenario)
    assert (event["source"], event["stamp"], event["document"]) == ("document", "s-1", drawn)
    assert untouched, "the draw reached a tab it was not sent to"
    text = text_of(result)
    assert not result.is_error, text
    assert text.startswith("2 canvas tabs are open. This used tab tab-a")
    assert "The user chose Load" in text and "had changed the Builder since you read it" in text
    assert "Stamp: s-2" in text and '"name": "agent"' in text


@workflow(purpose="A draw the user has not answered within the tool's wait says the bar "
                  "is showing and to read builder later; a stamp-less draw onto an empty "
                  "Builder is allowed, and draw has no argument that skips the bar")
def test_an_unanswered_draw_says_the_bar_is_still_showing(served):
    app, root = served

    async def scenario(client, http):
        tab = await open_tab(app, "tab-a")
        result = await client.call_tool("draw", {"document": fit_document()})
        event = await tab.next_event()
        skip = await client.call_tool("draw", {"document": fit_document(), "wait_seconds": 0})
        tools = {t.name: t for t in (await client.list_tools()).tools}
        await tab.close()
        return result, event, skip, tools["draw"]

    result, event, skip, schema = _session(app, root, scenario, limits=SHORT)
    assert not result.is_error, text_of(result)
    assert "the user has not answered yet" in text_of(result)
    assert "Call builder later" in text_of(result)
    assert event["type"] == "draw" and event["stamp"] is None
    assert skip.is_error and "unknown argument 'wait_seconds'" in text_of(skip)
    assert set(schema.input_schema["properties"]) == {"document", "stamp", "tab"}


@workflow(purpose="draw refuses with no canvas page open (naming start_canvas), with no "
                  "stamp onto a non-empty Builder (naming builder), and a document the "
                  "check refuses, in the check's words; nothing refused reaches the tab")
def test_draw_refusals_reach_no_tab(served):
    app, root = served

    async def scenario(client, http):
        no_page = await client.call_tool("draw", {"document": fit_document()})
        tab = await open_tab(app, "tab-a")
        await http.put("/api/canvas/tabs/tab-a", json={"pipeline": fit_document(),
                                                       "stamp": "s-1"})
        stampless = await client.call_tool("draw", {"document": fit_document()})
        refused = await client.call_tool("draw", {"document": undeclared_slot_document(),
                                                  "stamp": "s-1"})
        verdict = (await http.post("/api/workflow/validate",
                                   json=undeclared_slot_document())).json()
        reached = not tab.events.empty()
        await tab.close()
        return no_page, stampless, refused, verdict, reached

    no_page, stampless, refused, verdict, reached = _session(app, root, scenario)
    assert no_page.is_error and "No canvas page is open" in text_of(no_page)
    assert "start_canvas" in text_of(no_page)
    assert stampless.is_error and "sends no stamp" in text_of(stampless)
    assert "Read builder first" in text_of(stampless)
    assert refused.is_error and "check gives the same verdict" in text_of(refused)
    assert all(error in text_of(refused) for error in verdict["errors"]), verdict["errors"]
    assert not reached, "a refused draw reached the tab"


@workflow(purpose="A canvas refusal reaches the agent with each of its reasons on a line of "
                  "its own, as the canvas wrote them: builder naming a tab that is not open "
                  "lists the open tabs; a malformed tab id ends its sentence before the hint")
def test_a_canvas_refusal_reaches_the_agent_with_its_reasons(served):
    app, root = served

    async def scenario(client, http):
        tabs = [await open_tab(app, "tab-a"), await open_tab(app, "tab-b")]
        unknown = await client.call_tool("builder", {"tab": "tab-z"})
        malformed = await client.call_tool("builder", {"tab": "no spaces"})
        for tab in tabs:
            await tab.close()
        return unknown, malformed

    unknown, malformed = _session(app, root, scenario)
    assert unknown.is_error
    # The list says which tabs the agent may name; the hint, not the order, names the active one.
    message = "No open canvas tab has the id tab-z.\n"
    assert message in text_of(unknown), text_of(unknown)
    *listed, hint = text_of(unknown).split(message, 1)[1].split("\n")
    assert sorted(listed) == ["- open tab: tab-a", "- open tab: tab-b"], text_of(unknown)
    assert hint == "Name one of the open tabs, or leave the tab out to use the active one."
    assert malformed.is_error
    assert text_of(malformed).endswith(
        "Not a tab id: 'no spaces'. A tab id is 1-100 letters, digits, '-' or '_'."), \
        text_of(malformed)


@workflow(purpose="reopen_lineage on a pipeline still running: the tab is told to watch it, "
                  "and the result tells the agent, in one sentence, that it still runs and "
                  "status follows it")
def test_reopen_lineage_on_a_running_pipeline_says_it_still_runs(served, monkeypatch):
    app, root = served
    bind_provider(monkeypatch, WfcProvider(str(root)))
    launched, release = threading.Event(), threading.Event()

    def engine_held(argv, **_kwargs):
        launched.set()
        release.wait(30)

    async def scenario(client, http):
        ran = await client.call_tool("run", {"document": fit_document(name="watched"),
                                             "wait_seconds": 0})
        pipeline_id = text_of(ran).split()[1]
        assert await asyncio.to_thread(launched.wait, 20), "the engine never launched"
        tab = await open_tab(app, "tab-a")
        call = asyncio.create_task(client.call_tool("reopen_lineage",
                                                    {"pipeline_id": pipeline_id}))
        sent = asyncio.create_task(tab.next_event(timeout=30))
        await asyncio.wait({call, sent}, return_when=asyncio.FIRST_COMPLETED)
        assert not call.done(), text_of(call.result())
        event = await sent
        await http.post(f"/api/canvas/draws/{event['drawId']}/answer", json={
            "outcome": "loaded_from_bar", "document": fit_document(name="watched"),
            "stamp": "s-2"})
        result = await asyncio.wait_for(call, 30)
        await tab.close()
        return pipeline_id, event, result

    Step(step_num=1, name="Run a pipeline whose engine holds, then reopen it",
         purpose="The engine's launch waits for the test; the pipeline reads running")
    gen_patch, _ = mocked_snakemake(0)
    try:
        with gen_patch, fake_engine_process(only_snakemake=True, launch=engine_held):
            pipeline_id, event, result = _session(app, root, scenario)
    finally:
        release.set()
        for job in list(_active_jobs.values()):
            if job.get("thread") is not None:
                job["thread"].join(timeout=10)
        _active_jobs.clear()

    Step(step_num=2, name="The tab watches it; the agent is told",
         purpose="The draw event says running; the result's notice names the pipeline")
    assert (event["source"], event["pipelineId"], event["running"]) == \
        ("pipeline", pipeline_id, True)
    assert not result.is_error, text_of(result)
    assert f"Pipeline {pipeline_id} is still running" in text_of(result)
    assert f"status with {pipeline_id} follows it" in text_of(result)


@workflow(purpose="reopen_lineage draws a run's lineage through the draw route as "
                  "History's Open lineage reads it, and refuses neither or both ids")
def test_reopen_lineage_draws_a_runs_lineage(tmp_project, monkeypatch):
    chain = Scenario(nodes=[selector(), node("load", inputs=[wire("sel")]),
                            node("filter", inputs=[wire("load")], params={"min": 0.5})],
                     samples=["s1"], pipeline_id="p1", name="lineage")
    completed_run(tmp_project, monkeypatch=monkeypatch, scenario=chain, target="load")
    run = completed_run(tmp_project, monkeypatch=monkeypatch, scenario=chain, target="filter")
    app = canvas_client(tmp_project, monkeypatch).app
    provider = WfcProvider(str(tmp_project))
    provider.load()
    bind_provider(monkeypatch, provider)
    monkeypatch.setenv("WFC_CANVAS_URL", URL)

    async def scenario(client, http):
        tab = await open_tab(app, "tab-a")
        result = await client.call_tool("reopen_lineage", {"run_id": str(run.run_id)})
        event = await tab.next_event()
        neither = await client.call_tool("reopen_lineage", {})
        await tab.close()
        return result, event, neither

    result, event, neither = _session(app, tmp_project, scenario, limits=SHORT)
    assert not result.is_error, text_of(result)
    assert "the user has not answered yet" in text_of(result)
    assert (event["source"], event["runId"]) == ("run", str(run.run_id))
    assert sorted(n["method"] for n in event["document"]["nodes"]
                  if n.get("type") == "method") == ["filter", "load"]
    assert neither.is_error and "exactly one of run_id and pipeline_id" in text_of(neither)
