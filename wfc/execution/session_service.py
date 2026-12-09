"""The session read service: the rows a session's reader asks for, read live on the host.

A dev-loop session's container must not open the project database over its
bind mount (a container's SQLite cannot see the host's locks), so the wfc
process that launches the session runs this small service for as long as
the container runs. The reader inside asks it for rows.

- **Loopback, or the one private address given.** It listens on the address
  it is asked for, on a port the OS picks, and refuses every-interface
  addresses (``0.0.0.0``, ``::``, an empty host) and public ones before
  anything listens.
- **A token per service.** Random, never printed, logged or written to a
  file; sent in the ``X-Wfc-Token`` header and compared in constant time. A
  request without it, or with a wrong one, is refused (401) with a message
  that says nothing about the project.
- **Fixed queries only.** A request is a POST of JSON naming one query of
  :data:`QUERIES` and its parameters; the SQL lives here and every parameter
  is bound. An unknown name, an unknown or missing parameter, or anything
  else in the request (SQL text included) is refused.
- **Read-only and live.** Every answer is one read transaction on
  Persistence's read-only connection, opened for that request: one committed
  state, and a row committed after the service started is in the next
  answer. A database it cannot read is answered as a named error, never as
  an empty result.
- **A protocol number** (:data:`PROTOCOL`) in every answer, refusals
  included, so a reader that does not know it can refuse.
- **Quiet.** It prints nothing per request. An unexpected failure is
  answered 500 and logged at debug level with its traceback, never printed.

It serves plain rows; every rule above the rows (what is on this machine,
the refusals, ``latest``'s follow of a reused result) is the reader's. The
reader holds its own copy of these queries for the host's database file; a
parity test holds the two together. Nothing here comes from the canvas: the
service shares no server, port or route with it and runs with no canvas
process.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import socketserver
import sqlite3
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from axiom_annotations import Step, task

from ..persistence import database_url, read_only_connection

_log = logging.getLogger(__name__)

#: The answer format's version; every answer carries it as ``protocol``.
PROTOCOL = 1
#: The request header that carries the token.
TOKEN_HEADER = "X-Wfc-Token"
#: The one path a query is posted to.
QUERY_PATH = "/query"
#: The largest request body read, in bytes; a query request is tiny.
MAX_REQUEST_BYTES = 64 * 1024
#: The keys a request may hold.
REQUEST_KEYS = frozenset({"query", "params"})
#: The tables the reader reads; the ``columns`` query lists theirs.
READ_TABLES = ("samples", "runs", "run_outputs", "methods", "modules")

#: The status a finished run is recorded with.
_COMPLETED = "completed"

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


@dataclass(frozen=True)
class Query:
    """One fixed query: its SQL and the parameters a request may bind.

    Attributes:
        sql: The statement, with ``:name`` placeholders only.
        required: Parameters a request must give.
        optional: Parameters a request may give; an absent one binds ``NULL``.
    """

    sql: str
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()

    @property
    def parameters(self) -> tuple[str, ...]:
        """Every parameter the query binds."""
        return self.required + self.optional


#: The closed set of queries, by name. Each answers plain rows.
QUERIES: dict[str, Query] = {
    # Every column of the tables the reader reads, for its column probe.
    "columns": Query(" UNION ALL ".join(
        f"SELECT '{table}' AS \"table\", name AS \"column\" FROM pragma_table_info('{table}')"
        for table in READ_TABLES)),
    "sample": Query(f"SELECT {_SAMPLE_COLUMNS} FROM samples s WHERE s.name = :name",
                    required=("name",)),
    "samples": Query(f"SELECT {_SAMPLE_COLUMNS} FROM samples s ORDER BY s.name"),
    # One run, with the id of the run it reused (cache_source_run_id).
    "run": Query(f"SELECT {_RUN_COLUMNS} {_RUN_FROM} WHERE r.id = :run_id",
                 required=("run_id",)),
    # A run's own output rows; the reader follows a reused result itself.
    "run_outputs": Query(f"SELECT {_OUTPUT_COLUMNS} FROM run_outputs o "
                         "WHERE o.run_id = :run_id ORDER BY o.id",
                         required=("run_id",)),
    "runs": Query(f"SELECT {_RUN_COLUMNS} {_RUN_FROM} "
                  "WHERE (:method_id IS NULL OR r.method_id = :method_id) "
                  "AND (:sample IS NULL OR r.sample = :sample) "
                  "AND (:status IS NULL OR r.status = :status) ORDER BY r.id",
                  optional=("method_id", "sample", "status")),
    "methods": Query(f"SELECT {_METHOD_COLUMNS} {_METHOD_FROM} ORDER BY mo.name, m.name"),
    # The methods a name matches: the bare name, or module.method.
    "methods_named": Query(f"SELECT {_METHOD_COLUMNS} {_METHOD_FROM} "
                           "WHERE m.name = :name OR mo.name || '.' || m.name = :name "
                           "ORDER BY mo.name, m.name",
                           required=("name",)),
    # The newest completed run of a method (and sample): the newest finish
    # time, ties to the higher run id.
    "latest_run": Query(f"SELECT {_RUN_COLUMNS} {_RUN_FROM} "
                        f"WHERE r.method_id = :method_id AND r.status = '{_COMPLETED}' "
                        "AND (:sample IS NULL OR r.sample = :sample) "
                        "ORDER BY r.finished_at DESC, r.id DESC LIMIT 1",
                        required=("method_id",), optional=("sample",)),
}


class ReadServiceBindError(ValueError):
    """The read service was asked to listen on an address it never binds."""


class _Refusal(Exception):
    """A request answered with an error: its HTTP status, kind and message."""

    def __init__(self, status: int, kind: str, message: str, **extra: str):
        super().__init__(message)
        self.status = status
        self.kind = kind
        self.message = message
        self.extra = extra

    def payload(self) -> dict:
        """The answer's JSON body."""
        return {"protocol": PROTOCOL,
                "error": {"kind": self.kind, "message": self.message, **self.extra}}


