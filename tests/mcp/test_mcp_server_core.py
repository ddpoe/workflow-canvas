"""wfc-mcp's core: finding the canvas, deadlines, refusals, plain results.

Every test drives the server through the SDK's in-memory ``Client``, over
the harness in :mod:`tests.mcp.harness`.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from axiom_annotations import workflow

from tests.mcp.harness import FAST, WrappedCanvas, free_port, run_session, server_for, text_of
from wfc import layout
from wfc.mcp import build_server
from wfc.mcp.calls import Limits
from wfc.mcp.canvas import refusal_body_text


@workflow(purpose="info over the real canvas names the project, the canvas address and its source")
def test_info_reaches_this_projects_canvas(canvas_client, tmp_project, monkeypatch):
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    result = run_session(server_for(tmp_project, canvas_client.app),
                      lambda c: c.call_tool("info", {}))
    text = text_of(result)
    assert not result.is_error, text
    assert str(Path(tmp_project).resolve()) in text
    assert "http://canvas.test (from WFC_CANVAS_URL), serving this project" in text


@workflow(purpose="Without WFC_CANVAS_URL the canvas record's address is used")
def test_the_canvas_record_names_the_address(canvas_client, tmp_project, monkeypatch):
    monkeypatch.delenv("WFC_CANVAS_URL", raising=False)
    record = layout.canvas_record_path(Path(tmp_project))
    record.write_text(json.dumps({"url": "http://recorded.test", "pid": 1,
                                  "projectRoot": str(tmp_project)}), encoding="utf-8")
    result = run_session(server_for(tmp_project, canvas_client.app),
                      lambda c: c.call_tool("info", {}))
    assert "http://recorded.test (from the canvas record)" in text_of(result)


@workflow(purpose="A canvas serving another project is refused, naming both projects, and "
                  "sends the agent to the user, who stops it or gives this project its own "
                  "port in wfc-mcp's configuration; only then does the agent call "
                  "start_canvas (case 6)")
def test_a_canvas_serving_another_project_is_refused(canvas_client, tmp_project, tmp_path,
                                                     monkeypatch):
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    ours = tmp_path / "ours"
    ours.mkdir()
    result = run_session(server_for(ours, canvas_client.app), lambda c: c.call_tool("info", {}))
    text = text_of(result)
    theirs = str(Path(tmp_project).resolve())
    assert result.is_error
    assert theirs in text and str(ours) in text
    assert text.endswith(f"Tell the user the canvas at http://canvas.test serves {theirs}: "
                         f"they can stop it, or give this project its own port with "
                         f"WFC_CANVAS_URL in wfc-mcp's MCP configuration and restart wfc-mcp; "
                         f"when they have, call start_canvas."), text


@workflow(purpose="With the canvas down a call is refused naming start_canvas (case 6)")
def test_a_canvas_that_is_down_is_refused_naming_start_canvas(tmp_project, monkeypatch):
    url = f"http://127.0.0.1:{free_port()}"
    monkeypatch.setenv("WFC_CANVAS_URL", url)
    result = run_session(server_for(tmp_project), lambda c: c.call_tool("info", {}))
    text = text_of(result)
    assert result.is_error
    assert url in text and "start_canvas" in text


def test_no_project_is_refused_naming_project_root():
    server = build_server(None, root_error="no marker here.", open_browser=False)
    text = text_of(run_session(server, lambda c: c.call_tool("info", {})))
    assert "no marker here." in text and "--project-root" in text


@workflow(purpose="A canvas that never answers gives a timeout naming method, path and limit "
                  "within the deadline (case 2)")
def test_a_canvas_that_never_answers_times_out_within_the_deadline(canvas_client, tmp_project,
                                                                   monkeypatch):
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    app = WrappedCanvas(canvas_client.app, stall={"/api/wfc/status"})
    started = time.monotonic()
    result = run_session(server_for(tmp_project, app, limits=FAST),
                      lambda c: c.call_tool("info", {}))
    elapsed = time.monotonic() - started
    text = text_of(result)
    assert result.is_error
    assert "GET /api/wfc/status" in text and "0.6 s" in text
    assert elapsed < FAST.read + FAST.margin + 1.0


@workflow(purpose="While one call is stalled another call is answered (case 3)")
def test_other_calls_are_answered_while_one_is_stalled(canvas_client, tmp_project, monkeypatch):
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    app = WrappedCanvas(canvas_client.app, stall={"/api/wfc/status"}, stall_first=True)

    async def scenario(client):
        finished = {}

        async def call(name):
            result = await client.call_tool("info", {})
            finished[name] = time.monotonic()
            return result

        first = asyncio.create_task(call("stalled"))
        await asyncio.sleep(0.05)
        second = await call("answered")
        return await first, second, finished

    stalled, answered, finished = run_session(
        server_for(tmp_project, app, limits=Limits(read=2.0, margin=1.0)), scenario)
    assert stalled.is_error and "GET /api/wfc/status" in text_of(stalled)
    assert not answered.is_error, text_of(answered)
    assert finished["answered"] < finished["stalled"]


def test_a_failing_canvas_is_refused_saying_what_answered(canvas_client, tmp_project,
                                                          monkeypatch):
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    app = WrappedCanvas(canvas_client.app, fail={"/api/wfc/status"})
    text = text_of(run_session(server_for(tmp_project, app), lambda c: c.call_tool("info", {})))
    # What answers is the user's to stop or re-point: wfc-mcp reads WFC_CANVAS_URL
    # from its own environment, which only its configuration and a restart change.
    assert text.endswith("(HTTP 500). Ask the user to stop what answers at "
                         "http://canvas.test, or to point WFC_CANVAS_URL in wfc-mcp's MCP "
                         "configuration at this project's canvas and restart wfc-mcp; when "
                         "they have, call start_canvas."), text


def test_a_refusal_repeats_no_reason_its_message_holds_but_keeps_a_shorter_one():
    # "Run 3" sits inside "Run 33" but is not held there: it is another run.
    body = {"message": "Run 33 failed: its input is missing.\nrun 7 failed.", "hint": "Fix it.",
            "reasons": ["its input is missing", "Run 3", "run 7 failed.",
                        "its input is missing"],
            "refusals": [{"message": "Run 33"}, {"message": "Run 3"}]}
    text = refusal_body_text("POST", "/api/x", 409, body)
    assert text == "Run 33 failed: its input is missing.\nrun 7 failed.\n- Run 3\nFix it."


@workflow(purpose="Every tool refuses an unknown argument by name (case 4)")
def test_every_tool_refuses_an_unknown_argument_by_name(tmp_project):
    server = server_for(tmp_project)

    async def scenario(client):
        tools = (await client.list_tools()).tools
        return {t.name: await client.call_tool(t.name, {"bogus": 1}) for t in tools}

    results = run_session(server, scenario)
    assert results
    for name, result in results.items():
        assert result.is_error
        assert f"Error executing tool {name}: unknown argument 'bogus'" in text_of(result)


@workflow(purpose="Every result is plain text with no structured copy (case 5)")
def test_results_are_plain_text_with_no_structured_copy(tmp_project):
    server = server_for(tmp_project)

    async def scenario(client):
        return (await client.list_tools()).tools, await client.call_tool("guide", {})

    tools, result = run_session(server, scenario)
    assert all(t.output_schema is None for t in tools)
    assert result.structured_content is None
    assert result.content[0].type == "text"
    assert "- info:" in text_of(result)


def test_each_call_logs_start_and_its_end_with_status_and_duration(canvas_client, tmp_project,
                                                                   monkeypatch, caplog):
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    caplog.set_level("INFO", logger="wfc.mcp")
    run_session(server_for(tmp_project, canvas_client.app), lambda c: c.call_tool("info", {}))
    lines = [r.getMessage() for r in caplog.records if r.name == "wfc.mcp"]
    assert "call info start" in lines
    assert any(line.startswith("call info done status=200 in ") for line in lines)
