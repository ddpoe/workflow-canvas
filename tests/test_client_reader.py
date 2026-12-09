"""wfc-client's reader over a real project, compared with Storage's answers on it.

Test plan rows: cases 8, 9, 11, A2, A3 (each in both modes, host and
session) and S4, S5, S6, S8. The project is built through production paths:
the completed-run route, the real archive pass, a real cache, registration's
read copy. Session mode uses a real read service on the loopback address,
with the session's variables set as a launch sets them but pointing at host
folders (the cache and project variables); one row goes through a real
session launch with the container launch stubbed.

Declared fixture deviations:

- ``_drop_slot`` clears one output record's slot through
  ``write_transaction``: production never writes such a record, and it is
  the malformed record both readers must refuse.
- ``_edit_output`` changes a pre-archive output's bytes in its run archive,
  as a user's edit would, so Storage's location rule marks the row changed.
- ``_Peer`` is a loopback listener that is not wfc (rows X15, X16): it drops
  each connection at once, holds it unanswered, or answers fixed bytes, and
  counts the connections it took. It stands for a session's wfc that has
  gone, hangs, or is another release; the reader talks to it over a real
  socket.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from axiom_annotations import Step, workflow
from sqlmodel import select

import wfc_client
from tests.fixtures.fakes.docker import (
    container_variables,
    stub_dev_loop_launch,
    stub_docker_image_content,
    stub_docker_image_inspect,
)
from tests.fixtures.fakes.readiness import stub_readiness_probes
from tests.fixtures.routes import completed_run
from tests.fixtures.schema_snapshots import build_release_database, seed_sql
from tests.harness.scenario import Behavior
from wfc import layout
from wfc.cli import cli_main
from wfc.execution import session_service
from wfc.execution.session_service import start_read_service
from wfc.persistence import (
    Method,
    RunOutput,
    Sample,
    bootstrap_engine,
    get_session,
    write_transaction,
)
from wfc.storage import (
    MalformedEntryError,
    MalformedRecordError,
    NotArchivedError,
    NotInCacheError,
    UnknownOutputError,
    UnknownRunError,
    archive_outputs,
    output_location,
    resolve_output,
    sample_read_copy,
)
from wfc_client import reader as client_reader

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_READER_VARS = ("WFC_PROJECT_ROOT", "WFC_CACHE_DIR", "WFC_READER_URL",
                "WFC_READER_TOKEN", "WFC_RUN_DIR", "WFC_SESSION_RELAUNCH")

#: Storage's refusals, by the kind the reader names the same refusal.
_STORAGE_KINDS = {UnknownRunError: "unknown-run", UnknownOutputError: "unknown-output",
                  MalformedRecordError: "malformed-record",
                  NotArchivedError: "not-archived", NotInCacheError: "not-here",
                  MalformedEntryError: "malformed-entry"}


# ---------------------------------------------------------------------------
# The project and the two modes
# ---------------------------------------------------------------------------

@pytest.fixture
def project(tmp_project, monkeypatch):
    """A file output, a reused result, a directory output, an unarchived output, a sample."""
    masks = completed_run(tmp_project, monkeypatch=monkeypatch, method="seg", module="mod",
                          sample="s", outputs={"masks": ".txt"},
                          output_files={"masks": "masks.txt"},
                          behavior=Behavior(outputs={"masks": "m\n"}))
    archive_outputs(tmp_project, run_id=masks.run_id)
    reused = completed_run(tmp_project, monkeypatch=monkeypatch, method="seg", module="mod",
                           sample="s", outputs={"masks": ".txt"},
                           output_files={"masks": "masks.txt"},
                           behavior=Behavior(outputs={"masks": "m\n"}))
    tree = completed_run(tmp_project, monkeypatch=monkeypatch, method="grow", module="mod",
                         sample="s", outputs={"tree": "directory"},
                         output_files={"tree": "tree"},
                         behavior=Behavior(outputs={"tree": {"a.csv": "a\n", "b.csv": "b\n"}}))
    archive_outputs(tmp_project, run_id=tree.run_id)
    raw = completed_run(tmp_project, monkeypatch=monkeypatch, method="raw", module="mod",
                        sample="s", outputs={"table": ".txt"},
                        output_files={"table": "table.txt"},
                        behavior=Behavior(outputs={"table": "t\n"}))
    return {"root": tmp_project, "masks": masks.run_id, "reused": reused.run_id,
            "tree": tree.run_id, "raw": raw.run_id, "env": masks.project.scenario.env_name}


def _host(monkeypatch, root):
    """Host mode: no session variables, the project found from ``root``."""
    for name in _READER_VARS:
        monkeypatch.delenv(name, raising=False)
    return wfc_client.connect(root)


def _session_vars(monkeypatch, root, service):
    for name in _READER_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(root))
    monkeypatch.setenv("WFC_CACHE_DIR", str(layout.dvc_cache_dir(root)))
    if service is not None:
        monkeypatch.setenv("WFC_READER_URL", service.url_for())
        monkeypatch.setenv("WFC_READER_TOKEN", service.token)


@pytest.fixture
def service(project, monkeypatch):
    """A real read service over the project's database, on the loopback address."""
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(project["root"]))
    running = start_read_service("127.0.0.1")
    yield running
    running.stop()