#: What each SQLite error family means for a reader, by the error's code prefix.
_DATABASE_CAUSES = (
    (("SQLITE_BUSY", "SQLITE_LOCKED"), "locked",
     "another process held the database's lock past the busy timeout"),
    (("SQLITE_READONLY",), "journal",
     "an interrupted write left a journal that a writer has to roll back first"),
    (("SQLITE_CANTOPEN",), "unreachable", "the database file could not be opened"),
    (("SQLITE_NOTADB", "SQLITE_CORRUPT"), "malformed", "the database file is not readable"),
)


def _database_refusal(exc: Exception) -> _Refusal:
    """Name why the database could not be read; never an empty result."""
    code = getattr(exc, "sqlite_errorname", "") or ""
    cause, text = "unreadable", "the database could not be read"
    for prefixes, family, family_text in _DATABASE_CAUSES:
        if code.startswith(prefixes):
            cause, text = family, family_text
            break
    else:
        if "no such" in str(exc):
            cause, text = "schema", "the database lacks a table or column the query reads"
    return _Refusal(503, "database-unreadable",
                    f"The project database could not be read on the host: {text}.",
                    cause=cause)


def _parse_request(body: bytes) -> tuple[str, dict]:
    """Return ``(query name, bound parameters)`` from a request body, or refuse it."""
    try:
        request = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _Refusal(400, "bad-request", "A request is a JSON object.") from None
    if not isinstance(request, dict):
        raise _Refusal(400, "bad-request", "A request is a JSON object.")
    extra = sorted(set(request) - REQUEST_KEYS)
    if extra:
        raise _Refusal(400, "bad-request",
                       f"A request names a query and its parameters, nothing else: {extra}.")
    name = request.get("query")
    if not isinstance(name, str) or name not in QUERIES:
        raise _Refusal(400, "unknown-query",
                       f"Unknown query; the service answers {sorted(QUERIES)}.")
    query = QUERIES[name]
    params = request.get("params", {})
    if not isinstance(params, dict):
        raise _Refusal(400, "bad-request", "A request's params are a JSON object.")
    unknown = sorted(set(params) - set(query.parameters))
    if unknown:
        raise _Refusal(400, "unknown-parameter",
                       f"Query {name!r} takes {list(query.parameters)}, not {unknown}.")
    missing = [p for p in query.required if params.get(p) is None]
    if missing:
        raise _Refusal(400, "missing-parameter", f"Query {name!r} needs {missing}.")
    for key, value in params.items():
        if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int))):
            raise _Refusal(400, "bad-parameter",
                           f"Parameter {key!r} is a string, an integer or null.")
    return name, {p: params.get(p) for p in query.parameters}


