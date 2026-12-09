"""Telling the user the canvas is ready: one link, once the canvas answers.

``wfc canvas`` and ``wfc demo`` start the server and, beside it, ask the
canvas's own status address (``GET /api/wfc/status``) until it answers. When
the answer names this project, the browser is opened on the link (unless the
caller says not to) and one banner prints the link. Anything else that
answers there (another project's canvas, something that is not a canvas)
ends the wait with nothing printed: the server's own error says the port is
taken. The wait also ends when the server does.
"""

from __future__ import annotations

import ipaddress
import json
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from .. import layout

#: The route that names the project a canvas serves.
STATUS_PATH = "/api/wfc/status"

#: Seconds between two status requests while the canvas does not answer.
POLL_SECONDS = 0.2

#: Seconds one status request may take, connecting included.
ASK_SECONDS = 1.0

#: What prints when a canvas that was ready stops.
STOPPED_LINE = "The wfc canvas stopped."

#: The status request goes straight to the canvas, never through a proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def starting_line(project_root: Path) -> str:
    """The line printed before the canvas answers."""
    return f"Starting the wfc canvas for {project_root} ..."


def is_this_computer(host: str) -> bool:
    """Whether *host* binds this computer's own address only (a loopback address).

    Args:
        host: The host the server binds.

    Returns:
        True for ``localhost`` and loopback addresses; False for a wildcard
        (``0.0.0.0``) or an address other computers can reach.
    """
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def banner(link: str, *, opened: bool, host: str) -> str:
    """The banner printed once the canvas answers.

    Args:
        link: The link the user opens.
        opened: Whether the browser was opened on it.
        host: The host the server binds; another computer's reach replaces
            the sentence about ``127.0.0.1``.

    Returns:
        The banner's lines, without a trailing newline.
    """
    first = "It is open in your browser." if opened else "Open the link in your browser."
    if is_this_computer(host):
        reach = "127.0.0.1 means this computer: the link works only here."
    else:
        reach = f"Other computers that can reach this one can open it too (--host {host})."
    return ("The wfc canvas is ready:\n\n"
            f"  {link}\n\n"
            f"{first} {reach}\n"
            "Keep this window open while you use the canvas. Press Ctrl+C here to stop it.")


def ask_status(url: str, project_root: Path) -> str:
    """Ask the canvas at *url* which project it serves.

    Args:
        url: ``http://host:port``.
        project_root: This project.

    Returns:
        ``"ours"`` when it names this project, ``"other"`` when something
        answers that is not this project's canvas, ``"down"`` when nothing
        answers in time.
    """
    try:
        with _OPENER.open(url + STATUS_PATH, timeout=ASK_SECONDS) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError:
        return "other"
    except (urllib.error.URLError, OSError):
        return "down"
    except ValueError:
        return "other"
    theirs = body.get("projectRoot") if isinstance(body, dict) else None
    if isinstance(theirs, str) and layout.same_path(theirs, project_root):
        return "ours"
    return "other"


def open_in_browser(link: str) -> bool:
    """Open *link* in the user's browser; False when none could be opened."""
    try:
        return bool(webbrowser.open(link))
    except webbrowser.Error:
        return False


class ReadyWait:
    """The wait beside the server: ask until the canvas answers, then announce it once.

    Args:
        url: Where the canvas answers on this computer.
        link: The link the banner prints and the browser opens.
        project_root: This project.
        host: The host the server binds.
        open_browser: Whether to open the browser on the link.
    """

    def __init__(self, url: str, link: str, project_root: Path, host: str, *,
                 open_browser: bool) -> None:
        self.url = url
        self.link = link
        self.project_root = project_root
        self.host = host
        self.open_browser = open_browser
        #: Set when the server has ended: the wait stops asking.
        self.server_ended = threading.Event()
        #: Set once the banner is printed.
        self.announced = threading.Event()
        self._thread = threading.Thread(target=self._run, name="wfc-canvas-ready",
                                        daemon=True)

    def start(self) -> None:
        """Start asking, beside the server."""
        self._thread.start()

    def stop(self) -> None:
        """The server has ended: stop asking, and let a banner already due print."""
        self.server_ended.set()
        self._thread.join(timeout=ASK_SECONDS + 1.0)

    def _run(self) -> None:
        """Ask until the canvas answers or the server ends; announce this project's."""
        while not self.server_ended.is_set():
            state = ask_status(self.url, self.project_root)
            if state == "ours":
                opened = self.open_browser and open_in_browser(self.link)
                print(banner(self.link, opened=opened, host=self.host), flush=True)
                self.announced.set()
                return
            if state == "other":
                return
            self.server_ended.wait(POLL_SECONDS)