def _session(monkeypatch, root, service):
    """Session mode: the variables a launch sets, pointing at host folders."""
    _session_vars(monkeypatch, root, service)
    return wfc_client.connect()


def _reader_answer(ask):
    try:
        return ("path", ask())
    except wfc_client.ReaderError as exc:
        return ("refused", exc.kind, str(exc))


def _storage_answer(ask):
    try:
        return ("path", ask())
    except tuple(_STORAGE_KINDS) as exc:
        kind = next(k for cls, k in _STORAGE_KINDS.items() if isinstance(exc, cls))
        return ("refused", kind)


def _kind_of(answer):
    return answer[:2] if answer[0] == "refused" else answer


def _db_digest(root: Path) -> str:
    return hashlib.sha256(layout.db_path(root).read_bytes()).hexdigest()


#: d-30's mechanism words, which no line above ``Cause:`` may hold.
_JARGON = re.compile(r"\b(service|token|port|container|docker|process|http|url|protocol"
                     r"|database|socket|thread)s?\b", re.IGNORECASE)
#: A command or a link, shown as itself in backticks: not prose.
_SHOWN = re.compile(r"`[^`]*`")
#: d-30's ``<again>`` when the session carries no relaunch command.
_THREE_VERBS = ("Start the session again with the same `wfc jupyter`, `wfc shell` or "
                "`wfc exec` command you used.")


def _plain(error, *phrases):
    """d-30: plain words above the last line, which is the observed cause."""
    *above, last = str(error).splitlines()
    prose = _SHOWN.sub("", "\n".join(above))
    assert above and not _JARGON.search(prose), prose
    assert all(p in "\n".join(above) for p in phrases), str(error)
    assert last.startswith("Cause:"), str(error)


# ---------------------------------------------------------------------------
# Case 8: the bytes the host resolver answers with; nothing written
# ---------------------------------------------------------------------------

@workflow(purpose="Case 8, both modes: on a project built through production with "
                  "a file output, a file sample and a checked-out directory output, "
                  "each reader path is Storage's path and holds its bytes, and the "
                  "database file's bytes are unchanged by every read")
def test_reader_paths_hold_the_bytes_storage_answers_with(project, service, monkeypatch):
    root = project["root"]
    口 = Step(step_num=1, name="Storage's answers",
             purpose="The output resolver's paths (the directory's checkout built "
                     "here) and the sample's read copy")
    masks, _ = resolve_output(project["masks"], "masks", project_dir=root)
    tree, _ = resolve_output(project["tree"], "tree", project_dir=root)
    sample = sample_read_copy(root, "s")
    before = _db_digest(root)

    for mode in ("host", "session"):
        口 = Step(step_num=2, name="The reader's answers",
                 purpose="Same paths, same bytes, in each mode")
        reader = (_host(monkeypatch, root) if mode == "host"
                  else _session(monkeypatch, root, service))
        assert reader.mode == mode
        got_masks = reader.get_run(project["masks"]).output("masks")
        assert got_masks == masks and got_masks.read_bytes() == masks.read_bytes()
        got_tree = reader.get_run(project["tree"]).output("tree")
        assert got_tree == tree
        assert ({p.name: p.read_bytes() for p in got_tree.iterdir()}
                == {p.name: p.read_bytes() for p in tree.iterdir()})
        got_sample = reader.get_sample("s").path
        assert got_sample == sample and got_sample.read_bytes() == sample.read_bytes()
        reused = reader.get_run(project["reused"])
        assert reused.cache_source_run_id == project["masks"]
        assert reused.output("masks") == masks
        assert {s.name for s in reader.samples()} >= {"s"}
        assert {m.qualified_name for m in reader.methods()} == {"mod.seg", "mod.grow",
                                                                "mod.raw"}

    口 = Step(step_num=3, name="Nothing written",
             purpose="The database file's bytes are unchanged and nothing sits beside it")
    assert _db_digest(root) == before
    beside = {p.name for p in layout.db_path(root).parent.iterdir()
              if p.name.startswith(layout.DB_FILENAME)}
    assert beside == {layout.DB_FILENAME}


# ---------------------------------------------------------------------------
# Case 9, A2, S5: the placement table against Storage, both modes equal
# ---------------------------------------------------------------------------

def _drop_slot(run_id: int) -> None:
    """Declared deviation: an output record that names no slot."""
    with write_transaction() as session:
        row = session.exec(select(RunOutput).where(RunOutput.run_id == run_id)).one()
        row.slot = None
        session.add(row)


