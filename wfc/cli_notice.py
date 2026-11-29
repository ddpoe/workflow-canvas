"""The CLI's update notice: its settings, ``wfc doctor``'s version row and the one line.

Project git (``wfc.release``) owns the check and takes the settings and the
files as values; Persistence owns ``[updates]``; Layout owns the paths under
``~/.wfc/``. This module is the CLI's side: it reads the settings for the
project a command runs in, hands them over, and words the answer.

Public functions:
  update_settings(root)   ``[updates]`` of the project at *root*; the defaults outside one.
  version_row(root)       ``wfc doctor``'s version row, from the check run now.
  start_update_refresh()  Start the background check when it is due (the long-running commands).
  update_line(version)    The one line a command prints when a newer wfc is out.
  print_update_line()     Print that line on stderr when it is due, and record it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from . import confirm, layout, release

if TYPE_CHECKING:
    from .execution import CheckResult

#: The name of ``wfc doctor``'s version row.
VERSION_ROW_NAME = "wfc version"


def update_settings(root: Path) -> dict:
    """Return the update settings a command at *root* honours.

    Args:
        root: The project root, or any directory outside a project.

    Returns:
        ``{"check", "prereleases"}``: the project's ``[updates]``; outside a
        project (no ``wf-canvas.toml``) the check is on and pre-releases
        follow the install.

    Raises:
        ValueError: The project's ``wf-canvas.toml`` is invalid; the message
            is the config's own refusal.
    """
    from .persistence import read_config

    try:
        updates = read_config(root)["updates"]
    except FileNotFoundError:
        return {"check": True, "prereleases": None}
    return {"check": updates["check"], "prereleases": updates["prereleases"]}


def version_row(root: Path) -> CheckResult:
    """Build ``wfc doctor``'s version row, running the update check now.

    The check runs in the calling thread and is waited for: it asks PyPI
    only when the cached answer is missing or a day old, and its own
    timeout bounds the wait. The row is ok when up to date, when a newer
    version is out and when the check is off; it warns when the check could
    not be made, saying why: PyPI's answer, the config's own refusal for an
    invalid ``wf-canvas.toml``, or that the file could not be read. It never
    fails and never raises for the project's config.

    Args:
        root: The project root, or any directory outside a project.

    Returns:
        The row, named ``wfc version``.
    """
    from .execution import CheckResult

    installed = release.installed_wfc_version()
    shown = installed or "unknown"
    try:
        settings = update_settings(root)
    except ValueError as exc:
        return CheckResult(VERSION_ROW_NAME, "warn", f"{shown} (could not check: {exc})")
    except OSError:
        return CheckResult(
            VERSION_ROW_NAME, "warn",
            f"{shown} (could not check: {layout.marker_path(root).name} could not be read)")
    status = release.update_status(
        installed, check=settings["check"], prereleases=settings["prereleases"],
        path=layout.update_check_path(Path.home()))
    if status["state"] == "newer":
        return CheckResult(VERSION_ROW_NAME, "ok",
                           f"{shown} — {status['version']} is out: {status['command']}")
    if status["state"] == "current":
        return CheckResult(VERSION_ROW_NAME, "ok", f"{shown} (up to date)")
    if status["state"] == "off":
        return CheckResult(VERSION_ROW_NAME, "ok", f"{shown} (update check is off)")
    return CheckResult(VERSION_ROW_NAME, "warn",
                       f"{shown} (could not check: {status['reason']})")


def start_update_refresh(root: Path | None = None) -> bool:
    """Start the background update check when it is due, for a long-running command.

    The check runs on a daemon thread (``release.start_update_check``): it
    asks PyPI only when the cached answer is missing or a day old, and the
    command neither waits for it nor is held at exit by it. With the
    settings at *root* turning the check off, nothing is read, sent or
    started. Whatever goes wrong (an invalid ``wf-canvas.toml``, an
    unreadable answer, a thread that cannot start), nothing is started and
    nothing is raised.

    Args:
        root: The project root, or a directory outside a project; the
            project the process is in (else its working directory) when None.

    Returns:
        True when a check was started.
    """
    try:
        if root is None:
            from .execution.readiness import default_project_dir
            root = default_project_dir()
        settings = update_settings(root)
        if not settings["check"]:
            return False
        installed = release.installed_wfc_version()
        path = layout.update_check_path(Path.home())
        if not release.update_check_due(installed, check=True,
                                        prereleases=settings["prereleases"], path=path):
            return False
        return release.start_update_check(installed, check=True,
                                          prereleases=settings["prereleases"], path=path)
    except Exception:  # noqa: BLE001 - the check never gets in a command's way
        return False


def update_line(version: str) -> str:
    """Return the terminal's update line naming *version*.

    Args:
        version: The offered wfc version.
    """
    return f"A newer wfc is out: {version} — wfc doctor for details"


def print_update_line(root: Path | None = None) -> None:
    """Print the update line on stderr when one is due, and record it.

    Due means: stderr is a terminal, the settings at *root* leave the check
    on, the check's cached answer offers a version newer than the installed
    one, and no line was printed for that version today. Only the cached
    answer and the line's own record are read: no request is sent and
    nothing is waited for. Whatever goes wrong (an invalid
    ``wf-canvas.toml``, an unreadable answer, a home that cannot be
    written), nothing is printed and nothing is raised.

    Args:
        root: The project root, or a directory outside a project; the
            project the process is in (else its working directory) when None.
    """
    try:
        if not confirm.stderr_is_terminal():
            return
        if root is None:
            from .execution.readiness import default_project_dir
            root = default_project_dir()
        settings = update_settings(root)
        notice_path = layout.update_notice_path(Path.home())
        version = release.update_notice_due(
            release.installed_wfc_version(), check=settings["check"],
            prereleases=settings["prereleases"],
            path=layout.update_check_path(Path.home()), notice_path=notice_path)
        if version is None:
            return
        sys.stdout.flush()
        print(update_line(version), file=sys.stderr)
        release.record_update_notice(version, notice_path=notice_path)
    except Exception:  # noqa: BLE001 - the notice never gets in a command's way
        return
