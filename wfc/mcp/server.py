"""The wfc-mcp server: one ``MCPServer`` over one shared ``httpx.AsyncClient``.

:func:`build_server` makes the server for a project; :func:`serve` is what
``wfc mcp`` runs: it resolves the project, sets up the log, builds the
server and serves it over stdio until the client closes it.

OpenTelemetry: ``mcp`` 2.3 always installs its OpenTelemetry middleware.
With no OpenTelemetry SDK configured it records nothing and writes nothing,
so it is left on (``wfc mcp``'s stdio test shows nothing but protocol
messages on stdout).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

import httpx
from mcp.server.mcpserver import MCPServer

from wfc import layout

from .arguments import refuse_unknown_arguments
from .calls import Calls, Limits
from .canvas import Canvas
from .guide import instructions
from .logs import configure_logging, logger
from .watchdog import long_call_seconds, watch


@dataclass
class Session:
    """What every tool of one server shares.

    Attributes:
        canvas: This project's canvas (its client is set while the server runs).
        calls: The calls in flight.
        open_browser: Whether ``start_canvas`` opens the browser.
        start_lock: Held while ``start_canvas`` starts a canvas, so two
            calls at once start one.
    """

    canvas: Canvas
    calls: Calls
    open_browser: bool = True
    start_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def project_root(self) -> Path | None:
        """The project wfc-mcp works in, or None."""
        return self.canvas.project_root


def _version() -> str:
    """Return wfc's installed version, or empty when it cannot be read."""
    try:
        return metadata.version("workflow-canvas")
    except metadata.PackageNotFoundError:
        return ""


def build_server(project_root: Path | None, *, root_error: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 open_browser: bool = True, limits: Limits | None = None) -> MCPServer:
    """Build the server for one project.

    Args:
        project_root: The project, or None when none resolved (every tool
            that needs it then refuses, naming *root_error*).
        root_error: Why no project resolved.
        transport: The shared client's transport; None sends real HTTP.
        open_browser: Whether ``start_canvas`` opens the browser.
        limits: The request limits by kind (D-1's when None).

    Returns:
        The server, its tools registered.
    """
    from .tools import register_tools

    limits = limits or Limits()
    session = Session(canvas=Canvas(project_root, root_error, limits),
                      calls=Calls(limits), open_browser=open_browser)

    @contextlib.asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[Session]:
        timeout = httpx.Timeout(limits.read, connect=limits.connect)
        async with httpx.AsyncClient(transport=transport, timeout=timeout) as client:
            session.canvas.client = client
            watchdog = asyncio.create_task(watch(session.calls, long_call=long_call_seconds()))
            try:
                yield session
            finally:
                watchdog.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watchdog
                session.canvas.client = None

    server = MCPServer(name="wfc", version=_version(), instructions=instructions(),
                       lifespan=lifespan)
    server.middleware.append(refuse_unknown_arguments(server))
    register_tools(server, session)
    return server


def resolve_root(project_root: str | None) -> tuple[Path | None, str | None]:
    """The project ``wfc mcp`` works in: ``--project-root``, else Layout's rule.

    Args:
        project_root: The ``--project-root`` argument, or None.

    Returns:
        ``(root, None)``, or ``(None, why)`` when no project resolves.
    """
    override = project_root or os.environ.get(layout.ROOT_ENV_VAR)
    try:
        return layout.resolve_project_root(override, Path.cwd()), None
    except RuntimeError as exc:
        return None, str(exc)


def serve(project_root: str | None) -> int:
    """Run wfc-mcp over stdio until the client closes it.

    A project that does not resolve still starts the server: every tool that
    needs the project refuses, saying why, so the agent can tell the user.

    Args:
        project_root: The ``--project-root`` argument, or None.

    Returns:
        The exit code, 0.
    """
    root, error = resolve_root(project_root)
    log_path = configure_logging(root)
    if root is None:
        logger.warning("wfc-mcp has no project: %s", error)
    logger.info("wfc-mcp %s starting for %s (log %s)", _version(), root, log_path)
    server = build_server(root, root_error=error)
    server.run("stdio")
    logger.info("wfc-mcp stopped")
    return 0