def _edit_output(root: Path, run_id: int) -> None:
    """Declared deviation: a user edits a pre-archive output; Storage marks it changed."""
    from wfc.storage.resolve import run_archive_path

    with get_session() as session:
        row = session.exec(select(RunOutput).where(RunOutput.run_id == run_id)).one()
    path = run_archive_path(row, root)
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    path.write_text("edited, and longer than before\n")
    assert output_location(row, root) == "missing"
    with get_session() as session:
        assert session.get(RunOutput, row.id).integrity_status == "changed"


def _table(project):
    """The placement table's asks: (label, Storage's ask, the reader's ask)."""
    root = project["root"]

    def storage(run_id, slot):
        return lambda: resolve_output(run_id, slot, pull=False, project_dir=root)[0]

    def reading(run_id, slot):
        return lambda r: r.get_run(run_id).output(slot)

    return [
        ("file output", storage(project["masks"], "masks"), reading(project["masks"], "masks")),
        ("reused result", storage(project["reused"], "masks"),
         reading(project["reused"], "masks")),
        ("unknown run", storage(9999, "masks"), reading(9999, "masks")),
        ("unknown slot", storage(project["masks"], "nope"), reading(project["masks"], "nope")),
        ("unarchived", storage(project["raw"], "table"), reading(project["raw"], "table")),
        ("no checkout", None, reading(project["tree"], "tree")),
    ]


def _answers(reader, table):
    return {label: _reader_answer(lambda ask=ask: ask(reader)) for label, _s, ask in table}


@workflow(purpose="Case 9, A2, S5: the reader's placement table against Storage's "
                  "resolver on the same project (unknown run, unknown slot, "
                  "unarchived, a changed mark, a malformed record, an entry not on "
                  "this machine, a directory with no checkout), with the last two "
                  "naming the wfc cache pull command; every answer and refusal in session "
                  "mode equals the host reader's")
def test_the_placement_table_matches_storage_in_both_modes(project, service, monkeypatch,
                                                           cli):
    root = project["root"]
    table = _table(project)

    口 = Step(step_num=1, name="No checkout yet",
             purpose="A complete directory entry whose checkout was never built is "
                     "not here: the reader names the pull, which builds it")
    host = _host(monkeypatch, root)
    no_checkout = _reader_answer(lambda: host.get_run(project["tree"]).output("tree"))
    assert no_checkout[:2] == ("refused", "not-here")
    assert f"wfc cache pull --run {project['tree']} --slot tree" in no_checkout[2]

    口 = Step(step_num=2, name="Host and session answer alike, as Storage does",
             purpose="Same kind of answer as Storage for each row; the two modes "
                     "give the same answers and the same refusal text")
    host_answers = _answers(host, table)
    session_answers = _answers(_session(monkeypatch, root, service), table)
    assert session_answers == host_answers
    for label, storage, _ask in table:
        if storage is not None:
            assert _kind_of(host_answers[label]) == _storage_answer(storage), label

    口 = Step(step_num=3, name="A changed mark and a malformed record",
             purpose="A marked pre-archive row is unarchived to both; a record with "
                     "no slot is malformed to both, whichever slot is asked")
    _edit_output(root, project["raw"])
    _drop_slot(project["masks"])
    for label, run_id, slot in [("changed", project["raw"], "table"),
                                ("malformed", project["masks"], "masks")]:
        stored = _storage_answer(lambda: resolve_output(run_id, slot, pull=False, project_dir=root)[0])
        hosted = _reader_answer(lambda: _host(monkeypatch, root).get_run(run_id).output(slot))
        in_session = _reader_answer(
            lambda: _session(monkeypatch, root, service).get_run(run_id).output(slot))
        assert _kind_of(hosted) == stored, label
        assert in_session == hosted, label

    口 = Step(step_num=4, name="Not on this machine",
             purpose="Pushed and pruned: Storage (no pull) refuses; both readers name "
                     "`wfc cache pull`, which brings the entry back")
    assert cli("cache", "push").returncode == 0
    pruned = cli("cache", "prune", "--include-local", "--yes")
    assert pruned.returncode == 0, pruned.stderr
    stored = _storage_answer(lambda: resolve_output(project["tree"], "tree", pull=False,
                                                    project_dir=root)[0])
    for reader in (_host(monkeypatch, root), _session(monkeypatch, root, service)):
        output = _reader_answer(lambda: reader.get_run(project["tree"]).output("tree"))
        sample = _reader_answer(lambda: reader.get_sample("s").path)
        assert _kind_of(output) == stored == ("refused", "not-here")
        assert f"wfc cache pull --run {project['tree']} --slot tree" in output[2]
        assert sample[:2] == ("refused", "not-here") and "wfc cache pull --sample s" in sample[2]
        assert sample[2].startswith("The read copy of sample 's' is not on this machine."), \
            sample[2]
    assert cli("cache", "pull", "--sample", "s").returncode == 0
    assert _host(monkeypatch, root).get_sample("s").path == sample_read_copy(root, "s")


# ---------------------------------------------------------------------------
# Case 11: the column probe
# ---------------------------------------------------------------------------

