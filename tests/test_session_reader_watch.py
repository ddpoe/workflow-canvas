"""Run and sample lookups come back by themselves once.

Test plan row X12 (US-6). While a session's container runs, the session
entry watches its read service: a service that has ended is started again
once, silently, on the same address, port and token, so the container's
variables stay true; a second end, or a restart that cannot listen, prints
one plain line and a cause line once, and wfc stops trying. The session goes
on, and the service is stopped when the launch returns.

The project is built through the scenario harness; the container launch is
stubbed at the dev loop's subprocess call and does its work while the
launch is in progress; the service is real, on a real socket, recorded by
the registered spy ``spy_read_services`` and ended through its own
``stop()`` (its serving thread ends, as when serving fails). Does not prove:
what makes a real service end (nothing observed does in the suite).
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes import spy_read_services
from tests.fixtures.fakes.docker import container_variables, stub_dev_loop_launch
from wfc.cli import cli_main
from wfc.execution.session import LOOKUPS_STOPPED, READER_WATCH_INTERVAL

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_WAIT_S = 20 * READER_WATCH_INTERVAL


def _variables(argv: list[str]) -> dict[str, str]:
    return dict(argv[i + 1].split("=", 1) for i, f in enumerate(argv)
                if f == "-e" and "=" in argv[i + 1])


def _answers(port: int, token: str) -> bool:
    """Whether the ``samples`` query with *token* gets a 200 on *port*."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/query", method="POST",
        data=json.dumps({"query": "samples"}).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Wfc-Token": token})
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _until(check, seconds: float = _WAIT_S) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


def _refuses(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(5)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _no_thread(name: str) -> bool:
    return not any(t.name == name and t.is_alive() for t in threading.enumerate())


@workflow(purpose="X12: during a session the read service is ended: a request "
                  "to the same port with the same token is answered again and "
                  "nothing is printed; ended again: one plain line and a cause "
                  "line, no third start, the launch still returns the "
                  "container's code and the port is closed after")
def test_lookups_come_back_by_themselves_once(tmp_project, monkeypatch, capsys):
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    services = spy_read_services(monkeypatch)
    seen: dict = {}

    def launch(argv):
        variables = container_variables(argv, client_envs[-1])
        port, token = urlsplit(variables["WFC_READER_URL"]).port, variables["WFC_READER_TOKEN"]
        seen["port"] = port
        seen["first"] = _answers(port, token)
        capsys.readouterr()
        口 = Step(step_num=1, name="The service ends once",
                 purpose="It answers again on the same port and token; nothing printed")
        services[0].stop()
        seen["again"] = _until(lambda: _answers(port, token))
        seen["quiet"] = capsys.readouterr().err
        口 = Step(step_num=2, name="It ends a second time",
                 purpose="One plain line and a cause line; no third start")
        services[-1].stop()
        time.sleep(4 * READER_WATCH_INTERVAL)
        seen["said"] = capsys.readouterr().err.splitlines()
        seen["starts"] = len(services)
        return 7

    client_envs = stub_dev_loop_launch(monkeypatch, launch)
    assert cli_main(["shell", "--env", scenario.env_name]) == 7
    assert seen["first"] and seen["again"], seen
    assert seen["quiet"] == ""
    lines = seen["said"]
    assert lines.count(LOOKUPS_STOPPED) == 1, lines
    causes = [line for line in lines if line.startswith("Cause:")]
    assert len(causes) == 1 and "a second time" in causes[0], lines
    assert lines.index(causes[0]) == lines.index(LOOKUPS_STOPPED) + 1
    assert seen["starts"] == 2
    口 = Step(step_num=3, name="After the launch returns",
             purpose="The port refuses; the watch and the service are gone; "
                     "nothing more is said")
    assert _refuses(seen["port"])
    assert _no_thread("wfc-session-read-service") and _no_thread("wfc-session-reader-watch")
    assert LOOKUPS_STOPPED not in capsys.readouterr().err


def test_a_restart_that_cannot_listen_says_so_once(tmp_project, monkeypatch, capsys):
    """X12: the port taken by another listener: the line once, no restart, the session goes on."""
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    services = spy_read_services(monkeypatch)
    taker = socket.socket()

    def launch(argv):
        port = urlsplit(_variables(argv)["WFC_READER_URL"]).port
        services[0].stop()
        taker.bind(("127.0.0.1", port))
        taker.listen()
        time.sleep(4 * READER_WATCH_INTERVAL)
        return 5

    stub_dev_loop_launch(monkeypatch, launch)
    try:
        assert cli_main(["shell", "--env", scenario.env_name]) == 5
    finally:
        taker.close()
    lines = capsys.readouterr().err.splitlines()
    assert lines.count(LOOKUPS_STOPPED) == 1, lines
    (cause,) = [line for line in lines if line.startswith("Cause:")]
    assert "could not listen there again" in cause
    assert len(services) == 1
