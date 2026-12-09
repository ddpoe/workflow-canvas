"""Read a wfc project from a notebook or a script: samples, runs, methods, as paths.

Usage::

    import wfc_client as wfc

    project = wfc.connect()
    raw = project.get_sample("plate1").path
    masks = project.get_run(12).output("masks")
    latest = project.get_method("segment").latest(sample="plate1").output("masks")

The reader hands out paths, never bytes, and writes nothing anywhere. It
reads rows from one of two sources, chosen once by :func:`connect`:

- **On the host** (no session variables): the project's database file,
  opened read-only with the standard library's ``sqlite3``.
- **In a session** (``wfc jupyter``, ``wfc shell``, ``wfc exec``): this
  session's wfc on the host, asked over HTTP with the session's token. The
  reader never opens the database file in a session; a session whose wfc
  cannot be asked is a refusal that says why.
- **In a recorded step** (``wfc run-step``, a pipeline step, a ``wfc try``
  step): refused. A step's data comes through its declared inputs.

Whether an entry's bytes are on this machine is always asked of the cache
files themselves: a file output's object at its cache address, a directory
output's stamped checkout, a sample's stamped read copy. An entry that is
not here is refused naming the ``wfc cache pull`` command that brings it.

Drafts (``project.get_draft("module.method")`` and
``project.get_run("draft:...")``) are read from their two files under the
project, ``draft.json`` and ``draft-run.json``, in a session as on the
host: they are not database rows. wfc replaces each file whole, so a read
finds the old file or the new one; a file that does not parse is read once
more after a short wait, then refused, never answered from in part. A file
is opened, read whole and closed at once, since an open handle makes wfc's
replace on Windows wait.

Pure standard library (``json``, ``os``, ``pathlib``, ``sqlite3``,
``urllib``). The path names, variable names and queries below are this
package's own copies of wfc's; wfc's test suite holds them equal.
"""

from __future__ import annotations

import copy
import http.client
import json
import os
import socket
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Union

# --- wfc's names, copied (wfc.layout, wfc.contracts, the session service) ---

#: The project's state folder, its marker and its database file.
STATE_DIR_NAME = ".wfc"
MARKER_FILENAME = "wf-canvas.toml"
DB_FILENAME = "wfc.db"
#: The artifact store under the state folder, and its two read folders.
ARTIFACT_STORE_NAME = "runs"
CHECKOUTS_DIR_NAME = "checkouts"
CHECKOUT_STAMP_SUFFIX = ".verified"
SAMPLE_COPIES_DIR_NAME = "sample-copies"
SAMPLE_COPY_STAMP_SUFFIX = ".verified"
#: The DVC cache under the project, and where its file objects live.
DVC_CACHE_PARTS = (".dvc", "cache")
CACHE_FILES_PARTS = ("files", "md5")
#: A directory entry's hash ends with this.
DIR_HASH_SUFFIX = ".dir"
#: The drafts tree under the artifact store, a draft's pointer and its
#: latest draft run inside its folder (``<store>/drafts/<module>/<method>/``).
DRAFTS_DIR_NAME = "drafts"
DRAFT_POINTER_FILENAME = "draft.json"
DRAFT_RUN_FILENAME = "draft-run.json"
#: The ``draft-run.json`` formats this reader knows; a record with none is 1.
DRAFT_RUN_FORMATS = (1,)
#: Where every draft string starts, and its full form.
DRAFT_PREFIX = "draft:"
DRAFT_FORM = "draft:<module>.<method>/<node>@<sample>"
#: Seconds to wait before reading a draft file that did not parse once more.
REREAD_WAIT_SECONDS = 0.25

#: The session's variables (Contracts' session vocabulary).
PROJECT_VAR = "WFC_PROJECT_ROOT"
CACHE_VAR = "WFC_CACHE_DIR"
READER_URL_VAR = "WFC_READER_URL"
READER_TOKEN_VAR = "WFC_READER_TOKEN"
#: The ``wfc`` command that starts this session again, set by wfc in every
#: session it starts (an older wfc's session has none).
SESSION_RELAUNCH_VAR = "WFC_SESSION_RELAUNCH"
#: A recorded step's run folder (the step vocabulary).
RUN_DIR_VAR = "WFC_RUN_DIR"

#: The service's answer format this reader knows.
PROTOCOL = 1
TOKEN_HEADER = "X-Wfc-Token"
QUERY_PATH = "/query"
#: Seconds a request to the service may take, and a lock on the file may hold.
REQUEST_TIMEOUT_SECONDS = 30.0
BUSY_TIMEOUT_SECONDS = 30.0
#: Seconds to wait before asking once more when the connection to the
#: session's wfc was refused or reset (a lookup is a read: asking twice
#: changes nothing). A timeout is not asked again.
RETRY_WAIT_SECONDS = 1.0

#: The status a finished run is recorded with.
COMPLETED = "completed"
#: The one registration mode whose sample has a read copy.
COPY_MODE = "copy"
#: The host command that lets wfc roll back or upgrade the database first.
HOST_COMMAND = "wfc runs"
#: The command that brings this package up to date.
UPGRADE_COMMAND = "pip install --upgrade wfc-client"

_SAMPLE_COLUMNS = ("s.id, s.name, s.registered_path, s.file_type, s.registration_mode, "
                   "s.content_hash, s.registered_at, s.description")
_RUN_COLUMNS = ("r.id, r.method_id, m.name AS method, mo.name AS module, r.sample, "
                "r.status, r.pipeline_id, r.node_id, r.started_at, r.finished_at, "
                "r.cache_source_run_id, r.params")
_RUN_FROM = ("FROM runs r LEFT JOIN methods m ON m.id = r.method_id "
             "LEFT JOIN modules mo ON mo.id = m.module_id")
_OUTPUT_COLUMNS = ("o.id, o.run_id, o.slot, o.output_name, o.artifact_type, "
                   "o.content_hash, o.integrity_status, o.push_status")
_METHOD_COLUMNS = "m.id, m.name, mo.name AS module, m.env"
_METHOD_FROM = "FROM methods m LEFT JOIN modules mo ON mo.id = m.module_id"

#: The tables the reader reads, and the columns it reads from each.
READ_COLUMNS: dict[str, tuple[str, ...]] = {
    "samples": ("id", "name", "registered_path", "file_type", "registration_mode",
                "content_hash", "registered_at", "description"),
    "runs": ("id", "method_id", "sample", "status", "pipeline_id", "node_id",
             "started_at", "finished_at", "cache_source_run_id", "params"),
    "run_outputs": ("id", "run_id", "slot", "output_name", "artifact_type",
                    "content_hash", "integrity_status", "push_status"),
    "methods": ("id", "name", "module_id", "env"),
    "modules": ("id", "name"),
}

