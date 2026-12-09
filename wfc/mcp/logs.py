"""wfc-mcp's log: ``.wfc/logs/mcp.log`` and stderr, never stdout.

Every line names the process (``pid=``), so the lines of two wfc-mcp
processes in one project's log can be told apart. The level comes from
``WFC_MCP_LOG_LEVEL`` (``INFO`` when unset). The handlers go on the root
logger before the ``MCPServer`` is built, so the SDK's own
``logging.basicConfig`` (a stderr handler) finds handlers there and does
nothing: these two handlers replace it.
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from wfc import layout

#: The logger every wfc-mcp module writes through.
LOGGER_NAME = "wfc.mcp"

#: The environment variable naming the level (``DEBUG``, ``INFO``, ...).
LEVEL_ENV_VAR = "WFC_MCP_LOG_LEVEL"

#: The log rotates at this size, keeping this many old files.
MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 3

#: One line: time, process, level, logger, message.
LINE_FORMAT = "%(asctime)s pid=%(process)d %(levelname)s %(name)s: %(message)s"

#: Libraries that log every request at INFO; they speak only at WARNING.
_QUIET_LOGGERS = ("httpx", "httpcore")

logger = logging.getLogger(LOGGER_NAME)


def log_level() -> int:
    """The level ``WFC_MCP_LOG_LEVEL`` names, ``INFO`` when it is unset or unknown.

    Returns:
        A :mod:`logging` level number.
    """
    name = os.environ.get(LEVEL_ENV_VAR, "").strip().upper()
    level = logging.getLevelName(name) if name else logging.INFO
    return level if isinstance(level, int) else logging.INFO


def configure_logging(project_root: Path | None) -> Path | None:
    """Send every log line to the project's ``mcp.log`` and to stderr.

    Removes whatever handlers the root logger holds and installs the two,
    so no line can reach stdout (the protocol's channel).

    Args:
        project_root: The project wfc-mcp works in, or None when none
            resolved (stderr only).

    Returns:
        The log file's path, or None when there is no project.
    """
    formatter = logging.Formatter(LINE_FORMAT)
    handlers: list[logging.Handler] = []
    log_path = None
    if project_root is not None:
        log_path = layout.mcp_log_path(project_root)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(
            log_path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"))
    handlers.append(logging.StreamHandler(sys.stderr))
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    root.setLevel(log_level())
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return log_path