def _columns(db: Path) -> set[tuple[str, str]]:
    conn = sqlite3.connect(str(db))
    try:
        return {(t, r[1]) for t in client_reader.READ_COLUMNS
                for r in conn.execute(f"PRAGMA table_info({t})")}
    finally:
        conn.close()


def _marked_project(folder: Path) -> Path:
    layout.marker_path(folder).parent.mkdir(parents=True, exist_ok=True)
    layout.marker_path(folder).write_text("")
    return folder


def _older_project(folder: Path) -> Path:
    """A project whose database lacks columns the reader reads."""
    older = _marked_project(folder)
    conn = sqlite3.connect(str(layout.db_path(older)))
    conn.executescript(
        "CREATE TABLE samples (id INTEGER, name TEXT, registered_path TEXT, file_type TEXT,"
        " content_hash TEXT, registered_at TEXT, description TEXT);"
        "CREATE TABLE runs (id INTEGER); CREATE TABLE run_outputs (id INTEGER);"
        "CREATE TABLE methods (id INTEGER); CREATE TABLE modules (id INTEGER);")
    conn.close()
    return older


@workflow(purpose="Case 11: every column the reader queries exists in a database "
                  "the previous release created and this release opened, and in a "
                  "fresh one; a database missing one is refused by the probe, "
                  "naming the column and a host command, before any answer")
def test_every_column_the_reader_reads_exists_and_a_missing_one_is_refused(
        project, tmp_path, monkeypatch):
    wanted = {(t, c) for t, cols in client_reader.READ_COLUMNS.items() for c in cols}
    old_db = tmp_path / "old.db"
    build_release_database(old_db, seed_sql())
    bootstrap_engine(f"sqlite:///{old_db}").dispose()
    assert wanted <= _columns(old_db)
    assert wanted <= _columns(layout.db_path(project["root"]))

    older = _older_project(tmp_path / "older")
    with pytest.raises(wfc_client.ReaderError) as refused:
        _host(monkeypatch, older).samples()
    assert refused.value.kind == "schema"
    assert "samples.registration_mode" in str(refused.value)
    assert "wfc runs" in str(refused.value)


# ---------------------------------------------------------------------------
# A3: the root, latest, method names
# ---------------------------------------------------------------------------

@workflow(purpose="A3: connect() finds the root Layout's resolver finds, from the "
                  "variable, an explicit folder and a nested folder; latest picks "
                  "the newest completed run (a reused result counts and is followed "
                  "one step), refuses an ambiguous method name listing the "
                  "module.method names and accepts module.method")
def test_root_latest_and_method_names_follow_wfcs_rules(project, service, monkeypatch):
    root = project["root"]
    nested = root / "deep" / "er"
    nested.mkdir(parents=True)

    口 = Step(step_num=1, name="The root, three ways",
             purpose="Variable (wfc's override, on the host), explicit and nested")
    for name in _READER_VARS:
        monkeypatch.delenv(name, raising=False)
    expected = layout.resolve_project_root(None, nested)
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(root))
    assert wfc_client.connect().project_dir == expected
    assert wfc_client.connect().mode == "host"
    monkeypatch.delenv("WFC_PROJECT_ROOT")
    assert wfc_client.connect(root).project_dir == expected
    assert wfc_client.connect(nested).project_dir == expected
    monkeypatch.chdir(nested)
    assert wfc_client.connect().project_dir == expected

    口 = Step(step_num=2, name="latest and method names, both modes",
             purpose="The reused result is the newest completed run of seg on s")
    for reader in (_host(monkeypatch, root), _session(monkeypatch, root, service)):
        latest = reader.get_method("seg").latest(sample="s")
        assert latest.id == project["reused"]
        assert latest.output("masks") == reader.get_run(project["masks"]).output("masks")
        assert reader.get_method("mod.seg").id == latest.method_id
        with pytest.raises(wfc_client.ReaderError) as none:
            reader.get_method("seg").latest(sample="nope")
        assert none.value.kind == "no-completed-run"

    口 = Step(step_num=3, name="An ambiguous name",
             purpose="A second module's seg makes the bare name ambiguous")
    completed_run(root, monkeypatch=monkeypatch, method="seg", module="other", sample="s",
                  outputs={"masks": ".txt"}, output_files={"masks": "masks.txt"},
                  pipeline_id="p-other", name="other",
                  behavior=Behavior(outputs={"masks": "o\n"}))
    with pytest.raises(wfc_client.ReaderError) as ambiguous:
        _host(monkeypatch, root).get_method("seg")
    assert ambiguous.value.kind == "ambiguous-method"
    assert "mod.seg" in str(ambiguous.value) and "other.seg" in str(ambiguous.value)
    assert _host(monkeypatch, root).get_method("other.seg").module == "other"