#: The fixed queries: ``name -> (sql, required parameters, optional parameters)``.
QUERIES: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "columns": (" UNION ALL ".join(
        f"SELECT '{table}' AS \"table\", name AS \"column\" FROM pragma_table_info('{table}')"
        for table in READ_COLUMNS), (), ()),
    "sample": (f"SELECT {_SAMPLE_COLUMNS} FROM samples s WHERE s.name = :name",
               ("name",), ()),
    "samples": (f"SELECT {_SAMPLE_COLUMNS} FROM samples s ORDER BY s.name", (), ()),
    "run": (f"SELECT {_RUN_COLUMNS} {_RUN_FROM} WHERE r.id = :run_id", ("run_id",), ()),
    "run_outputs": (f"SELECT {_OUTPUT_COLUMNS} FROM run_outputs o "
                    "WHERE o.run_id = :run_id ORDER BY o.id", ("run_id",), ()),
    "runs": (f"SELECT {_RUN_COLUMNS} {_RUN_FROM} "
             "WHERE (:method_id IS NULL OR r.method_id = :method_id) "
             "AND (:sample IS NULL OR r.sample = :sample) "
             "AND (:status IS NULL OR r.status = :status) ORDER BY r.id",
             (), ("method_id", "sample", "status")),
    "methods": (f"SELECT {_METHOD_COLUMNS} {_METHOD_FROM} ORDER BY mo.name, m.name", (), ()),
    "methods_named": (f"SELECT {_METHOD_COLUMNS} {_METHOD_FROM} "
                      "WHERE m.name = :name OR mo.name || '.' || m.name = :name "
                      "ORDER BY mo.name, m.name", ("name",), ()),
    "latest_run": (f"SELECT {_RUN_COLUMNS} {_RUN_FROM} "
                   f"WHERE r.method_id = :method_id AND r.status = '{COMPLETED}' "
                   "AND (:sample IS NULL OR r.sample = :sample) "
                   "ORDER BY r.finished_at DESC, r.id DESC LIMIT 1",
                   ("method_id",), ("sample",)),
}

Row = dict[str, Any]
Params = dict[str, Union[str, int, None]]


