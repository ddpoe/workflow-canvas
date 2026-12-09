"""Starting this project's canvas as a process of its own.

``start_canvas`` runs ``wfc canvas`` for the project the way a user would,
bound to this machine only, with ``--no-open`` (wfc-mcp opens the browser
itself) and ``--verbose`` (its log keeps the server's own lines). The canvas outlives wfc-mcp and owns nothing of
it: on Windows it has no console window and its own process group (so a
Ctrl+C in the agent's terminal does not reach it); elsewhere it has its own
session. Its stdin is the null device and its stdout and stderr go to the
project's ``.wfc/logs/canvas.log``, never to wfc-mcp's own pipes: an inherited
pipe would keep the agent's connection to wfc-mcp open after wfc-mcp closes.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from wfc import layout

from .canvas import DEFAULT_HOST

#: The host every canvas wfc-mcp starts binds.
HOST = DEFAULT_HOST

#: How many lines of the canvas log a failed start quotes.
LOG_TAIL_LINES = 20


def port_of(url: str, default: int) -> int:
    """The port *url* names, or *default* when it names none.

    Args:
        url: ``http://host:port``.
        default: The port when the url has none.

    Returns:
        The port number.
    """
    try:
        port = urlsplit(url).port
    except ValueError:
        port = None
    return port if port is not None else default


def start_canvas_process(project_root: Path, port: int) -> subprocess.Popen[bytes]:
    """Start ``wfc canvas`` for *project_root* on ``127.0.0.1:port``.

    Args:
        project_root: The project the canvas serves.
        port: The port it binds.

    Returns:
        The started process; wfc-mcp does not wait for it.
    """
    log_path = layout.canvas_log_path(project_root)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # wfc-mcp opens the browser itself (when the user's settings say so),
    # and the log file keeps the server's full log.
    command = [sys.executable, "-m", "wfc", "canvas", "--project-root", str(project_root),
               "--host", HOST, "--port", str(port), "--no-open", "--verbose"]
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    options: dict[str, object] = {}
    if sys.platform == "win32":
        options["creationflags"] = (subprocess.CREATE_NO_WINDOW
                                    | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        options["start_new_session"] = True
    with open(log_path, "ab") as log:
        return subprocess.Popen(command, cwd=project_root, env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                                **options)  # type: ignore[call-overload]


def log_tail(project_root: Path, lines: int = LOG_TAIL_LINES) -> str:
    """The last *lines* lines of the project's canvas log, or empty when it cannot be read."""
    try:
        with open(layout.canvas_log_path(project_root), encoding="utf-8",
                  errors="replace") as log:
            return "".join(deque(log, maxlen=lines)).rstrip()
    except OSError:
        return ""