def test_latest_ties_go_to_the_higher_run_id(project, monkeypatch):
    """d-5's tie rule, on two completed runs given one finish time."""
    root = project["root"]
    with get_session() as session:
        method = session.exec(select(Method).where(Method.name == "seg")).one()
    from wfc.persistence import Run

    with write_transaction() as session:
        runs = session.exec(select(Run).where(Run.method_id == method.id)).all()
        finish = max(r.finished_at for r in runs)
        for r in runs:
            r.finished_at = finish
            session.add(r)
    latest = _host(monkeypatch, root).get_method("seg").latest()
    assert latest.id == max(r.id for r in runs)


# ---------------------------------------------------------------------------
# S4, S6, S8: live, never the file, never in a step
# ---------------------------------------------------------------------------

@workflow(purpose="S4: in session mode a run recorded after connect() is found by "
                  "the reader's next call, with no reconnect")
def test_a_run_recorded_after_connect_is_found_in_a_session(project, service, monkeypatch):
    reader = _session(monkeypatch, project["root"], service)
    before = {r.id for r in reader.runs()}
    later = completed_run(project["root"], monkeypatch=monkeypatch, method="late",
                          module="mod", sample="s", outputs={"x": ".txt"},
                          output_files={"x": "x.txt"}, pipeline_id="p-late", name="late",
                          behavior=Behavior(outputs={"x": "x\n"}))
    _session_vars(monkeypatch, project["root"], service)
    assert later.run_id not in before
    assert reader.get_run(later.run_id).method == "late"
    assert later.run_id in {r.id for r in reader.runs(method="late")}


@workflow(purpose="S6: in session mode the reader never opens the database file: "
                  "with the project's file replaced by garbage every answer is still "
                  "the service's; with the service variables removed, or the service "
                  "stopped, it refuses naming the cause")
def test_a_session_reader_never_opens_the_database_file(project, tmp_path, monkeypatch):
    root = project["root"]
    host = _host(monkeypatch, root)
    expected = (host.get_run(project["masks"]).output("masks"), host.get_sample("s").path,
                [r.id for r in host.runs()])

    口 = Step(step_num=1, name="Garbage where the file was",
             purpose="The service reads a copy; the project's own file is garbage, "
                     "so any read of it would refuse as unreadable")
    copy = tmp_path / "served.db"
    shutil.copyfile(layout.db_path(root), copy)
    os.chmod(layout.db_path(root), stat.S_IWRITE | stat.S_IREAD)
    layout.db_path(root).write_bytes(b"not a database" * 100)
    service = start_read_service("127.0.0.1", url=f"sqlite:///{copy}")
    try:
        reader = _session(monkeypatch, root, service)
        assert (reader.get_run(project["masks"]).output("masks"), reader.get_sample("s").path,
                [r.id for r in reader.runs()]) == expected

        口 = Step(step_num=2, name="No service variables",
                 purpose="Refused at the first read, naming the missing service")
        no_service = _session(monkeypatch, root, None)
        with pytest.raises(wfc_client.ReaderError) as refused:
            no_service.samples()
        assert refused.value.kind == "no-service"
        _plain(refused.value, "started without run and sample lookups",
               "outside the session")

        口 = Step(step_num=3, name="A token the link no longer takes",
                 purpose="Refused: the connection is no longer valid; start it again")
        _session_vars(monkeypatch, root, service)
        monkeypatch.setenv("WFC_READER_TOKEN", "stale")
        with pytest.raises(wfc_client.ReaderError) as stale:
            wfc_client.connect().samples()
        assert stale.value.kind == "token-refused"
        _plain(stale.value, "no longer valid", _THREE_VERBS)
    finally:
        service.stop()

    口 = Step(step_num=4, name="The service stopped",
             purpose="Refused in plain words after a second try: the session lost "
                     "its connection to wfc; start it again")
    with pytest.raises(wfc_client.ReaderError) as gone:
        reader.get_run(project["masks"])
    assert gone.value.kind == "service-unreachable"
    _plain(gone.value, "lost its connection to wfc", _THREE_VERBS)
    cause = str(gone.value).splitlines()[-1]
    assert cause.startswith("Cause: connection refused by http://127.0.0.1:"), cause
    assert cause.endswith(", tried twice."), cause


@workflow(purpose="S8: with a step's variables set and no session variable, "
                  "connect() refuses, naming declared inputs")
def test_connect_refuses_in_a_recorded_step(project, monkeypatch):
    for name in _READER_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WFC_RUN_DIR", str(project["root"] / ".wfc" / "runs" / "1"))
    with pytest.raises(wfc_client.ReaderError) as refused:
        wfc_client.connect(project["root"])
    assert refused.value.kind == "recorded-step"
    assert "declared inputs" in str(refused.value)


def test_the_readers_variable_names_are_contracts_names():
    """The reader's own copies of the session and step variable names are wfc's."""
    from wfc import contracts

    assert (client_reader.PROJECT_VAR, client_reader.CACHE_VAR,
            client_reader.READER_URL_VAR, client_reader.READER_TOKEN_VAR,
            client_reader.SESSION_RELAUNCH_VAR) == (
        contracts.WFC_PROJECT_ROOT, contracts.WFC_CACHE_DIR, contracts.WFC_READER_URL,
        contracts.WFC_READER_TOKEN, contracts.WFC_SESSION_RELAUNCH)
    assert client_reader.RUN_DIR_VAR in contracts.WFC_ENV_VARS