class ReaderError(Exception):
    """A reader refusal: what was refused, why, and the command that helps.

    Attributes:
        kind: A short stable name for the refusal (``not-here``,
            ``unknown-run``, ``no-service``, ...).
        command: The command that makes the answer possible, when there is
            one (``wfc cache pull --run 12 --slot masks``).
    """

    def __init__(self, kind: str, message: str, command: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.command = command

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


# --- where the reader runs ----------------------------------------------------

MODE_HOST = "host"
MODE_SESSION = "session"
MODE_STEP = "step"


def reader_mode(environ: dict[str, str] | None = None) -> str:
    """Decide where the reader runs, from the environment alone.

    A session carries both of its path variables (the project and the cache),
    which only a session launch sets together. A recorded step carries its
    run folder and no session variables. Anything else is the host, where a
    lone project variable is wfc's own root override.

    Args:
        environ: The environment; ``os.environ`` when ``None``.

    Returns:
        :data:`MODE_SESSION`, :data:`MODE_STEP` or :data:`MODE_HOST`.
    """
    env = os.environ if environ is None else environ
    if env.get(PROJECT_VAR) and env.get(CACHE_VAR):
        return MODE_SESSION
    if env.get(RUN_DIR_VAR):
        return MODE_STEP
    return MODE_HOST


def find_project_root(start: str | os.PathLike[str] | None = None,
                      environ: dict[str, str] | None = None) -> Path:
    """Find the project root as wfc does: the override, else the nearest marker above.

    Args:
        start: A folder to walk up from; the working directory (after the
            override variable) when ``None``.
        environ: The environment; ``os.environ`` when ``None``.

    Returns:
        The project root.

    Raises:
        ReaderError: ``no-project``, naming the marker.
    """
    marker = f"{STATE_DIR_NAME}/{MARKER_FILENAME}"
    env = os.environ if environ is None else environ
    if start is None and env.get(PROJECT_VAR):
        root = Path(env[PROJECT_VAR]).resolve()
        if not (root / STATE_DIR_NAME / MARKER_FILENAME).exists():
            raise ReaderError("no-project", MESSAGES["no-project-override"].format(
                var=PROJECT_VAR, root=root, marker=marker))
        return root
    first = Path(start if start is not None else os.getcwd()).resolve()
    for candidate in (first, *first.parents):
        if (candidate / STATE_DIR_NAME / MARKER_FILENAME).exists():
            return candidate
    raise ReaderError("no-project", MESSAGES["no-project"].format(start=first, marker=marker))


# --- the two row sources ------------------------------------------------------

def _check_params(name: str, params: Params) -> Params:
    """Return every parameter the query binds, or refuse a malformed call."""
    if name not in QUERIES:
        raise ReaderError("unknown-query", f"The reader has no query {name!r}.")
    _sql, required, optional = QUERIES[name]
    unknown = sorted(set(params) - set(required + optional))
    missing = [p for p in required if params.get(p) is None]
    if unknown or missing:
        raise ReaderError("bad-query", f"Query {name!r} takes {list(required + optional)}.")
    return {p: params.get(p) for p in required + optional}


#: The words a session's message gives for each family of unreadable
#: records the session's wfc passes on; the reader saw only the family.
FAMILY_WORDS = {
    "locked": "the records stayed locked for 30 seconds",
    "journal": "the records need a write before they can be read",
    "unreachable": "the records file could not be opened",
    "malformed": "the file is not readable as wfc's records",
    "schema": "a table or column the reader reads is missing",
    "unreadable": "the records could not be read",
}


#: What the user reads when the reader refuses. Each says only what the
#: reader observed, what still works and what to do, with the exact command
#: where one is known, in plain words; the observed error, as it is, is the
#: last line and starts ``Cause:``. Each refusal's wording lives here and
#: only here.
MESSAGES: dict[str, str] = {
    "again-command": "Start the session again: `{command}`",
    "again-verbs": ("Start the session again with the same `wfc jupyter`, `wfc shell` or "
                    "`wfc exec` command you used."),
    "service-unreachable": (
        "This session has lost its connection to wfc, so it can't look up runs and "
        "samples.\n"
        "Files you already have open still work. Save your work. {again}\n"
        "If the window you started the session from is gone, `wfc sessions` shows the "
        "disconnected session and `wfc close-sessions --disconnected` closes it.\n"
        "Cause: {cause}."),
    "service-timeout": (
        "Looking up runs and samples timed out. Try again; if it keeps happening, start "
        "the session again.\n"
        "{again}\n"
        "Cause: no answer within {seconds:g} seconds from {url}."),
    "no-service": (
        "This session was started without run and sample lookups. wfc printed the "
        "reason in the window where the session was started.\n"
        "Lookups work in Python on your computer, outside the session: "
        "`wfc_client.connect(\"<project folder>\")`. Or {again}\n"
        "Cause: {url_var} and {token_var} are not set in this session."),
    "token-refused": (
        "This session's connection to wfc is no longer valid, so it can't look up runs "
        "and samples.\n"
        "Save your work. {again}\n"
        "Cause: wfc refused this session's token (HTTP {status})."),
    "database-unreadable": (
        "wfc couldn't read this project's records. Try again; if it keeps happening, "
        "run `{command}` in the project folder on your computer, then try again.\n"
        "Cause: {observed}."),
    "schema": (
        "This project's records don't hold everything this wfc-client reads. Run "
        "`{command}` in the project folder on your computer so wfc brings them up to "
        "date, then try again. If it still fails, upgrade wfc-client: `{upgrade}`.\n"
        "Cause: missing columns: {missing}."),
    "protocol-older": (
        "This wfc-client is older than the wfc that started this session, so lookups "
        "can't work. Upgrade it in this environment: `{upgrade}`.\n"
        "Cause: wfc answered in format {got}; this wfc-client reads format {known}."),
    "protocol-mismatch": (
        "This wfc-client and the wfc that started this session don't match, so lookups "
        "can't work. Upgrade wfc on your computer and wfc-client in this environment to "
        "the same release.\n"
        "Cause: {received}."),
    "service-refused": (
        "wfc could not answer this lookup. If it keeps happening, report it with the "
        "line below.\n"
        "Cause: {detail}."),
    "recorded-step": (
        "wfc_client.connect() is not available inside a pipeline step. A step gets its "
        "data through its declared inputs (ctx.input).\n"
        "To look through a project's runs and samples, use a session (`wfc jupyter`, "
        "`wfc shell`) or Python on your computer.\n"
        "Cause: {run_var} is set and the session's variables are not."),
    "no-project": (
        "No wfc project found at or above {start}. Pass the project folder: "
        "`wfc_client.connect(\"path/to/project\")`.\n"
        "Cause: no folder there holds {marker}."),
    "no-project-override": (
        "{var} points to {root}, which is not a wfc project. Unset it, or pass the "
        "project folder: `wfc_client.connect(\"path/to/project\")`.\n"
        "Cause: {root} does not hold {marker}."),
    "other-project": (
        "This session reads its own project ({root}). To read {other}, use Python on "
        "your computer or start a session in that project."),
    "draft-unreadable": (
        "This draft's results could not be read just now. Ask again in a moment; if "
        "it keeps happening, run the draft again.\n"
        "Cause: {path} did not read as a complete record on two reads {wait:g} "
        "seconds apart ({detail})."),
    "draft-format": (
        "This draft's results were written by a newer wfc than this wfc-client "
        "reads. Upgrade wfc-client in this environment: `{command}`.\n"
        "Cause: {path} has format {got!r}; this wfc-client reads format {known}."),
    "bad-draft-name": (
        "{name!r} does not name a draft: write it as <module>.<method>."),
    "bad-draft-string": (
        "{text!r} is not a full draft string. A draft step is named {form}, every "
        "part written; `wfc runs` lists each draft step's full string."),
    "no-draft": (
        "{qualified} has no draft in this project. If it was registered, its runs "
        "are recorded: `wfc runs --method {qualified}` lists them.\n"
        "Cause: there is no {path}."),
    "no-draft-run": (
        "{qualified} has no draft run: it has not run, or its results were "
        "deleted. Run it again; `wfc runs` lists the draft steps that exist.\n"
        "Cause: there is no {path}."),
    "other-draft": (
        "Node '{node}' belongs to another draft in that pipeline: name it {right}."),
    "unknown-node": (
        "Node '{node}' is not in {qualified}'s latest draft run ({label}), which "
        "ran nodes: {used}."),
    "unknown-sample": (
        "Sample '{sample}' is not in {qualified}'s latest draft run of node "
        "'{node}' ({label}), which used samples: {used}."),
    "draft-not-completed": (
        "Draft step {string} is {status}, not completed: only a completed step's "
        "outputs are read."),
    "draft-name-output": (
        "Name the output of draft step {string}: it has {listing}."),
    "draft-unknown-output": (
        "Draft step {string} has no output '{slot}' (its outputs: {listing})."),
    "draft-output-gone": (
        "Output '{slot}' of draft step {string} is no longer on disk. Run the draft "
        "again to make it.\n"
        "Cause: there is no {path}."),
    "draft-latest-only": (
        "Only the latest try of a draft is kept: running it again replaces these "
        "results."),
}


def _unreadable(observed: str) -> ReaderError:
    """The refusal for records that could not be read, naming the host command.

    Args:
        observed: What the reader saw: SQLite's error with the file's path on
            the host, the family's words in a session.
    """
    return ReaderError("database-unreadable", MESSAGES["database-unreadable"].format(
        command=HOST_COMMAND, observed=observed), command=HOST_COMMAND)


def _sqlite_observed(exc: sqlite3.Error, path: Path) -> str:
    """SQLite's own error name (where Python gives it) and text, with the file's path."""
    name = getattr(exc, "sqlite_errorname", None)
    text = f"{name}: {exc}" if name else str(exc)
    return f"{text} ({path})"


def _again(relaunch: str | None, *, lower: bool = False) -> str:
    """How to start this session again: the session's own command, else the three verbs.

    Args:
        relaunch: The session's relaunch command, when wfc set one.
        lower: Start the sentence in lower case (it follows "Or").
    """
    text = (MESSAGES["again-command"].format(command=relaunch) if relaunch
            else MESSAGES["again-verbs"])
    return text[0].lower() + text[1:] if lower else text


class _CutMidAnswer(ConnectionError):
    """The connection closed before the whole answer arrived (``IncompleteRead``).

    A :class:`ConnectionError`, so the reader asks once more as it does for
    a reset; the answer it did get is never read as wfc's.
    """


#: How each dropped connection reads in a refusal's cause line.
_DROPPED =((ConnectionRefusedError, "connection refused"),
            (ConnectionResetError, "connection reset"),
            (ConnectionAbortedError, "connection aborted"),
            (BrokenPipeError, "connection closed"),
            (_CutMidAnswer, "connection cut mid-answer"))


def _protocol_refusal(received: str) -> ReaderError:
    """The refusal for an answer this wfc-client cannot read as wfc's."""
    return ReaderError("protocol", MESSAGES["protocol-mismatch"].format(received=received))


class FileSource:
    """Rows from the project's database file, read-only (the host's source).

    Each query opens the file read-only, reads in one transaction and closes
    it, so every answer is one committed state and a later answer sees later
    commits. Nothing is ever written to the file or beside it.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def describe(self) -> str:
        """Name what this source reads, for the connection's display."""
        return str(self.db_path)

    def rows(self, name: str, params: Params | None = None) -> list[Row]:
        """Answer one fixed query by name.

        Args:
            name: A query of :data:`QUERIES`.
            params: Its parameters.

        Returns:
            The rows, as dicts keyed by column.

        Raises:
            ReaderError: ``database-unreadable``, naming the host command.
        """
        bound = _check_params(name, params or {})
        if not self.db_path.is_file():
            raise _unreadable(f"there is no file at {self.db_path}")
        uri = self.db_path.resolve().as_uri() + "?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_SECONDS,
                                   isolation_level=None)
        except sqlite3.Error as exc:
            raise _unreadable(_sqlite_observed(exc, self.db_path)) from None
        try:
            conn.execute("PRAGMA query_only = 1")
            conn.execute("BEGIN")
            cursor = conn.execute(QUERIES[name][0], bound)
            columns = [d[0] for d in cursor.description]
            found = [dict(zip(columns, row)) for row in cursor.fetchall()]
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            raise _unreadable(_sqlite_observed(exc, self.db_path)) from None
        finally:
            conn.close()
        return found