def _answer(url: str, name: str, params: dict) -> list[dict]:
    """Run one fixed query in one read transaction on a read-only connection."""
    try:
        conn = read_only_connection(url)
    except ValueError:
        raise _Refusal(503, "database-unreadable",
                       "The project database is not a SQLite file this service reads.",
                       cause="unreadable") from None
    except sqlite3.Error as exc:
        raise _database_refusal(exc) from None
    try:
        conn.execute("BEGIN")
        cursor = conn.execute(QUERIES[name].sql, params)
        columns = [d[0] for d in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        conn.execute("COMMIT")
    except sqlite3.Error as exc:
        raise _database_refusal(exc) from None
    finally:
        conn.close()
    return rows


class _Handler(BaseHTTPRequestHandler):
    """Answers one request: token first, then the fixed query."""

    server: _Server  # the server this handler answers for, never a bare BaseServer
    server_version = "wfc-read-service"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 - the base class's name
        """Print nothing: the session's terminal is the user's."""

    def _reply(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self.close_connection = True
            raise _Refusal(411, "bad-request", "A request states its length.") from None
        if length < 0 or length > MAX_REQUEST_BYTES:
            self.close_connection = True
            raise _Refusal(413, "bad-request", "The request is too large.")
        return self.rfile.read(length)

    def _discard_body(self) -> None:
        """Read and drop a refused request's body, unparsed, before the reply.

        A body still arriving after the connection closes makes the host
        reset it, and the client then sees a broken connection instead of
        the refusal. A body with no usable length, or one past
        :data:`MAX_REQUEST_BYTES`, is never read: the connection closes.
        """
        self.close_connection = True
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if 0 < length <= MAX_REQUEST_BYTES:
            try:
                self.rfile.read(length)
            except OSError:
                pass

    def _admit(self) -> None:
        """Refuse a request without the token, not a POST, or not to the query path."""
        supplied = self.headers.get(TOKEN_HEADER, "").encode("utf-8")
        if not hmac.compare_digest(supplied, self.server.token.encode("utf-8")):
            raise _Refusal(401, "token-refused",
                           "The read service refused the request: missing or wrong token.")
        if self.command != "POST":
            raise _Refusal(405, "bad-request", "The read service answers POST only.")
        if self.path != QUERY_PATH:
            raise _Refusal(404, "bad-request", f"Queries are posted to {QUERY_PATH}.")

    def _serve(self) -> None:
        try:
            try:
                self._admit()
            except _Refusal:
                self._discard_body()
                raise
            name, params = _parse_request(self._body())
            rows = _answer(self.server.database_url, name, params)
            self._reply(200, {"protocol": PROTOCOL, "query": name, "rows": rows})
        except _Refusal as refusal:
            self._reply(refusal.status, refusal.payload())
        except Exception:
            # Never on the terminal (the service is quiet); kept at debug level,
            # traceback included, for whoever turns wfc's logging up.
            _log.debug("The read service failed to answer %s %s.", self.command,
                       self.path, exc_info=True)
            self._reply(500, {"protocol": PROTOCOL,
                              "error": {"kind": "internal",
                                        "message": "The read service failed to answer."}})

    do_POST = do_GET = do_PUT = do_DELETE = do_PATCH = _serve


class _Server(ThreadingHTTPServer):
    """The threading server, quiet, never reusing another socket's port."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, *, family, token: str, url: str, reuse: bool = False):
        self.address_family = family
        self.token = token
        self.database_url = url
        self.serve_error: BaseException | None = None
        # Off Windows, the port a restart asks for again may still hold the
        # first server's connections (open, or in TIME_WAIT); SO_REUSEADDR
        # there never lets two servers listen on one port. On Windows it would.
        self.allow_reuse_address = reuse
        super().__init__(address, _Handler)

    def serve(self) -> None:
        """Serve until shut down, keeping the error that ends serving, if any."""
        try:
            self.serve_forever(poll_interval=0.1)
        except BaseException as exc:  # noqa: BLE001 - kept for the watch's cause line
            self.serve_error = exc

    def server_bind(self):
        """Bind without the base class's reverse name lookup (slow on some hosts)."""
        socketserver.TCPServer.server_bind(self)
        host, self.server_port = self.server_address[:2]
        assert isinstance(host, str)  # getsockname() names an IP host as str
        self.server_name = host

    def handle_error(self, request, client_address):
        """Print nothing: a dropped connection is not the user's business."""


def _checked_bind_host(host: str):
    """Return ``host`` as an address the service may listen on, or refuse it."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ReadServiceBindError(
            f"The read service listens on a loopback or private IP address, not {host!r}."
        ) from None
    if address.is_unspecified:
        raise ReadServiceBindError(
            f"The read service never listens on every interface ({host!r}).")
    if not (address.is_loopback or address.is_private):
        raise ReadServiceBindError(
            f"The read service listens on a loopback or private address, not {host!r}.")
    return address


class SessionReadService:
    """A running read service: where it listens, its token, and how to stop it.

    The token is never shown in the object's text. Stopping closes the port
    and ends the serving thread; it is safe to call twice. Use it as a
    context manager to stop it on the way out.
    """

    def __init__(self, server: _Server, thread: threading.Thread):
        self._server = server
        self._thread = thread
        self._stopped = False
        self._stop_lock = threading.Lock()

    @property
    def host(self) -> str:
        """The address the service listens on."""
        host = self._server.server_address[0]
        assert isinstance(host, str)  # getsockname() names an IP host as str
        return host

    @property
    def port(self) -> int:
        """The port the OS picked."""
        return self._server.server_address[1]

    @property
    def token(self) -> str:
        """The token a request must carry in :data:`TOKEN_HEADER`."""
        return self._server.token

    @property
    def running(self) -> bool:
        """Whether the serving thread is alive."""
        return self._thread.is_alive()

    @property
    def error(self) -> BaseException | None:
        """The error that ended serving, or ``None`` (still serving, or stopped)."""
        return self._server.serve_error

    @property
    def database_url(self) -> str:
        """The database URL the service reads, fixed when it started."""
        return self._server.database_url

    def url_for(self, host: str | None = None) -> str:
        """Return the service's address as a client names it.

        Args:
            host: The host name the client reaches this machine by (a
                container's ``host.docker.internal``); the listening address
                when ``None``.

        Returns:
            ``http://<host>:<port>``.
        """
        host = host or self.host
        if ":" in host:
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    def stop(self) -> None:
        """Close the port and end the serving thread.

        A second call, from any thread, returns only once the port is closed:
        a restart on the same port right after a stop must be able to bind.
        """
        with self._stop_lock:
            if self._stopped:
                return
            self._server.shutdown()
            self._server.server_close()
            self._thread.join()
            self._stopped = True

    def __enter__(self) -> SessionReadService:
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def __repr__(self) -> str:
        state = "running" if self.running else "stopped"
        return f"SessionReadService({self.host}:{self.port}, {state})"


@task(purpose="Start the session read service: a token-guarded HTTP service on a "
              "port the OS picks, answering the reader's fixed queries from the "
              "project database, read-only and live, on a daemon thread",
      inputs="the address to listen on (loopback, or the one private address a "
             "container reaches the host by), the database URL (the URL rule's "
             "when none)",
      outputs="a running SessionReadService: host, port, token, stop()",
      critical="Loopback or the given private address only: 0.0.0.0, :: and an "
               "empty host are refused before anything listens. Read-only: every "
               "answer is one read transaction on Persistence's read-only "
               "connection. Fixed queries only, parameters bound. The token is "
               "never printed, logged or written to a file")
def start_read_service(bind_host: str = "127.0.0.1", *,
                       url: str | None = None, port: int = 0,
                       token: str | None = None) -> SessionReadService:
    """Start the read service and return it running.

    Args:
        bind_host: The IP address to listen on: a loopback address, or a
            private one (Docker on Linux's bridge gateway). Never
            ``0.0.0.0``, ``::`` or empty.
        url: The project database's URL; ``None`` applies Persistence's URL
            rule now, and the service reads that file for its whole life.
        port: The port to listen on; ``0`` lets the OS pick one. A session
            starting its service again passes the first one's port.
        token: The token to accept; ``None`` mints a new one. A session
            starting its service again passes the first one's token.

    Returns:
        The running service.

    Raises:
        ReadServiceBindError: ``bind_host`` is not an address the service
            listens on.
        OSError: The port is taken.
    """
    口 = Step(step_num=1, name="Check the address",
             purpose="Refuse every-interface, empty, non-IP and public addresses "
                     "before anything listens")
    address = _checked_bind_host(bind_host)

    口 = Step(step_num=2, name="Fix the database and the token",
             purpose="The URL rule's database, read for the service's life; a "
                     "random token held in memory only",
             outputs="url, token")
    url = url or database_url()
    token = token or secrets.token_urlsafe(32)

    口 = Step(step_num=3, name="Listen and serve",
             purpose="Bind the given port, or one the OS picks, on the checked "
                     "address and serve on a daemon thread",
             outputs="the running service")
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    # Every start sets SO_REUSEADDR off Windows, the first included: its
    # accepted connections inherit it, and Linux lets a restart bind the port
    # while such a connection is still open only when they all carry it.
    server = _Server((str(address), port), family=family, token=token, url=url,
                     reuse=os.name != "nt")
    thread = threading.Thread(target=server.serve, name="wfc-session-read-service",
                              daemon=True)
    thread.start()
    return SessionReadService(server, thread)