# ---------------------------------------------------------------------------
# X15, X16: the one retry, and every in-session message
# ---------------------------------------------------------------------------

def _read_request(conn: socket.socket) -> None:
    """Read one HTTP request whole: its head, then its body by Content-Length."""
    conn.settimeout(5)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        if not chunk:
            return
        data += chunk
    head, body = data.split(b"\r\n\r\n", 1)
    length = re.search(rb"(?i)content-length:\s*(\d+)", head)
    while length and len(body) < int(length.group(1)):
        chunk = conn.recv(65536)
        if not chunk:
            return
        body += chunk


def _http(status: int, answer: dict) -> bytes:
    body = json.dumps(answer).encode()
    return (f"HTTP/1.0 {status} X\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n").encode() + body


class _Peer:
    """A loopback listener that is not wfc (declared in the module docstring).

    ``drop`` closes each connection as soon as it is taken, ``hold`` keeps
    it open and never answers, ``answer`` reads the request and sends
    *reply*. With *then*, the first connection is dropped, the listener
    closed and ``then(port)`` started on the same port.
    """

    def __init__(self, behaviour: str, reply: bytes = b"", then=None) -> None:
        self.behaviour, self.reply, self.then = behaviour, reply, then
        self.accepted = 0
        self.started = None
        self._held: list[socket.socket] = []
        self._done = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            # As wfc's service does: the connection this drops lingers on the
            # port (TIME_WAIT), and Linux lets *then* bind it only when the
            # lingering socket carries SO_REUSEADDR too.
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.05)
        self.port = self._sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._done.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.accepted += 1
            if self.behaviour == "hold":
                self._held.append(conn)
                continue
            if self.behaviour == "answer":
                _read_request(conn)
                conn.sendall(self.reply)
                conn.shutdown(socket.SHUT_WR)
            conn.close()
            if self.then is not None:
                self._sock.close()
                self.started = self.then(self.port)
                return

    def close(self) -> None:
        self._done.set()
        self._thread.join(timeout=5)
        self._sock.close()
        for conn in self._held:
            conn.close()
        if self.started is not None:
            self.started.stop()


_TOKEN = "t" * 32


def _session_at(monkeypatch, root, url, token, relaunch=None):
    """Session variables naming *url* and *token*, and *relaunch* when given."""
    _session_vars(monkeypatch, root, None)
    if url is not None:
        monkeypatch.setenv("WFC_READER_URL", url)
        monkeypatch.setenv("WFC_READER_TOKEN", token)
    if relaunch is not None:
        monkeypatch.setenv("WFC_SESSION_RELAUNCH", relaunch)
    return wfc_client.connect()


def _refusal(ask) -> wfc_client.ReaderError:
    with pytest.raises(wfc_client.ReaderError) as refused:
        ask()
    return refused.value


@workflow(purpose="X15: when the connection to the session's wfc is reset or refused "
                  "the reader asks once more about a second later and gives wfc's "
                  "answer then with no error; reset twice it gives the lost-connection "
                  "message; a timeout gives its own message after one attempt; an "
                  "answer cut mid-way twice, a refusal's included, gives the "
                  "lost-connection message too")