class ServiceSource:
    """Rows from this session's wfc on the host, asked over HTTP (a session's source).

    The address and token come from the session's variables. The request
    goes to that address only, with no proxy, and each has a timeout. A
    connection refused, reset or cut mid-answer is asked once more after a
    short wait (the
    session's wfc restarts its lookups once by itself); a timeout is not.

    Args:
        url: The session's read address (``WFC_READER_URL``).
        token: The session's token (``WFC_READER_TOKEN``).
        relaunch: The command that starts the session again
            (``WFC_SESSION_RELAUNCH``), when the session carries one.
        timeout: Seconds a request may take.
        retry_wait: Seconds to wait before asking once more.
    """

    def __init__(self, url: str | None, token: str | None, relaunch: str | None = None,
                 *, timeout: float = REQUEST_TIMEOUT_SECONDS,
                 retry_wait: float = RETRY_WAIT_SECONDS) -> None:
        self._url = url
        self._token = token
        self._relaunch = relaunch or None
        self._timeout_seconds = timeout
        self._retry_wait = retry_wait
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def describe(self) -> str:
        """Name what this source reads, for the connection's display."""
        return "this session's wfc, live"

    def __repr__(self) -> str:
        return "ServiceSource(this session's wfc)"

    def rows(self, name: str, params: Params | None = None) -> list[Row]:
        """Answer one fixed query by name, asked of the session's service.

        Args:
            name: A query of :data:`QUERIES`.
            params: Its parameters.

        Returns:
            The rows, as dicts keyed by column.

        Raises:
            ReaderError: ``no-service``, ``service-unreachable``,
                ``service-timeout``, ``token-refused``, ``protocol``,
                ``database-unreadable`` or ``service-refused``.
        """
        bound = _check_params(name, params or {})
        if not self._url or not self._token:
            raise ReaderError("no-service", MESSAGES["no-service"].format(
                again=_again(self._relaunch, lower=True),
                url_var=READER_URL_VAR, token_var=READER_TOKEN_VAR))
        body = json.dumps({"query": name, "params": bound}).encode("utf-8")
        request = urllib.request.Request(
            self._url.rstrip("/") + QUERY_PATH, data=body, method="POST",
            headers={"Content-Type": "application/json", TOKEN_HEADER: self._token})
        try:
            status, raw = self._send(request)
        except ConnectionError:
            time.sleep(self._retry_wait)
            try:
                status, raw = self._send(request)
            except ConnectionError as exc:
                raise self._lost(exc, tried_twice=True) from None
        return self._answer(name, status, raw, relaunch=self._relaunch)

    def _send(self, request: urllib.request.Request) -> tuple[int, bytes]:
        """Ask once: the answer's status and bytes, or a refusal.

        Raises:
            ConnectionError: The connection was refused or reset, or closed
                before the whole answer arrived (asked again).
            ReaderError: ``service-timeout``, ``service-unreachable`` (any
                other failure to connect) or ``protocol`` (not an answer).
        """
        try:
            try:
                with self._opener.open(request, timeout=self._timeout_seconds) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                # A refusal's answer: reading its body can fail as any answer's can.
                return exc.code, exc.read()
        except (socket.timeout, TimeoutError):
            raise self._timed_out() from None
        except ConnectionError:
            raise
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise self._timed_out() from None
            if isinstance(exc.reason, ConnectionError):
                raise exc.reason from None
            raise self._lost(exc.reason, tried_twice=False) from None
        except http.client.IncompleteRead:
            raise _CutMidAnswer() from None
        except http.client.HTTPException as exc:
            raise _protocol_refusal(f"an answer that is not wfc's from {self._url}: "
                                    f"{type(exc).__name__} {str(exc)!r}") from None
        except OSError as exc:
            raise self._lost(exc, tried_twice=False) from None

    def _timed_out(self) -> ReaderError:
        return ReaderError("service-timeout", MESSAGES["service-timeout"].format(
            again=_again(self._relaunch), seconds=self._timeout_seconds, url=self._url))

    def _lost(self, exc: BaseException | str, *, tried_twice: bool) -> ReaderError:
        """The lost-connection refusal, its cause the failure the reader saw."""
        seen = next((words for cls, words in _DROPPED if isinstance(exc, cls)), None)
        if seen is None:
            cause = f"{exc} from {self._url}"
        else:
            cause = f"{seen} by {self._url}" + (", tried twice" if tried_twice else "")
        return ReaderError("service-unreachable", MESSAGES["service-unreachable"].format(
            again=_again(self._relaunch), cause=cause))

    @staticmethod
    def _answer(name: str, status: int, raw: bytes,
                relaunch: str | None = None) -> list[Row]:
        """Read one answer: its format first, then its rows or its refusal.

        Args:
            name: The query asked.
            status: The answer's HTTP status.
            raw: The answer's bytes.
            relaunch: The session's relaunch command, for a refused token.

        Returns:
            The rows.

        Raises:
            ReaderError: ``protocol``, ``token-refused``,
                ``database-unreadable`` or ``service-refused``.
        """
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            answer = None
        if not isinstance(answer, dict):
            raise _protocol_refusal(f"an answer that is not wfc's: {raw[:80]!r}")
        got = answer.get("protocol")
        if got != PROTOCOL:
            if isinstance(got, int) and not isinstance(got, bool) and got > PROTOCOL:
                raise ReaderError("protocol", MESSAGES["protocol-older"].format(
                    upgrade=UPGRADE_COMMAND, got=got, known=PROTOCOL),
                    command=UPGRADE_COMMAND)
            raise _protocol_refusal(
                f"wfc answered in format {got!r}; this wfc-client reads format {PROTOCOL}"
                if "protocol" in answer else "wfc's answer named no format")
        error = answer.get("error")
        if isinstance(error, dict):
            kind = str(error.get("kind", ""))
            message = str(error.get("message", "")).rstrip(".")
            if kind == "token-refused":
                raise ReaderError("token-refused", MESSAGES["token-refused"].format(
                    again=_again(relaunch), status=status))
            if kind == "database-unreadable":
                family = str(error.get("cause", "unreadable"))
                raise _unreadable(FAMILY_WORDS.get(family, FAMILY_WORDS["unreadable"]))
            raise ReaderError("service-refused", MESSAGES["service-refused"].format(
                detail=f"query {name!r} refused ({kind}): {message}"))
        rows = answer.get("rows")
        if status != 200 or not isinstance(rows, list):
            raise ReaderError("service-refused", MESSAGES["service-refused"].format(
                detail=f"query {name!r} gave no rows (HTTP {status})"))
        return rows


