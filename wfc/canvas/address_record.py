"""The running canvas's address record, ``.wfc/canvas.json``.

While ``wfc canvas`` or ``wfc demo`` serves a project, the project holds one
record naming where: ``{url, pid, created, projectRoot}``. ``pid`` and
``created`` name the serving process as Execution names a process
(:class:`wfc.execution.ProcessIdentity`), so a reused pid is never taken for
it. The record is removed on a clean exit; a record whose process is gone
(the canvas was killed) reads as no record.

:func:`serve_canvas` is the one place a canvas is served from the command
line: it writes the record, runs the server and removes the record.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import layout
from ..execution import ProcessIdentity, ProcessState, probe_process, process_identity

#: Hosts that bind every interface: a client on this machine reaches them
#: through loopback, so the record names loopback.
_WILDCARD_HOSTS = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}


@dataclass(frozen=True)
class CanvasRecord:
    """Where a project's canvas serves.

    Attributes:
        url: The address a client on this machine opens, ``http://host:port``.
        process: The serving process.
        project_root: The project it serves.
    """

    url: str
    process: ProcessIdentity
    project_root: str

    def to_json(self) -> dict[str, object]:
        """The record as the file holds it."""
        return {"url": self.url, "pid": self.process.pid,
                "created": self.process.created, "projectRoot": self.project_root}


def canvas_url(host: str, port: int) -> str:
    """The url a client on this machine opens for a canvas bound to *host*:*port*.

    Args:
        host: The host the server binds (a wildcard names loopback).
        port: The port it binds.

    Returns:
        ``http://<host>:<port>``, an IPv6 host in brackets.
    """
    host = _WILDCARD_HOSTS.get(host, host)
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{port}"


def write_canvas_record(project_root: Path, url: str) -> CanvasRecord:
    """Record that this process serves *project_root*'s canvas at *url*.

    Args:
        project_root: The project served.
        url: The address the canvas serves at.

    Returns:
        The record written (a temp file renamed over the old one).
    """
    record = CanvasRecord(url=url, process=process_identity(os.getpid()),
                          project_root=str(project_root))
    path = layout.canvas_record_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.part")
    temp.write_text(json.dumps(record.to_json(), indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    os.replace(temp, path)
    return record


def _read_raw(project_root: Path) -> CanvasRecord | None:
    """The record as written, live or not; None when absent or unreadable."""
    try:
        data = json.loads(layout.canvas_record_path(project_root)
                          .read_text(encoding="utf-8"))
        return CanvasRecord(url=str(data["url"]),
                            process=ProcessIdentity.from_json(data),
                            project_root=str(data["projectRoot"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read_canvas_record(project_root: Path) -> CanvasRecord | None:
    """The project's canvas record, when the canvas it names still runs.

    Args:
        project_root: The project.

    Returns:
        The record, or None when there is none, it cannot be read, or its
        process is gone (or its pid now names another process).
    """
    record = _read_raw(project_root)
    if record is None or probe_process(record.process) is not ProcessState.ALIVE:
        return None
    return record


def remove_canvas_record(project_root: Path, record: CanvasRecord) -> None:
    """Remove the project's record if it is still *record* (another canvas's stays).

    Args:
        project_root: The project.
        record: The record this process wrote.
    """
    if _read_raw(project_root) != record:
        return
    try:
        layout.canvas_record_path(project_root).unlink()
    except OSError:
        pass


def serve_canvas(project_root: Path, host: str, port: int, *, reload: bool = False,
                 verbose: bool = False, open_browser: bool = True,
                 link: str | None = None) -> None:
    """Serve the canvas app for *project_root*, recording its address while it serves.

    Blocks until the server stops; the record is removed however it stops
    short of the process being killed. A live record of another process
    (Execution's liveness) is left alone: this canvas still serves, without
    a record, and one line says the record still names the other canvas, so
    a second start (on another port, or one whose bind fails) never takes
    the first canvas's record with it. Only the record this call wrote is
    removed.

    One line says the canvas is starting. Beside the server, a wait
    (:class:`wfc.canvas.ready.ReadyWait`) asks the canvas's status address
    until it answers for this project, then opens the browser on *link*
    (unless *open_browser* is False) and prints one banner; a canvas that
    was announced prints one line when it stops. Unless *verbose*, the
    server's startup and request lines are off (warnings and errors show).
    With *reload*, the banner prints once: reloads restart the server's
    worker, not this wait.

    Args:
        project_root: The project served.
        host: The host to bind.
        port: The port to bind.
        reload: Restart the server when wfc's source changes.
        verbose: Show the server's own log: its startup and request lines.
        open_browser: Open the browser on the link once the canvas answers.
        link: The link the banner prints and the browser opens (default:
            the canvas's address).
    """
    import uvicorn

    from .ready import STOPPED_LINE, ReadyWait, starting_line

    url = canvas_url(host, port)
    print(starting_line(project_root), flush=True)
    record: CanvasRecord | None = None
    live = read_canvas_record(project_root)
    if live is not None and live.process.pid != os.getpid():
        print(f"The address record still names the canvas at {live.url} "
              f"(process {live.process.pid}); this canvas at {url} is not recorded.")
    else:
        record = write_canvas_record(project_root, url)
    wait: ReadyWait | None = None
    # Another live canvas recorded at this very address answers for this
    # project too: what answers there is not this server, so no banner.
    if record is not None or (live is not None and live.url != url):
        wait = ReadyWait(url, link or url, project_root, host, open_browser=open_browser)
    quiet: dict[str, Any] = {} if verbose else {"log_level": "warning",
                                                  "access_log": False}
    if wait is not None:
        wait.start()
    try:
        uvicorn.run("wfc.canvas.server:app", host=host, port=port, reload=reload, **quiet)
    finally:
        if wait is not None:
            wait.stop()
        if record is not None:
            remove_canvas_record(project_root, record)
    if wait is not None and wait.announced.is_set():
        print(STOPPED_LINE, flush=True)
