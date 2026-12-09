"""The canvas's address record, ``.wfc/canvas.json``.

``wfc canvas`` (and ``wfc demo``, through the same ``serve_canvas``) writes
the record while it serves and removes it on a clean exit; a record whose
process is gone reads as no record.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

from axiom_annotations import workflow

from wfc import layout
from wfc.canvas.address_record import (
    canvas_url,
    read_canvas_record,
    write_canvas_record,
)
from wfc.cli import cli_main


@workflow(
    purpose="wfc canvas records its url, process and project in .wfc/canvas.json "
            "while it serves, and the record is gone once the server stops",
)
def test_wfc_canvas_writes_the_record_while_serving_and_removes_it(
    tmp_project, monkeypatch
):
    from tests.fixtures.fakes import stub_server_bind

    started: list = []
    seen: dict = {}

    def while_serving():
        seen["record"] = json.loads(
            layout.canvas_record_path(tmp_project).read_text(encoding="utf-8"))
        seen["live"] = read_canvas_record(tmp_project)

    stub_server_bind(monkeypatch, started=started, during=while_serving)
    code = cli_main(["canvas", "--project-root", str(tmp_project), "--port", "8599"])

    assert code == 0
    assert len(started) == 1
    args, kwargs = started[0]
    assert (args[0], kwargs["host"], kwargs["port"]) == (
        "wfc.canvas.server:app", "127.0.0.1", 8599)
    assert seen["record"]["url"] == "http://127.0.0.1:8599"
    assert seen["record"]["pid"] == os.getpid()
    assert seen["record"]["projectRoot"] == str(tmp_project)
    assert seen["live"] is not None and seen["live"].url == "http://127.0.0.1:8599"
    assert not layout.canvas_record_path(tmp_project).exists()


def _record_of_another_live_process(tmp_project, processes) -> dict:
    """Write a canvas record naming a live process other than this one."""
    from wfc.storage.lock_file import process_identity

    live = processes()
    path = layout.canvas_record_path(tmp_project)
    write_canvas_record(tmp_project, "http://127.0.0.1:8500")
    first = {**json.loads(path.read_text(encoding="utf-8")),
             **process_identity(live.pid).to_json()}
    path.write_text(json.dumps(first), encoding="utf-8")
    assert read_canvas_record(tmp_project) is not None
    return first


@workflow(
    purpose="A second wfc canvas start whose bind fails, in a project whose canvas "
            "still runs, leaves the running canvas's record in place",
)
def test_a_second_canvas_start_leaves_the_live_canvas_record(
    tmp_project, monkeypatch, processes
):
    import pytest

    from tests.fixtures.fakes import stub_server_bind

    first = _record_of_another_live_process(tmp_project, processes)
    path = layout.canvas_record_path(tmp_project)

    def bind_fails():
        # uvicorn.run exits the process when the port is taken.
        raise SystemExit(3)

    started: list = []
    stub_server_bind(monkeypatch, started=started, during=bind_fails)
    with pytest.raises(SystemExit):
        cli_main(["canvas", "--project-root", str(tmp_project), "--port", "8500"])

    assert len(started) == 1
    assert json.loads(path.read_text(encoding="utf-8")) == first


@workflow(
    purpose="A second wfc canvas start on another port serves as before, says the "
            "address record still names the first canvas, and leaves that record "
            "in place while it serves and after it stops",
)
def test_a_second_canvas_on_another_port_serves_and_keeps_the_first_record(
    tmp_project, monkeypatch, processes, capsys
):
    from tests.fixtures.fakes import stub_server_bind

    first = _record_of_another_live_process(tmp_project, processes)
    path = layout.canvas_record_path(tmp_project)
    seen: dict = {}

    def while_serving():
        seen["record"] = json.loads(path.read_text(encoding="utf-8"))

    started: list = []
    stub_server_bind(monkeypatch, started=started, during=while_serving)
    code = cli_main(["canvas", "--project-root", str(tmp_project), "--port", "8600"])

    assert code == 0
    assert [kwargs["port"] for _, kwargs in started] == [8600]
    assert seen["record"] == first
    assert json.loads(path.read_text(encoding="utf-8")) == first
    assert ("address record still names the canvas at http://127.0.0.1:8500"
            in capsys.readouterr().out)


@workflow(
    purpose="A record left behind by a process that has ended, or whose pid now "
            "names another process, counts as no record",
)
def test_a_record_whose_process_is_gone_counts_as_absent(tmp_project):
    path = layout.canvas_record_path(tmp_project)
    assert read_canvas_record(tmp_project) is None

    write_canvas_record(tmp_project, "http://127.0.0.1:8500")
    assert read_canvas_record(tmp_project) is not None

    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait()
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "pid": ended.pid}), encoding="utf-8")
    assert read_canvas_record(tmp_project) is None

    # This process's pid, but another creation time: a reused pid.
    path.write_text(json.dumps({**data, "created": 1.0}), encoding="utf-8")
    assert read_canvas_record(tmp_project) is None

    path.write_text("not json", encoding="utf-8")
    assert read_canvas_record(tmp_project) is None


def test_a_wildcard_host_is_recorded_as_loopback():
    assert canvas_url("0.0.0.0", 8500) == "http://127.0.0.1:8500"
    assert canvas_url("::", 8500) == "http://[::1]:8500"
    assert canvas_url("192.168.1.5", 9000) == "http://192.168.1.5:9000"
