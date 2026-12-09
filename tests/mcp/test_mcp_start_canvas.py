"""``start_canvas``: it starts this project's canvas once, and never another project's.

The start test runs the real ``wfc canvas`` process on a free port and talks
to it over real HTTP; the process is killed at teardown.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import psutil
import pytest
from axiom_annotations import workflow

from tests.mcp.harness import free_port, run_session, server_for, text_of
from wfc import layout


def _kill_canvases_on(port: int) -> None:
    """Kill every process this test started that serves *port*, and its children."""
    for child in psutil.Process(os.getpid()).children(recursive=True):
        try:
            if str(port) not in " ".join(child.cmdline()):
                continue
            for proc in [*child.children(recursive=True), child]:
                proc.kill()
        except psutil.NoSuchProcess:
            continue


@pytest.fixture
def canvas_port(monkeypatch):
    """A free port named by ``WFC_CANVAS_URL``; any canvas started on it is killed after."""
    port = free_port()
    monkeypatch.setenv("WFC_CANVAS_URL", f"http://127.0.0.1:{port}")
    yield port
    _kill_canvases_on(port)


@workflow(purpose="Two start_canvas calls at once start one canvas; the other call finds it "
                  "running, and the next call reaches it")
def test_two_start_calls_at_once_start_one_canvas(tmp_project, canvas_port):
    async def scenario(client):
        both = await asyncio.gather(client.call_tool("start_canvas", {}),
                                    client.call_tool("start_canvas", {}))
        return both, await client.call_tool("info", {})

    (first, second), info = run_session(server_for(tmp_project), scenario)
    texts = sorted([text_of(first), text_of(second)])
    assert not first.is_error and not second.is_error, texts
    url = f"http://127.0.0.1:{canvas_port}"
    assert texts[0].startswith(f"Started the canvas for this project at {url}"), texts
    assert texts[1] == f"The canvas for this project is already running at {url}.", texts
    assert not info.is_error, text_of(info)
    assert "serving this project" in text_of(info)
    assert layout.canvas_log_path(Path(tmp_project)).is_file()


def _canvas_command_on(port: int) -> list[str]:
    """The command line of the canvas process this test started on *port*."""
    for child in psutil.Process(os.getpid()).children(recursive=True):
        try:
            argv = child.cmdline()
        except psutil.NoSuchProcess:
            continue
        if "canvas" in argv and str(port) in argv:
            return argv
    return []


@workflow(purpose="The canvas wfc-mcp starts is told not to open a browser (wfc-mcp opens "
                  "it itself) and to keep the server's own log, which its log file holds")
def test_the_canvas_wfc_mcp_starts_opens_no_browser_and_keeps_its_log(tmp_project,
                                                                     canvas_port):
    result = run_session(server_for(tmp_project), lambda c: c.call_tool("start_canvas", {}))
    assert not result.is_error, text_of(result)

    argv = _canvas_command_on(canvas_port)
    assert "--no-open" in argv and "--verbose" in argv, argv
    log = layout.canvas_log_path(Path(tmp_project)).read_text(encoding="utf-8",
                                                              errors="replace")
    assert "Uvicorn running on" in log, log


@workflow(purpose="start_canvas refuses a port that serves another project, naming both, "
                  "and starts nothing")
def test_start_canvas_refuses_a_port_serving_another_project(canvas_client, tmp_project,
                                                             tmp_path, monkeypatch):
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    ours = tmp_path / "ours"
    ours.mkdir()
    result = run_session(server_for(ours, canvas_client.app),
                         lambda c: c.call_tool("start_canvas", {}))
    text = text_of(result)
    assert result.is_error
    assert str(Path(tmp_project).resolve()) in text and str(ours) in text
    assert not layout.canvas_log_path(ours).exists()