def test_the_reader_asks_once_more_when_the_connection_drops(project, monkeypatch):
    root = project["root"]
    expected = [s.name for s in _host(monkeypatch, root).samples()]

    口 = Step(step_num=1, name="Dropped once, then answered",
             purpose="The first connection is dropped and wfc's service starts on the "
                     "same port; the reader's second try gets the answer")
    _session_vars(monkeypatch, root, None)
    peer = _Peer("drop", then=lambda port: start_read_service("127.0.0.1", port=port,
                                                               token=_TOKEN))
    try:
        reader = _session_at(monkeypatch, root, peer.url, _TOKEN)
        assert [s.name for s in reader.samples()] == expected
        assert peer.accepted == 1 and peer.started is not None
    finally:
        peer.close()

    口 = Step(step_num=2, name="Dropped twice",
             purpose="Two connections taken, then the lost-connection message")
    peer = _Peer("drop")
    try:
        gone = _refusal(lambda: _session_at(monkeypatch, root, peer.url, _TOKEN).samples())
    finally:
        peer.close()
    assert gone.kind == "service-unreachable"
    assert peer.accepted == 2
    _plain(gone, "lost its connection to wfc")
    cause = str(gone).splitlines()[-1]
    assert cause.startswith("Cause: connection ") and f" by {peer.url}" in cause, cause
    assert cause.endswith(", tried twice."), cause

    口 = Step(step_num=3, name="No answer in time",
             purpose="One connection taken, then the timeout's own message")
    peer = _Peer("hold")
    try:
        source = client_reader.ServiceSource(peer.url, _TOKEN, timeout=0.5)
        slow = _refusal(lambda: source.rows("samples"))
        accepted = peer.accepted
    finally:
        peer.close()
    assert slow.kind == "service-timeout"
    assert accepted == 1
    _plain(slow, "timed out")
    assert str(slow).splitlines()[-1] == f"Cause: no answer within 0.5 seconds from {peer.url}."

    口 = Step(step_num=4, name="Cut mid-answer twice",
             purpose="Each answer stops before its declared length: asked once more, "
                     "then the lost-connection message, never the releases text")
    cut = _http(200, {"format": 1, "rows": []})
    peer = _Peer("answer", reply=cut.replace(b"Content-Length: ", b"Content-Length: 9")[:-5])
    try:
        source = client_reader.ServiceSource(peer.url, _TOKEN, retry_wait=0.05)
        halved = _refusal(lambda: source.rows("samples"))
        accepted = peer.accepted
    finally:
        peer.close()
    assert halved.kind == "service-unreachable"
    assert accepted == 2
    _plain(halved, "lost its connection to wfc")
    assert str(halved).splitlines()[-1] == (
        f"Cause: connection cut mid-answer by {peer.url}, tried twice."), str(halved)

    口 = Step(step_num=5, name="A refusal cut mid-answer twice",
             purpose="An error answer stops before its declared length: read as the "
                     "same dropped connection, asked once more, then the "
                     "lost-connection message")
    cut = _http(503, {"format": 1, "error": {"kind": "database-unreadable",
                                             "message": "x"}})
    peer = _Peer("answer", reply=cut.replace(b"Content-Length: ", b"Content-Length: 9")[:-5])
    try:
        source = client_reader.ServiceSource(peer.url, _TOKEN, retry_wait=0.05)
        refused = _refusal(lambda: source.rows("samples"))
        accepted = peer.accepted
    finally:
        peer.close()
    assert refused.kind == "service-unreachable"
    assert accepted == 2
    _plain(refused, "lost its connection to wfc")
    assert str(refused).splitlines()[-1] == (
        f"Cause: connection cut mid-answer by {peer.url}, tried twice."), str(refused)


#: d-30 1e: the words a session's message gives for each family wfc passes on.
_FAMILY_WORDS = {
    "the records stayed locked for 30 seconds",
    "the records need a write before they can be read",
    "the records file could not be opened",
    "the file is not readable as wfc's records",
    "a table or column the reader reads is missing",
    "the records could not be read",
}


@workflow(purpose="X16: every in-session reader message says what was observed in "
                  "plain words above its Cause line, gives the session's own command "
                  "for starting it again when the session carries one and the three "
                  "verbs when not, and names wfc sessions and wfc close-sessions "
                  "--disconnected only when the connection is lost")
def test_every_in_session_message_is_plain_and_names_the_exact_command(
        project, service, tmp_path, monkeypatch):
    root = project["root"]
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"not a database" * 100)
    older = _older_project(tmp_path / "older")
    peers = {
        "drop": _Peer("drop"), "hold": _Peer("hold"),
        "newer": _Peer("answer", _http(200, {"protocol": 2, "rows": []})),
        "garbled": _Peer("answer", b"not an answer\r\n\r\n"),
        "refused": _Peer("answer", _http(400, {"protocol": 1, "error": {
            "kind": "unknown-parameter", "message": "m"}})),
    }
    unreadable = start_read_service("127.0.0.1", url=f"sqlite:///{garbage}")
    outdated = start_read_service("127.0.0.1", url=f"sqlite:///{layout.db_path(older)}")
    found: dict[tuple[str | None, str], wfc_client.ReaderError] = {}
    try:
        for relaunch in (None, "wfc jupyter --env cellpose --sample plate1"):
            口 = Step(step_num=1.1, name="Every in-session refusal",
                     purpose="Each refusal produced through a real connection, with "
                             "and without the session's relaunch command")

            def at(url, token, relaunch=relaunch):
                return _session_at(monkeypatch, root, url, token, relaunch)

            asks = {
                "service-unreachable": lambda: at(peers["drop"].url, _TOKEN).samples(),
                "service-timeout": lambda: client_reader.ServiceSource(
                    peers["hold"].url, _TOKEN, relaunch=relaunch, timeout=0.2).rows("samples"),
                "no-service": lambda: at(None, None).samples(),
                "token-refused": lambda: at(service.url_for(), "stale").samples(),
                "database-unreadable": lambda: at(unreadable.url_for(),
                                                  unreadable.token).samples(),
                "schema": lambda: at(outdated.url_for(), outdated.token).samples(),
                "protocol": lambda: at(peers["newer"].url, _TOKEN).samples(),
                "protocol-mismatch": lambda: at(peers["garbled"].url, _TOKEN).samples(),
                "service-refused": lambda: at(peers["refused"].url, _TOKEN).samples(),
            }
            for name, ask in asks.items():
                found[(relaunch, name)] = _refusal(ask)
    finally:
        for peer in peers.values():
            peer.close()
        unreadable.stop()
        outdated.stop()

    口 = Step(step_num=2, name="Plain words, the exact command, the session verbs",
             purpose="No mechanism word above Cause:; <again> as d-30 spells it; "
                     "wfc sessions and close-sessions in the lost-connection message only")
    for (relaunch, name), error in found.items():
        assert error.kind == name.replace("-mismatch", ""), (name, error.kind)
        _plain(error)
        text = str(error)
        assert ("`wfc sessions`" in text) == (name == "service-unreachable"), text
        assert ("`wfc close-sessions --disconnected`" in text) == (
            name == "service-unreachable"), text
        again = (f"Start the session again: `{relaunch}`" if relaunch else _THREE_VERBS)
        other = _THREE_VERBS if relaunch else "Start the session again: `"
        if name in ("service-unreachable", "service-timeout", "token-refused"):
            assert again in text and other not in text, text
        elif name == "no-service":
            assert "Or " + again[0].lower() + again[1:] in text, text
        else:
            assert "start the session again" not in text.lower(), text
    for relaunch in (None, "wfc jupyter --env cellpose --sample plate1"):
        assert str(found[(relaunch, "database-unreadable")]).splitlines()[-1] in {
            f"Cause: {words}." for words in _FAMILY_WORDS}

    口 = Step(step_num=3, name="Another project",
             purpose="Asked for another folder, the session names its own project "
                     "in plain words")
    _session_at(monkeypatch, root, service.url_for(), service.token)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    other = _refusal(lambda: wfc_client.connect(elsewhere))
    assert other.kind == "other-project"
    assert "This session reads its own project" in str(other)
    assert not _JARGON.search(_SHOWN.sub("", str(other))), str(other)


