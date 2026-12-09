"""``wfc canvas`` and ``wfc demo`` print one link once the canvas answers.

The server run is replaced at its seam (``uvicorn.run``) by one that answers
the canvas's status request on a real socket, naming a project; the browser
opener records the link instead of opening it. What is asserted is what the
user sees: the line before the canvas answers, the one banner, the browser
opened once (or not), the line at exit, and how quiet the server is told to
be.
"""

from __future__ import annotations

import socket

from axiom_annotations import Step, workflow

from tests.fixtures.fakes import stub_browser_open, stub_server_bind
from wfc.cli import cli_main

#: The banner's lines that do not depend on the link or the browser.
_READY = "The wfc canvas is ready:"
_LOCAL = "127.0.0.1 means this computer: the link works only here."
_KEEP = "Keep this window open while you use the canvas. Press Ctrl+C here to stop it."


def _free_port() -> int:
    """A port nothing listens on at the moment."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _canvas(tmp_project, port: int, *flags: str) -> int:
    return cli_main(["canvas", "--project-root", str(tmp_project), "--port", str(port),
                     *flags])


@workflow(
    purpose="wfc canvas prints a starting line, then one banner with the link once the "
            "canvas answers for this project and opens the browser on that link once; "
            "--no-open opens nothing and says to open the link; a canvas answering for "
            "another project gets no banner; the server's startup and request lines are "
            "off unless --verbose",
    inputs="A project, and a stand-in server that answers the status request",
    outputs="What wfc canvas prints, the links the browser was asked to open, and the "
            "server's log settings",
)
def test_wfc_canvas_prints_one_banner_once_it_answers(tmp_project, tmp_path, monkeypatch,
                                                      capsys):
    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened)

    口 = Step(step_num=1, name="The canvas answers for this project",
             purpose="The banner names the one link and the browser is opened on it once",
             critical="Nothing is printed about the server itself: no startup lines, "
                      "no request lines")
    started: list = []
    stub_server_bind(monkeypatch, started=started, answers=str(tmp_project))
    port = _free_port()
    assert _canvas(tmp_project, port) == 0

    link = f"http://127.0.0.1:{port}"
    out = capsys.readouterr().out
    assert out == (f"Starting the wfc canvas for {tmp_project} ...\n"
                   f"{_READY}\n\n  {link}\n\n"
                   f"It is open in your browser. {_LOCAL}\n{_KEEP}\n"
                   "The wfc canvas stopped.\n")
    assert opened == [link]
    _, kwargs = started[0]
    assert (kwargs["log_level"], kwargs["access_log"]) == ("warning", False)

    口 = Step(step_num=2, name="--no-open",
             purpose="The banner says to open the link; the browser is not opened")
    opened.clear()
    started.clear()
    port = _free_port()
    assert _canvas(tmp_project, port, "--no-open") == 0

    out = capsys.readouterr().out
    assert out.count(_READY) == 1
    assert f"Open the link in your browser. {_LOCAL}" in out
    assert "It is open in your browser" not in out
    assert opened == []

    口 = Step(step_num=3, name="Another project answers on the port",
             purpose="What answers is not this project's canvas: no banner, no browser",
             critical="The user is never sent to another project's canvas")
    other = tmp_path / "other"
    other.mkdir()
    stub_server_bind(monkeypatch, started=started, answers=str(other))
    assert _canvas(tmp_project, _free_port()) == 0

    out = capsys.readouterr().out
    assert _READY not in out and "stopped" not in out
    assert opened == []

    口 = Step(step_num=4, name="--verbose",
             purpose="The server is started with its own log settings, as before quiet "
                     "was the default")
    started.clear()
    stub_server_bind(monkeypatch, started=started)
    assert _canvas(tmp_project, _free_port(), "--verbose", "--no-open") == 0

    _, kwargs = started[0]
    assert "log_level" not in kwargs and "access_log" not in kwargs


def test_a_host_other_than_this_computer_swaps_the_banner_sentence(tmp_project, monkeypatch,
                                                                   capsys):
    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened, result=False)
    stub_server_bind(monkeypatch, started=[], answers=str(tmp_project))
    port = _free_port()

    assert _canvas(tmp_project, port, "--host", "0.0.0.0") == 0

    out = capsys.readouterr().out
    assert f"  http://127.0.0.1:{port}\n" in out
    # The browser could not be opened: the banner says to open the link.
    assert ("Open the link in your browser. Other computers that can reach this one "
            "can open it too (--host 0.0.0.0).") in out
    assert _LOCAL not in out
    assert opened == [f"http://127.0.0.1:{port}"]


@workflow(
    purpose="wfc demo's serve goes through the same wait: one banner with the demo's own "
            "link, opened in the browser once the canvas answers",
)
def test_the_demo_serve_opens_its_own_link_once_the_canvas_answers(tmp_project, monkeypatch,
                                                                   capsys):
    from wfc.demo import scaffold

    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened)
    stub_server_bind(monkeypatch, started=[], answers=str(tmp_project))
    port = _free_port()

    assert scaffold._serve(tmp_project, port=port, no_open=False) == 0

    link = f"http://127.0.0.1:{port}/?pipeline=demo"
    out = capsys.readouterr().out
    assert out.count(_READY) == 1 and f"  {link}\n" in out
    assert opened == [link]