# --- the objects a reader hands out -------------------------------------------

def _not_here(what: str, command: str) -> ReaderError:
    return ReaderError("not-here", f"{what} is not on this machine. Run `{command}` on the "
                                   f"host, then ask again.", command=command)


class Sample:
    """A registered sample. Its :attr:`path` is its read-only copy on this machine."""

    def __init__(self, project: Project, row: Row) -> None:
        self._project = project
        self.id: int = row["id"]
        self.name: str = row["name"]
        self.registered_name: str | None = row.get("registered_path")
        self.file_type: str | None = row.get("file_type")
        self.registration_mode: str | None = row.get("registration_mode")
        self.content_hash: str | None = row.get("content_hash")
        self.registered_at: str | None = row.get("registered_at")
        self.description: str | None = row.get("description")

    @property
    def path(self) -> Path:
        """The sample's read copy, read-only and under its registered name.

        Raises:
            ReaderError: ``not-a-copy`` (registered in another mode),
                ``malformed-record`` (no content hash or no bare name) or
                ``not-here`` (no stamped read copy; names ``wfc cache pull --sample``).
        """
        return self._project._sample_path(self)

    def __repr__(self) -> str:
        return f"Sample({self.name!r})"


class Run:
    """A recorded run. :meth:`output` gives an output's path on this machine."""

    def __init__(self, project: Project, row: Row) -> None:
        self._project = project
        self.id: int = row["id"]
        self.method: str | None = row.get("method")
        self.module: str | None = row.get("module")
        self.method_id: int | None = row.get("method_id")
        self.sample: str | None = row.get("sample")
        self.status: str | None = row.get("status")
        self.pipeline_id: str | None = row.get("pipeline_id")
        self.node_id: str | None = row.get("node_id")
        self.started_at: str | None = row.get("started_at")
        self.finished_at: str | None = row.get("finished_at")
        self.cache_source_run_id: int | None = row.get("cache_source_run_id")
        raw = row.get("params")
        try:
            self.params: Any = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            self.params = raw

    def output(self, slot: str) -> Path:
        """Return the path of one of the run's outputs.

        A run that reused an earlier result answers with that run's output.

        Args:
            slot: The output's slot name.

        Returns:
            The read-only path: a file's cache object, or a directory's checkout.

        Raises:
            ReaderError: ``unknown-output``, ``malformed-record``,
                ``not-archived``, ``malformed-entry`` or ``not-here`` (naming
                ``wfc cache pull --run ID --slot SLOT``).
        """
        return self._project._output_path(self, slot)

    def __repr__(self) -> str:
        name = f"{self.module}.{self.method}" if self.module else str(self.method)
        return f"Run({self.id}, {name}, sample={self.sample!r}, {self.status})"


class Method:
    """A registered method. :meth:`latest` finds its newest completed run."""

    def __init__(self, project: Project, row: Row) -> None:
        self._project = project
        self.id: int = row["id"]
        self.name: str = row["name"]
        self.module: str | None = row.get("module")
        self.env: str | None = row.get("env")

    @property
    def qualified_name(self) -> str:
        """``module.method``."""
        return f"{self.module}.{self.name}"

    def latest(self, sample: str | None = None) -> Run:
        """Return the newest completed run of this method (on ``sample``, when given).

        The newest finish time wins; equal times go to the higher run id. A
        run that reused an earlier result counts, and its outputs are that
        run's.

        Raises:
            ReaderError: ``no-completed-run``.
        """
        rows = self._project._rows("latest_run", {"method_id": self.id, "sample": sample})
        if not rows:
            on = f" on sample {sample!r}" if sample is not None else ""
            raise ReaderError("no-completed-run",
                              f"Method {self.qualified_name} has no completed run{on}.")
        return Run(self._project, rows[0])

    def __repr__(self) -> str:
        return f"Method({self.qualified_name!r})"


# --- drafts: read from their files --------------------------------------------

def spell_draft_string(module: str, method: str, node: str, sample: str) -> str:
    """Spell a draft string, ``draft:<module>.<method>/<node>@<sample>``."""
    return f"{DRAFT_PREFIX}{module}.{method}/{node}@{sample}"


def parse_draft_string(text: str) -> tuple[str, str, str, str]:
    """Parse a draft string into its four parts; every part is required.

    The module may hold dots (the method is after the last one before the
    ``/``) and the node may hold ``@`` (the sample is after the last one).

    Args:
        text: ``draft:<module>.<method>/<node>@<sample>``.

    Returns:
        ``(module, method, node, sample)``.

    Raises:
        ReaderError: ``bad-draft-string``.
    """
    raw = str(text).strip()
    body = raw[len(DRAFT_PREFIX):] if raw.startswith(DRAFT_PREFIX) else ""
    qualified, _, rest = body.partition("/")
    module, _, method = qualified.rpartition(".")
    node, at, sample = rest.rpartition("@")
    if not (body and module and method and at and node and sample):
        raise ReaderError("bad-draft-string", MESSAGES["bad-draft-string"].format(
            text=raw, form=DRAFT_FORM))
    return module, method, node, sample