# ---------------------------------------------------------------------------
# S5: query parity, and a real session launch
# ---------------------------------------------------------------------------

def _params(project) -> dict[str, dict]:
    with get_session() as session:
        method = session.exec(select(Method).where(Method.name == "seg")).one()
    return {
        "columns": {}, "samples": {}, "methods": {}, "sample": {"name": "s"},
        "run": {"run_id": project["reused"]}, "run_outputs": {"run_id": project["masks"]},
        "runs": {"method_id": method.id, "status": "completed"},
        "methods_named": {"name": "mod.seg"},
        "latest_run": {"method_id": method.id, "sample": "s"},
    }


@workflow(purpose="S5: the reader's copy of the fixed queries is the service's, "
                  "and for every named query the service's rows equal the file "
                  "source's rows on the same project")
def test_every_query_answers_alike_from_the_file_and_the_service(project, service):
    assert set(client_reader.QUERIES) == set(session_service.QUERIES)
    for name, query in session_service.QUERIES.items():
        sql, required, optional = client_reader.QUERIES[name]
        assert (sql, required, optional) == (query.sql, query.required, query.optional), name
    assert tuple(client_reader.READ_COLUMNS) == session_service.READ_TABLES
    file_source = client_reader.FileSource(layout.db_path(project["root"]))
    service_source = client_reader.ServiceSource(service.url_for(), service.token)
    params = _params(project)
    assert set(params) == set(session_service.QUERIES)
    for name, values in params.items():
        rows = file_source.rows(name, values)
        assert rows, name
        assert service_source.rows(name, values) == rows, name


@workflow(purpose="A real session launch (wfc exec, container launch stubbed): the "
                  "reader, given the launch's own address and token, answers during "
                  "the launch as the host reader does")
def test_the_reader_answers_inside_a_real_session_launch(project, monkeypatch, capsys):
    root = project["root"]
    expected = _host(monkeypatch, root).get_run(project["masks"]).output("masks")
    seen = {}

    def launch(argv):
        variables = container_variables(argv, client_envs[-1])
        url = urlsplit(variables["WFC_READER_URL"])
        with monkeypatch.context() as inside:
            _session_vars(inside, root, None)
            inside.setenv("WFC_READER_URL", f"http://127.0.0.1:{url.port}")
            inside.setenv("WFC_READER_TOKEN", variables["WFC_READER_TOKEN"])
            reader = wfc_client.connect()
            seen["path"] = reader.get_run(project["masks"]).output("masks")
            seen["display"] = repr(reader)
        return 0

    client_envs = stub_dev_loop_launch(monkeypatch, launch)
    # The harness env record's placeholder image, answered as present.
    stub_docker_image_inspect(monkeypatch, f"sha256:{'c' * 64}")
    stub_docker_image_content(monkeypatch)
    stub_readiness_probes(monkeypatch)
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(root))
    assert cli_main(["exec", project["env"], "python", "-V"]) == 0, capsys.readouterr().err
    assert seen["path"] == expected
    assert "Keep this window open while you work" in capsys.readouterr().err
    assert "this session's wfc, live" in seen["display"]
    assert "127.0.0.1" not in seen["display"]
