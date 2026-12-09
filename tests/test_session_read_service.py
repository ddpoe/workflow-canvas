"""The session read service on the host: token, loopback, fixed queries, live reads, stop.

The project is built through production paths (the completed-run route: a
registered sample, a run with an output, a reused result). The service is
asked over real HTTP on the loopback address, as a session's reader asks it.

Declared fixture deviation: the live-read test's writer adds module and
method rows directly through ``write_transaction`` (the production write
path) rather than through registration, so it can commit a two-table pair
many times a second while the service is queried.
"""

from __future__ import annotations

import ast
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow
from sqlalchemy import inspect
from sqlmodel import select

from tests.fixtures.routes import completed_run
from tests.harness.scenario import Behavior
from wfc.execution import session_service
from wfc.execution.session_service import (
    PROTOCOL,
    QUERIES,
    QUERY_PATH,
    TOKEN_HEADER,
    ReadServiceBindError,
    start_read_service,
)
from wfc.persistence import (
    Method,
    Module,
    Run,
    RunOutput,
    Sample,
    get_engine,
    get_session,
    write_transaction,
)

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_SERVICE_THREAD = "wfc-session-read-service"


def _ask(service, payload, *, token: str | None = "right") -> tuple[int, dict]:
    """POST ``payload`` to the service; ``token="right"`` sends the service's own."""
    data = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload
    request = urllib.request.Request(f"{service.url_for()}{QUERY_PATH}", data=data,
                                     method="POST",
                                     headers={"Content-Type": "application/json"})
    if token is not None:
        request.add_header(TOKEN_HEADER, service.token if token == "right" else token)
    try:
        with _OPENER.open(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture
def project(tmp_project, monkeypatch):
    """A project with a sample, a completed run with an output, and a reused result."""
    first = completed_run(tmp_project, monkeypatch=monkeypatch, method="seg", module="mod",
                          sample="s", outputs={"masks": ".txt"},
                          output_files={"masks": "masks.txt"},
                          behavior=Behavior(outputs={"masks": "m\n"}))
    # The same method, sample and params again: a cache hit, an audit row
    # that reuses the first run's result.
    completed_run(tmp_project, monkeypatch=monkeypatch, method="seg", module="mod",
                  sample="s", outputs={"masks": ".txt"},
                  output_files={"masks": "masks.txt"},
                  behavior=Behavior(outputs={"masks": "m\n"}))
    with get_session() as session:
        method = session.exec(select(Method).where(Method.name == "seg")).one()
    return {"root": tmp_project, "run_id": first.run_id, "method_id": method.id}


def _example_params(project) -> dict[str, dict]:
    """Valid parameters for every named query on ``project``."""
    return {
        "columns": {}, "samples": {}, "methods": {},
        "sample": {"name": "s"},
        "run": {"run_id": project["run_id"]},
        "run_outputs": {"run_id": project["run_id"]},
        "runs": {"method_id": project["method_id"], "status": "completed"},
        "methods_named": {"name": "mod.seg"},
        "latest_run": {"method_id": project["method_id"], "sample": "s"},
    }


# ---------------------------------------------------------------------------
# Rows read directly, through the ORM, to compare the service's answers with.
# ---------------------------------------------------------------------------

def _stored(value):
    """An ORM value as SQLite stores it (datetimes as SQLAlchemy writes them)."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S.%f")
    return value


def _served(row: dict) -> dict:
    """A served row with its JSON column decoded."""
    row = dict(row)
    if isinstance(row.get("params"), str):
        row["params"] = json.loads(row["params"])
    return row


def _sample_row(s: Sample) -> dict:
    return {k: _stored(getattr(s, k)) for k in (
        "id", "name", "registered_path", "file_type", "registration_mode",
        "content_hash", "registered_at", "description")}


def _run_row(session, r: Run) -> dict:
    method = session.get(Method, r.method_id)
    module = session.get(Module, method.module_id)
    row = {k: _stored(getattr(r, k)) for k in (
        "id", "method_id", "sample", "status", "pipeline_id", "node_id",
        "started_at", "finished_at", "cache_source_run_id", "params")}
    return {**row, "method": method.name, "module": module.name}


def _output_row(o: RunOutput) -> dict:
    return {k: _stored(getattr(o, k)) for k in (
        "id", "run_id", "slot", "output_name", "artifact_type", "content_hash",
        "integrity_status", "push_status")}


def _method_row(session, m: Method) -> dict:
    return {"id": m.id, "name": m.name, "module": session.get(Module, m.module_id).name,
            "env": m.env}


def _direct_rows(name: str, params: dict) -> list[dict]:
    """What a query should answer, read through the ORM and the inspector."""
    with get_session() as session:
        if name == "columns":
            inspector = inspect(get_engine())
            return [{"table": t, "column": c["name"]}
                    for t in session_service.READ_TABLES for c in inspector.get_columns(t)]
        if name in ("sample", "samples"):
            rows = session.exec(select(Sample).order_by(Sample.name)).all()
            return [_sample_row(s) for s in rows
                    if name == "samples" or s.name == params["name"]]
        if name == "run_outputs":
            rows = session.exec(select(RunOutput).where(RunOutput.run_id == params["run_id"])
                                .order_by(RunOutput.id)).all()
            return [_output_row(o) for o in rows]
        if name in ("methods", "methods_named"):
            rows = [_method_row(session, m) for m in session.exec(select(Method)).all()]
            rows.sort(key=lambda m: (m["module"], m["name"]))
            if name == "methods_named":
                rows = [m for m in rows if params["name"] in
                        (m["name"], f"{m['module']}.{m['name']}")]
            return rows
        runs = session.exec(select(Run).order_by(Run.id)).all()
        if name == "run":
            return [_run_row(session, r) for r in runs if r.id == params["run_id"]]
        if name == "runs":
            return [_run_row(session, r) for r in runs
                    if r.method_id == params["method_id"] and r.status == params["status"]]
        assert name == "latest_run"
        done = [r for r in runs if r.method_id == params["method_id"]
                and r.status == "completed" and r.sample == params["sample"]]
        newest = max(done, key=lambda r: (r.finished_at, r.id))
        return [_run_row(session, newest)]


# ---------------------------------------------------------------------------
# S1: token, loopback, fixed queries, rows
# ---------------------------------------------------------------------------

@workflow(purpose="A request with no token or a wrong one is refused for every "
                  "named query with a message that says nothing about the "
                  "project; the service's own token is answered")
def test_only_a_request_carrying_the_token_is_answered(project):
    with start_read_service(url=None) as service:
        for name, params in _example_params(project).items():
            口 = Step(step_num=1.1, name="No token, wrong token",
                     purpose="Both refused 401 with the protocol number, naming "
                             "neither the project nor the query")
            for token in (None, "wrong", service.token[:-1]):
                status, answer = _ask(service, {"query": name, "params": params},
                                      token=token)
                assert status == 401, (name, token)
                assert answer["protocol"] == PROTOCOL
                assert answer["error"]["kind"] == "token-refused"
                text = json.dumps(answer)
                assert str(project["root"].name) not in text and name not in text

            口 = Step(step_num=1.2, name="The right token",
                     purpose="Answered with rows and the protocol number")
            status, answer = _ask(service, {"query": name, "params": params})
            assert status == 200, answer
            assert answer["protocol"] == PROTOCOL and answer["rows"]
        assert service.token not in repr(service)


def _post_body_late(service, *, token: str, path: str, body: bytes) -> bytes:
    """POST with the body sent well after the headers, as a loaded machine sends it.

    urllib sends the headers and the body in two writes; under load the body
    reaches the service after it has read the headers. Here the pause is
    made long, so the outcome does not depend on the machine's load.
    """
    head = (f"POST {path} HTTP/1.1\r\nHost: {service.host}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
            f"{TOKEN_HEADER}: {token}\r\n\r\n").encode()
    with socket.create_connection((service.host, service.port), timeout=30) as sock:
        sock.sendall(head)
        time.sleep(0.5)
        sock.sendall(body)
        time.sleep(0.5)
        received = []
        while chunk := sock.recv(65536):
            received.append(chunk)
    return b"".join(received)


@pytest.mark.parametrize("token, path, status, kind", [
    ("wrong", QUERY_PATH, 401, "token-refused"),
    ("right", "/elsewhere", 404, "bad-request"),
], ids=["wrong-token", "wrong-path"])
def test_a_refused_request_with_a_body_still_gets_its_refusal(tmp_project, token, path,
                                                              status, kind):
    """A refusal that comes before the body is read reaches the client whole,
    whenever the body arrives: never a reset connection in its place."""
    body = json.dumps({"query": "samples", "params": {},
                       "padding": "x" * (session_service.MAX_REQUEST_BYTES - 100)}).encode()
    assert len(body) <= session_service.MAX_REQUEST_BYTES
    with start_read_service() as service:
        sent = service.token if token == "right" else token
        raw = _post_body_late(service, token=sent, path=path, body=body)
    head, _, payload = raw.partition(b"\r\n\r\n")
    assert head.split(b"\r\n")[0].split()[1] == str(status).encode(), head
    answer = json.loads(payload)
    assert answer["protocol"] == PROTOCOL and answer["error"]["kind"] == kind


@workflow(purpose="The listening socket's address is the loopback address asked "
                  "for; every-interface, empty, non-IP and public addresses are "
                  "refused before anything listens")
def test_it_listens_on_the_address_asked_and_never_every_interface(tmp_project):
    口 = Step(step_num=1, name="Loopback",
             purpose="The bound socket is 127.0.0.1 on a port the OS picked")
    with start_read_service("127.0.0.1") as service:
        assert service._server.socket.getsockname()[0] == "127.0.0.1"
        assert service.port > 0

    口 = Step(step_num=2, name="Refused before listening",
             purpose="No service thread starts for an address the service never binds")
    for host in ("0.0.0.0", "", "::", "localhost", "8.8.8.8"):
        with pytest.raises(ReadServiceBindError):
            start_read_service(host)
    assert not [t for t in threading.enumerate() if t.name == _SERVICE_THREAD]


@workflow(purpose="An unknown query name, an extra or missing parameter, and a "
                  "request carrying SQL (as a key or as the query name) are "
                  "refused with a named kind; nothing but a fixed query runs")
def test_only_fixed_queries_with_their_own_parameters_are_answered(project):
    run_id = project["run_id"]
    with start_read_service() as service:
        cases = [
            ({"query": "drop_everything"}, "unknown-query"),
            ({"query": "SELECT * FROM runs"}, "unknown-query"),
            ({"query": "run", "params": {"run_id": run_id, "extra": 1}}, "unknown-parameter"),
            ({"query": "run", "params": {}}, "missing-parameter"),
            ({"query": "runs", "sql": "DELETE FROM runs"}, "bad-request"),
            ({"query": "run", "params": {"run_id": [run_id]}}, "bad-parameter"),
            (b"not json", "bad-request"),
        ]
        for payload, kind in cases:
            口 = Step(step_num=1.1, name="Refused",
                     purpose="400 naming the kind, with the protocol number")
            status, answer = _ask(service, payload)
            assert (status, answer["error"]["kind"]) == (400, kind), payload
            assert answer["protocol"] == PROTOCOL

        口 = Step(step_num=2, name="Bound, never spliced",
                 purpose="A parameter holding SQL text is a value: it matches "
                         "nothing and the runs are all still there")
        status, answer = _ask(service, {"query": "sample",
                                        "params": {"name": "s'; DELETE FROM runs; --"}})
        assert (status, answer["rows"]) == (200, [])
        assert _ask(service, {"query": "run", "params": {"run_id": run_id}})[1]["rows"]


@workflow(purpose="Each named query's rows equal the rows read from the same "
                  "database directly through the ORM and the schema inspector, "
                  "including the reused result's source id and latest's pick")
def test_each_query_answers_the_rows_the_database_holds(project):
    params = _example_params(project)
    assert set(params) == set(QUERIES), "every query has a case"
    with start_read_service() as service:
        for name, query_params in params.items():
            口 = Step(step_num=1.1, name="Served equals direct",
                     purpose="Same rows, same order, same values")
            status, answer = _ask(service, {"query": name, "params": query_params})
            assert status == 200, answer
            assert [_served(r) for r in answer["rows"]] == _direct_rows(name, query_params), name

        口 = Step(step_num=2, name="The reused result",
                 purpose="The audit row names the run it reused")
        runs = _ask(service, {"query": "runs", "params": {"method_id": project["method_id"]}})[1]
        reused = [r for r in runs["rows"] if r["cache_source_run_id"] is not None]
        assert [r["cache_source_run_id"] for r in reused] == [project["run_id"]]


# ---------------------------------------------------------------------------
# S4: live and consistent, writes nothing
# ---------------------------------------------------------------------------

@workflow(purpose="While a writer commits module+method pairs through "
                  "write_transaction, every answer holds whole pairs and the "
                  "writer records no failure; pairs committed after the service "
                  "started are served; with the writer stopped, queries leave "
                  "the database's bytes unchanged")
def test_answers_are_live_and_one_committed_state(project):
    pairs = 25
    failures: list[BaseException] = []
    done = threading.Event()

    def writer():
        try:
            for i in range(pairs):
                with write_transaction() as session:
                    module = Module(name=f"live_mod_{i}")
                    session.add(module)
                    session.flush()
                    session.add(Method(module_id=module.id, name=f"live_m_{i}", env="byo"))
        except BaseException as exc:  # noqa: BLE001 - recorded, asserted below
            failures.append(exc)
        finally:
            done.set()

    with start_read_service() as service:
        口 = Step(step_num=1, name="Query while the writer commits",
                 purpose="Every answer's live methods each carry their own module")
        thread = threading.Thread(target=writer)
        thread.start()
        answers = 0
        while not done.is_set() or answers < 5:
            status, answer = _ask(service, {"query": "methods"})
            assert status == 200, answer
            for row in answer["rows"]:
                if row["name"].startswith("live_m_"):
                    assert row["module"] == row["name"].replace("live_m_", "live_mod_"), row
            answers += 1
        thread.join()
        assert failures == []

        口 = Step(step_num=2, name="Committed after start, served",
                 purpose="Every pair the writer committed is in the next answer")
        names = {r["name"] for r in _ask(service, {"query": "methods"})[1]["rows"]}
        assert {f"live_m_{i}" for i in range(pairs)} <= names

        口 = Step(step_num=3, name="Reads write nothing",
                 purpose="The file's bytes are the same before and after every "
                         "query runs, and no journal is left beside it")
        db = Path(project["root"]) / ".wfc" / "wfc.db"
        before = db.read_bytes()
        for name, params in _example_params(project).items():
            assert _ask(service, {"query": name, "params": params})[0] == 200
        assert db.read_bytes() == before
        assert not db.with_name("wfc.db-journal").exists()


@pytest.mark.parametrize("content, cause", [
    (None, "unreachable"),
    (b"this is not a database" * 100, "malformed"),
], ids=["missing-file", "garbage-file"])
def test_a_database_it_cannot_read_is_a_named_error_not_an_empty_answer(tmp_path, content,
                                                                         cause):
    db = tmp_path / "wfc.db"
    if content is not None:
        db.write_bytes(content)
    with start_read_service(url=f"sqlite:///{db}") as service:
        status, answer = _ask(service, {"query": "samples"})
    assert status == 503 and "rows" not in answer
    assert answer["protocol"] == PROTOCOL
    assert answer["error"]["kind"] == "database-unreadable"
    assert answer["error"]["cause"] == cause
    # A read never creates the file.
    assert db.exists() == (content is not None)


# ---------------------------------------------------------------------------
# Stop, quiet, imports
# ---------------------------------------------------------------------------

@workflow(purpose="After stop, a connection to the port is refused and no "
                  "service thread is alive; stopping twice is harmless")
def test_after_stop_the_port_is_closed_and_the_thread_ended(tmp_project):
    service = start_read_service()
    port = service.port
    assert service.running
    口 = Step(step_num=1, name="Stop",
             purpose="The port refuses and the serving thread is gone")
    service.stop()
    service.stop()
    assert not service.running
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
    assert not [t for t in threading.enumerate() if t.name == _SERVICE_THREAD]


def test_the_service_prints_nothing_per_request(tmp_project, capfd):
    with start_read_service() as service:
        _ask(service, {"query": "samples"})
        _ask(service, {"query": "samples"}, token=None)
        _ask(service, {"query": "nope"})
        # A connection dropped mid-request.
        with socket.create_connection(("127.0.0.1", service.port), timeout=5) as sock:
            sock.sendall(b"POST /query HTTP/1.0\r\nContent-Length: 10\r\n")
    out, err = capfd.readouterr()
    assert (out, err) == ("", "")


def _imports(path: Path) -> set[str]:
    """Every module a file imports, deferred imports included, made absolute."""
    package = "wfc.execution"
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                found.add(f"{base}.{node.module}" if node.module else base)
            else:
                found.add(node.module)
    return found


def test_the_service_imports_nothing_of_the_canvas():
    """Its imports are the standard library, the marker package, and wfc's
    Persistence, Layout and Contracts; nothing from wfc.canvas."""
    imports = _imports(Path(session_service.__file__))
    allowed_wfc = ("wfc.persistence", "wfc.layout", "wfc.contracts")
    for name in imports:
        top = name.split(".")[0]
        if top == "wfc":
            assert name.startswith(allowed_wfc), name
        else:
            assert top in sys.stdlib_module_names or top in ("__future__", "axiom_annotations"), name
    assert not any(name.startswith("wfc.canvas") for name in imports)


def test_an_unexpected_failure_is_logged_at_debug_and_never_printed(
        project, caplog, capfd):
    """A failure no refusal names is answered 500 and kept at debug level, traceback included."""
    from sqlalchemy import text

    # Declared deviation: a hand edit left bytes in a sample's description,
    # which no wfc write stores; its answer cannot be written as JSON.
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE samples SET description = X'00FF' WHERE name = 's'"))
    capfd.readouterr()
    with caplog.at_level("DEBUG", logger=session_service.__name__):
        with start_read_service() as service:
            status, answer = _ask(service, {"query": "samples", "params": {}})
    assert status == 500 and answer["error"]["kind"] == "internal"
    records = [r for r in caplog.records if r.name == session_service.__name__]
    assert [r.levelname for r in records] == ["DEBUG"]
    assert records[0].exc_info and "not JSON serializable" in str(records[0].exc_info[1])
    out, err = capfd.readouterr()
    assert out == "" and err == ""