def _read_json_file(path: Path) -> Any:
    """Read one of wfc's JSON files whole, trying once more if it does not parse.

    The file is opened, read and closed at once: wfc replaces it whole, and an
    open handle would make that replace wait on Windows. A read that fails or
    does not parse is tried once more after :data:`REREAD_WAIT_SECONDS`; a
    second failure is a refusal, never an answer from part of the file.

    Args:
        path: The file.

    Returns:
        The parsed value, or ``None`` when there is no file.

    Raises:
        ReaderError: ``draft-unreadable``, naming the file.
    """
    detail = ""
    for attempt in range(2):
        if attempt:
            time.sleep(REREAD_WAIT_SECONDS)
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except FileNotFoundError:
            return None
        except OSError as exc:
            detail = f"{type(exc).__name__}: {exc}"
            continue
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError as exc:
            detail = f"not valid JSON: {exc}"
    raise ReaderError("draft-unreadable", MESSAGES["draft-unreadable"].format(
        path=path, wait=REREAD_WAIT_SECONDS, detail=detail))


def _draft_run_label(record: Row) -> str:
    """Name a draft run as wfc does: ``the draft run of HH:MM:SS in <pipeline>``."""
    stamp = str(record.get("started_at") or "")
    try:
        when = datetime.fromisoformat(stamp).astimezone().strftime("%H:%M:%S")
    except ValueError:
        when = stamp or "an unknown time"
    pipeline = record.get("pipeline_name") or record.get("pipeline_id")
    return f"the draft run of {when} in {pipeline}"


def _record_steps(record: Row) -> dict[str, dict[str, Row]]:
    """A record's steps by node then sample, skipping anything that is not an entry."""
    steps = record.get("steps")
    if not isinstance(steps, dict):
        return {}
    return {str(node): {str(sample): entry for sample, entry in by_sample.items()
                        if isinstance(entry, dict)}
            for node, by_sample in steps.items() if isinstance(by_sample, dict)}


class DraftStep:
    """One step of a draft's latest draft run. :meth:`output` gives an output's path.

    Attributes:
        node: The step's pipeline node.
        sample: The step's sample.
        status: ``running``, ``completed``, ``failed`` or ``cancelled``.
        params: The params the step ran with.
        metrics: The metrics it reported.
        outputs: Each output slot's absolute path.
        draft_string: The string that names this step wherever a run id goes.
    """

    def __init__(self, draft: Draft, node: str, sample: str, entry: Row) -> None:
        self.draft = draft
        self.node = node
        self.sample = sample
        self.status: str | None = entry.get("status")
        self.params: Any = entry.get("params")
        self.metrics: Any = entry.get("metrics")
        self.error_message: str | None = entry.get("error_message")
        self.started_at: str | None = entry.get("started_at")
        self.finished_at: str | None = entry.get("finished_at")
        raw = entry.get("outputs")
        self.outputs: dict[str, Path] = (
            {str(slot): draft.folder / str(rel) for slot, rel in raw.items()}
            if isinstance(raw, dict) else {})
        self.draft_string = spell_draft_string(draft.module, draft.method, node, sample)

    def output(self, slot: str | None = None) -> Path:
        """Return the path of one of the step's outputs, as wfc's draft lookup does.

        Args:
            slot: The output's slot; ``None`` takes the step's one output.

        Returns:
            The output's path in the draft's folder.

        Raises:
            ReaderError: ``draft-not-completed``, ``draft-name-output``,
                ``draft-unknown-output`` or ``draft-output-gone``.
        """
        if self.status != COMPLETED:
            raise ReaderError("draft-not-completed", MESSAGES["draft-not-completed"].format(
                string=self.draft_string, status=self.status))
        listing = ", ".join(self.outputs) or "(none)"
        if slot is None:
            if len(self.outputs) != 1:
                raise ReaderError("draft-name-output", MESSAGES["draft-name-output"].format(
                    string=self.draft_string, listing=listing))
            slot = next(iter(self.outputs))
        if slot not in self.outputs:
            raise ReaderError("draft-unknown-output", MESSAGES["draft-unknown-output"].format(
                string=self.draft_string, slot=slot, listing=listing))
        path = self.outputs[slot]
        if not path.exists():
            raise ReaderError("draft-output-gone", MESSAGES["draft-output-gone"].format(
                slot=slot, string=self.draft_string, path=path))
        return path

    def __repr__(self) -> str:
        return f"DraftStep({self.draft_string!r}, {self.status})"


class Draft:
    """A draft's latest draft run, read from its ``draft-run.json``.

    Attributes:
        module: The draft's module.
        method: The draft's method.
        folder: The draft's folder, where its results are.
        steps: One :class:`DraftStep` per step, by node then sample.
        record: The whole file, every output path made absolute.
    """

    def __init__(self, module: str, method: str, folder: Path, record: Row) -> None:
        self.module = module
        self.method = method
        self.folder = folder
        self.pipeline_id: str | None = record.get("pipeline_id")
        self.pipeline_name: str | None = record.get("pipeline_name")
        self.started_at: str | None = record.get("started_at")
        self.label = _draft_run_label(record)
        self._by_node = _record_steps(record)
        self.steps = [DraftStep(self, node, sample, entry)
                      for node, by_sample in self._by_node.items()
                      for sample, entry in by_sample.items()]
        self.record: Row = copy.deepcopy(record)
        for by_sample in _record_steps(self.record).values():
            for entry in by_sample.values():
                outputs = entry.get("outputs")
                if isinstance(outputs, dict):
                    entry["outputs"] = {slot: str(folder / str(rel))
                                        for slot, rel in outputs.items()}

    @property
    def qualified_name(self) -> str:
        """``module.method``."""
        return f"{self.module}.{self.method}"

    def _rows(self) -> list[tuple[str, str, str, str, str]]:
        return [(s.node, s.sample, str(s.status), ", ".join(s.outputs) or "-",
                 s.draft_string) for s in self.steps]

    def __repr__(self) -> str:
        header = ("node", "sample", "status", "outputs", "draft string")
        rows = [header, *self._rows()]
        widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
        lines = [f"Draft {self.qualified_name}: {self.label}.",
                 MESSAGES["draft-latest-only"]]
        lines += ["  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip()
                  for row in rows]
        return "\n".join(lines)

    def _repr_html_(self) -> str:
        import html

        cells = "".join(
            "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row) + "</tr>"
            for row in self._rows())
        head = "".join(f"<th>{h}</th>" for h in
                       ("node", "sample", "status", "outputs", "draft string"))
        return (f"<b>Draft {html.escape(self.qualified_name)}</b>: "
                f"{html.escape(self.label)}.<br>"
                f"<i>{html.escape(MESSAGES['draft-latest-only'])}</i>"
                f"<table><tr>{head}</tr>{cells}</table>")


