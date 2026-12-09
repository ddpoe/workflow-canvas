"""Unit tests for wfc_client's reader: where it runs, the project it finds, the protocol it knows.

Pure stdlib; no wfc, no database built by wfc. The reader over a real
project, compared with wfc's Storage, is in the host suite
(``tests/test_client_reader.py``).
"""

import json

import pytest
from axiom_annotations import workflow

import wfc_client as wfc
from wfc_client import reader
from wfc_client.reader import FileSource, ReaderError, ServiceSource, connect, reader_mode

_STEP = {"WFC_RUN_DIR": "/work/.wfc/runs/7"}
_SESSION = {"WFC_PROJECT_ROOT": "/work", "WFC_CACHE_DIR": "/cache"}


@workflow(purpose="The reader's three-way choice is a pure decision on the "
                  "environment: both session path variables mean a session "
                  "(a wired session's step variables too), a run folder alone "
                  "means a recorded step, anything else the host, where a lone "
                  "project variable is wfc's own root override")
@pytest.mark.parametrize("environ, mode", [
    ({}, "host"),
    ({"WFC_PROJECT_ROOT": "/p"}, "host"),
    (_SESSION, "session"),
    ({**_SESSION, "WFC_READER_URL": "http://h:1", "WFC_READER_TOKEN": "t"}, "session"),
    ({**_SESSION, **_STEP}, "session"),
    (_STEP, "step"),
    ({**_STEP, "WFC_PROJECT_ROOT": "/p"}, "step"),
])
def test_where_the_reader_runs_is_decided_by_the_variables(environ, mode):
    assert reader_mode(environ) == mode


def _clear(monkeypatch):
    for name in ("WFC_PROJECT_ROOT", "WFC_CACHE_DIR", "WFC_RUN_DIR",
                 "WFC_READER_URL", "WFC_READER_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def test_connect_outside_a_project_names_the_marker(tmp_path, monkeypatch):
    _clear(monkeypatch)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ReaderError) as refused:
        connect()
    assert refused.value.kind == "no-project"
    assert ".wfc/wf-canvas.toml" in str(refused.value)
    with pytest.raises(ReaderError, match="no-project|No wfc project"):
        connect(tmp_path)


def test_connect_in_a_recorded_step_refuses_naming_declared_inputs(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("WFC_RUN_DIR", "/work/.wfc/runs/7")
    with pytest.raises(ReaderError) as refused:
        connect()
    assert refused.value.kind == "recorded-step"
    assert "declared inputs" in str(refused.value)


def test_a_session_without_its_service_connects_and_refuses_at_the_first_read(monkeypatch):
    _clear(monkeypatch)
    for name, value in _SESSION.items():
        monkeypatch.setenv(name, value)
    project = connect()
    assert project.mode == "session"
    assert "this session's wfc, live" in repr(project)
    with pytest.raises(ReaderError) as refused:
        project.samples()
    assert refused.value.kind == "no-service"


@pytest.mark.parametrize("answer", [
    {"protocol": 2, "query": "samples", "rows": []},
    {"protocol": 2, "error": {"kind": "internal", "message": "x"}},
])
def test_an_answer_in_a_newer_format_is_refused_naming_an_upgrade(answer):
    with pytest.raises(ReaderError) as refused:
        ServiceSource._answer("samples", 200, json.dumps(answer).encode())
    assert refused.value.kind == "protocol"
    assert "older than the wfc that started this session" in str(refused.value)
    assert "`pip install --upgrade wfc-client`" in str(refused.value)
    assert str(refused.value).splitlines()[-1] == (
        "Cause: wfc answered in format 2; this wfc-client reads format 1.")


@pytest.mark.parametrize("raw", [
    json.dumps({"protocol": 0, "rows": []}).encode(),
    json.dumps({"rows": []}).encode(),
    b"<html>not an answer</html>",
])
def test_any_other_answer_is_refused_as_a_mismatch_of_releases(raw):
    with pytest.raises(ReaderError) as refused:
        ServiceSource._answer("samples", 200, raw)
    assert refused.value.kind == "protocol"
    assert "to the same release" in str(refused.value)
    cause = str(refused.value).splitlines()[-1]
    assert cause.startswith("Cause: ") and "\n" not in cause


def test_an_unreadable_records_file_on_the_host_names_sqlites_error_and_the_file(tmp_path):
    db = tmp_path / "wfc.db"
    db.write_bytes(b"not a database" * 100)
    with pytest.raises(ReaderError) as refused:
        FileSource(db).rows("samples")
    assert refused.value.kind == "database-unreadable"
    first, cause = str(refused.value).splitlines()
    assert first == ("wfc couldn't read this project's records. Try again; if it keeps "
                     "happening, run `wfc runs` in the project folder on your computer, "
                     "then try again.")
    assert cause.startswith("Cause: ") and str(db) in cause and "not a database" in cause


def test_a_known_protocol_answer_gives_rows_or_a_named_refusal():
    rows = [{"id": 1, "name": "s"}]
    ok = json.dumps({"protocol": 1, "query": "samples", "rows": rows}).encode()
    assert ServiceSource._answer("samples", 200, ok) == rows
    for kind, expected in [("token-refused", "token-refused"),
                           ("database-unreadable", "database-unreadable"),
                           ("unknown-query", "service-refused")]:
        body = json.dumps({"protocol": 1, "error": {"kind": kind, "message": "m",
                                                     "cause": "journal"}}).encode()
        with pytest.raises(ReaderError) as refused:
            ServiceSource._answer("samples", 400, body)
        assert refused.value.kind == expected
    assert refused.value.kind == "service-refused"


def test_the_reader_is_exported_and_its_display_names_the_source(tmp_path, monkeypatch):
    _clear(monkeypatch)
    (tmp_path / ".wfc").mkdir()
    (tmp_path / ".wfc" / "wf-canvas.toml").write_text("")
    project = wfc.connect(tmp_path / ".wfc")
    assert project.project_dir == tmp_path.resolve()
    db = tmp_path.resolve() / ".wfc" / "wfc.db"
    assert repr(project) == f"<wfc project {tmp_path.resolve()}, reading {db}>"
    assert wfc.ReaderError is ReaderError and reader.PROTOCOL == 1
    # The record types the reader hands back are importable from the package too,
    # so a type hint or isinstance check needs no submodule path.
    for name in ("connect", "Project", "ReaderError",
                 "Sample", "Run", "Method", "Draft", "DraftStep"):
        assert getattr(wfc, name) is getattr(reader, name) and name in wfc.__all__