class Project:
    """A connection to one wfc project; :func:`connect` makes it.

    Attributes:
        project_dir: The project root, as this process sees it.
        mode: ``host`` or ``session``.
    """

    def __init__(self, project_dir: Path, cache_dir: Path, source: Any, mode: str) -> None:
        self.project_dir = project_dir
        self.cache_dir = cache_dir
        self.mode = mode
        self._source = source
        self._probed = False

    # -- rows -----------------------------------------------------------------

    def _rows(self, name: str, params: Params | None = None) -> list[Row]:
        if not self._probed:
            self._probe()
        rows: list[Row] = self._source.rows(name, params)
        return rows

    def _probe(self) -> None:
        """Refuse a database that lacks a column the reader reads."""
        have = {(r["table"], r["column"]) for r in self._source.rows("columns")}
        missing = [f"{t}.{c}" for t, cols in READ_COLUMNS.items() for c in cols
                   if (t, c) not in have]
        if missing:
            raise ReaderError("schema", MESSAGES["schema"].format(
                command=HOST_COMMAND, upgrade=UPGRADE_COMMAND, missing=", ".join(missing)),
                command=HOST_COMMAND)
        self._probed = True

    # -- browse and fetch -----------------------------------------------------

    def samples(self) -> list[Sample]:
        """Every registered sample, by name."""
        return [Sample(self, r) for r in self._rows("samples")]

    def get_sample(self, name: str) -> Sample:
        """Return one registered sample.

        Raises:
            ReaderError: ``unknown-sample``.
        """
        rows = self._rows("sample", {"name": name})
        if not rows:
            raise ReaderError("unknown-sample", f"No sample named {name!r} is registered "
                                                f"in this project.")
        return Sample(self, rows[0])

    def methods(self) -> list[Method]:
        """Every registered method, by module then name."""
        return [Method(self, r) for r in self._rows("methods")]

    def get_method(self, name: str) -> Method:
        """Return one method by its name or its ``module.method`` name.

        Raises:
            ReaderError: ``unknown-method``, or ``ambiguous-method`` listing
                the ``module.method`` names to choose from.
        """
        rows = self._rows("methods_named", {"name": name})
        if not rows:
            raise ReaderError("unknown-method", f"No method named {name!r} is registered "
                                                f"in this project.")
        if len(rows) > 1:
            names = ", ".join(f"{r['module']}.{r['name']}" for r in rows)
            raise ReaderError("ambiguous-method",
                              f"Method name {name!r} is registered in more than one "
                              f"module; name one of: {names}.")
        return Method(self, rows[0])

    def runs(self, method: str | None = None, sample: str | None = None,
             status: str | None = None) -> list[Run]:
        """Recorded runs, oldest first, filtered by method name, sample and status."""
        method_id = self.get_method(method).id if method is not None else None
        return [Run(self, r) for r in self._rows(
            "runs", {"method_id": method_id, "sample": sample, "status": status})]

    def get_run(self, run: int | str) -> Run | DraftStep:
        """Return one recorded run by its id, or a draft step by its draft string.

        A draft string (``draft:<module>.<method>/<node>@<sample>``) names a
        step of that draft's latest draft run, read from its files.

        Raises:
            ReaderError: ``unknown-run``; for a draft string, the refusals of
                :meth:`get_draft` and ``bad-draft-string``, ``other-draft``,
                ``unknown-node`` or ``unknown-sample``.
        """
        if isinstance(run, str) and run.strip().startswith(DRAFT_PREFIX):
            return self._draft_step(run)
        try:
            run_id = int(run)
        except (TypeError, ValueError):
            raise ReaderError("unknown-run", f"{run!r} is not a run id.") from None
        rows = self._rows("run", {"run_id": run_id})
        if not rows:
            raise ReaderError("unknown-run", f"Run {run_id} not found.")
        return Run(self, rows[0])

    # -- drafts (their files, never the database) ----------------------------

    def _draft_folder(self, module: str, method: str) -> Path:
        return self._artifact_store() / DRAFTS_DIR_NAME / module / method

    def get_draft(self, name: str) -> Draft:
        """Return a draft's latest draft run, read from its ``draft-run.json``.

        Read from the project's files in a session as on the host; no
        database and no session link is used.

        Args:
            name: The draft's ``module.method``.

        Raises:
            ReaderError: ``bad-draft-name``, ``no-draft``, ``no-draft-run``,
                ``draft-unreadable`` or ``draft-format``.
        """
        module, _, method = str(name).strip().rpartition(".")
        if not module or not method:
            raise ReaderError("bad-draft-name", MESSAGES["bad-draft-name"].format(name=name))
        return self._read_draft(module, method)

    def _read_draft(self, module: str, method: str) -> Draft:
        """Read a draft's pointer, then its draft run, refusing as wfc's lookup does."""
        folder = self._draft_folder(module, method)
        qualified = f"{module}.{method}"
        pointer_path = folder / DRAFT_POINTER_FILENAME
        pointer = _read_json_file(pointer_path)
        if pointer is None:
            raise ReaderError("no-draft", MESSAGES["no-draft"].format(
                qualified=qualified, path=pointer_path))
        if not isinstance(pointer, dict):
            raise ReaderError("draft-unreadable", MESSAGES["draft-unreadable"].format(
                path=pointer_path, wait=REREAD_WAIT_SECONDS, detail="not a JSON object"))
        run_path = folder / DRAFT_RUN_FILENAME
        record = _read_json_file(run_path)
        if record is None:
            raise ReaderError("no-draft-run", MESSAGES["no-draft-run"].format(
                qualified=qualified, path=run_path))
        if not isinstance(record, dict):
            raise ReaderError("draft-unreadable", MESSAGES["draft-unreadable"].format(
                path=run_path, wait=REREAD_WAIT_SECONDS, detail="not a JSON object"))
        got = record.get("format", 1)
        if got not in DRAFT_RUN_FORMATS or isinstance(got, bool):
            raise ReaderError("draft-format", MESSAGES["draft-format"].format(
                command=UPGRADE_COMMAND, path=run_path, got=got,
                known=", ".join(str(f) for f in DRAFT_RUN_FORMATS)),
                command=UPGRADE_COMMAND)
        return Draft(module, method, folder, record)

    def _draft_step(self, text: str) -> DraftStep:
        """Find the step a draft string names in its draft's latest draft run."""
        module, method, node, sample = parse_draft_string(text)
        draft = self._read_draft(module, method)
        by_node = draft._by_node
        if node not in by_node:
            right = self._owner_elsewhere(draft, node, sample)
            if right is not None:
                raise ReaderError("other-draft", MESSAGES["other-draft"].format(
                    node=node, right=right))
            raise ReaderError("unknown-node", MESSAGES["unknown-node"].format(
                node=node, qualified=draft.qualified_name, label=draft.label,
                used=", ".join(sorted(by_node)) or "(none)"))
        by_sample = by_node[node]
        if sample not in by_sample:
            raise ReaderError("unknown-sample", MESSAGES["unknown-sample"].format(
                sample=sample, qualified=draft.qualified_name, node=node,
                label=draft.label, used=", ".join(sorted(by_sample)) or "(none)"))
        return DraftStep(draft, node, sample, by_sample[sample])

    def _owner_elsewhere(self, draft: Draft, node: str, sample: str) -> str | None:
        """The string of the draft that owns ``node`` in the same draft run's pipeline."""
        drafts = self._artifact_store() / DRAFTS_DIR_NAME
        if not drafts.is_dir():
            return None
        for pointer in sorted(drafts.glob(f"*/*/{DRAFT_POINTER_FILENAME}")):
            module, method = pointer.parent.parent.name, pointer.parent.name
            if (module, method) == (draft.module, draft.method):
                continue
            other = _read_json_file(pointer.parent / DRAFT_RUN_FILENAME)
            if (isinstance(other, dict) and other.get("pipeline_id") == draft.pipeline_id
                    and node in _record_steps(other)):
                return spell_draft_string(module, method, node, sample)
        return None

    # -- what is on this machine ------------------------------------------------

    def _cache_object(self, content_hash: str) -> Path:
        return self.cache_dir.joinpath(*CACHE_FILES_PARTS, content_hash[:2], content_hash[2:])

    def _artifact_store(self) -> Path:
        return self.project_dir / STATE_DIR_NAME / ARTIFACT_STORE_NAME

    def _output_rows(self, run: Run) -> list[Row]:
        """A run's output rows, a reused result's followed one step to its source."""
        rows = self._rows("run_outputs", {"run_id": run.id})
        if not rows and run.cache_source_run_id is not None:
            rows = self._rows("run_outputs", {"run_id": run.cache_source_run_id})
        return rows

    def _output_path(self, run: Run, slot: str) -> Path:
        rows = self._output_rows(run)
        if not rows:
            raise ReaderError("unknown-output", f"Run {run.id} has no recorded outputs.")
        if any(r.get("slot") is None for r in rows):
            raise ReaderError(
                "malformed-record",
                f"Run {run.id} has an output record that names no slot, so its outputs "
                f"are not read; run its step again.")
        listing = ", ".join(f"{r['slot']} ({r['output_name']})" for r in rows)
        row = next((r for r in rows if r["slot"] == slot), None)
        if row is None:
            raise ReaderError("unknown-output", f"Run {run.id} has no output '{slot}'. "
                                                f"Available outputs: {listing}")
        content_hash: str | None = row.get("content_hash")
        if not content_hash:
            raise ReaderError("not-archived",
                              f"Output '{slot}' of run {run.id} has not been archived "
                              f"(no content hash). Run `wfc cache archive` on the host "
                              f"first.", command="wfc cache archive")
        command = f"wfc cache pull --run {run.id} --slot {slot}"
        where = f"Run {run.id}, output '{slot}' (content_hash={content_hash})"
        obj = self._cache_object(content_hash)
        if not content_hash.endswith(DIR_HASH_SUFFIX):
            if obj.is_dir():
                raise ReaderError("malformed-entry",
                                  f"{where}: its cache address holds a directory tree, "
                                  f"not an object; run its step again.")
            if not obj.is_file():
                raise _not_here(where, command)
            return obj
        checkouts = self._artifact_store() / CHECKOUTS_DIR_NAME
        checkout = checkouts / content_hash
        stamp = checkouts / f"{content_hash}{CHECKOUT_STAMP_SUFFIX}"
        if not (checkout.is_dir() and stamp.is_file()):
            raise _not_here(f"{where}: its checked-out folder", command)
        return checkout

    def _sample_path(self, sample: Sample) -> Path:
        if sample.registration_mode != COPY_MODE:
            raise ReaderError(
                "not-a-copy",
                f"Sample {sample.name!r} is registered in {sample.registration_mode!r} "
                f"mode, so wfc keeps no read copy of it for the reader.")
        content_hash, name = sample.content_hash, sample.registered_name or ""
        if not content_hash:
            raise ReaderError("malformed-record",
                              f"Sample {sample.name!r} is a malformed record: its row "
                              f"carries no content hash.")
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            raise ReaderError("malformed-record",
                              f"Sample {sample.name!r} is a malformed record: its "
                              f"registered name {name!r} is not a bare file name.")
        folder = self._artifact_store() / SAMPLE_COPIES_DIR_NAME / content_hash
        copy = folder / name
        stamp = folder / f".{name}{SAMPLE_COPY_STAMP_SUFFIX}"
        if not (stamp.is_file() and os.path.lexists(copy)):
            raise _not_here(f"The read copy of sample {sample.name!r}",
                            f"wfc cache pull --sample {sample.name}")
        return copy

    def __repr__(self) -> str:
        return f"<wfc project {self.project_dir}, reading {self._source.describe()}>"

    def _repr_html_(self) -> str:
        import html

        return (f"<b>wfc project</b> {html.escape(str(self.project_dir))}<br>"
                f"reading {html.escape(self._source.describe())}")


def connect(project_dir: str | os.PathLike[str] | None = None) -> Project:
    """Connect to a wfc project to read its samples, runs and methods.

    In a session (``wfc jupyter``, ``wfc shell``, ``wfc exec``) the reader asks
    the session's wfc on the host; it never opens the database file there.
    On the host it reads the database file, read-only. In a recorded step it
    refuses: a step's data comes through its declared inputs.

    Args:
        project_dir: The project folder (or any folder inside it), on the
            host. ``None`` finds the project as wfc does. In a session the
            session's project is read, and a folder given must be it.

    Returns:
        The connection.

    Raises:
        ReaderError: ``recorded-step``, ``no-project`` or ``other-project``.
    """
    env = dict(os.environ)
    mode = reader_mode(env)
    if mode == MODE_STEP:
        raise ReaderError("recorded-step", MESSAGES["recorded-step"].format(
            run_var=RUN_DIR_VAR))
    if mode == MODE_SESSION:
        root = Path(env[PROJECT_VAR])
        if project_dir is not None and (os.path.normcase(os.path.realpath(project_dir))
                                        != os.path.normcase(os.path.realpath(root))):
            raise ReaderError("other-project", MESSAGES["other-project"].format(
                root=root, other=os.fspath(project_dir)))
        source = ServiceSource(env.get(READER_URL_VAR), env.get(READER_TOKEN_VAR),
                               env.get(SESSION_RELAUNCH_VAR))
        return Project(root, Path(env[CACHE_VAR]), source, MODE_SESSION)
    root = find_project_root(project_dir, env)
    db = root / STATE_DIR_NAME / DB_FILENAME
    return Project(root, root.joinpath(*DVC_CACHE_PARTS), FileSource(db), MODE_HOST)
