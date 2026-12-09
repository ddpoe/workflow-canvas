"""The log readers the log routes share: a log's tail, and the stream's frames.

A run's logs (``routes/logs.py``) and an env build's log (``routes/envs.py``)
are read and streamed with one protocol: a one-shot tail, or server-sent
events (``stdout``/``stderr`` lines, each live line's ``id`` naming the
stdout and stderr byte offsets read through it, and one ``terminal`` event).
This module holds the file reads and the frames; each route reads its own
state (a run's row, a build's job file) and runs its own stream loop.
Every function here that reads a file blocks: the routes call it in a
worker thread.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, NamedTuple


class LogState(NamedTuple):
    """What the log readers take of a run's row, or of an env build's state."""

    status: str
    error_message: str | None
    error_traceback: str | None


def log_tail(path: Path | None, n: int, end: int | None = None) -> tuple[list[str], bool]:
    """Return the last ``n`` lines of ``path`` and whether any came before them.

    Reads backward from the end in 8 KiB chunks; never slurps the full file.

    Args:
        path: The log file; ``None`` (no log, as for an env build's stderr)
            reads as an empty one.
        n: The most lines to return.
        end: Read only the file's first ``end`` bytes (the size the caller
            took), or the whole file when None.

    Returns:
        ``(lines, truncated)``: up to ``n`` lines, in order, and True when the
        file holds lines before them.
    """
    if path is None or not path.exists():
        return [], False
    chunk_size = 8192
    buf = bytearray()
    newlines = 0
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell() if end is None else min(f.tell(), end)
        if n <= 0:
            return [], pos > 0
        while pos > 0 and newlines <= n:
            read = min(chunk_size, pos)
            pos -= read
            f.seek(pos)
            chunk = f.read(read)
            newlines += chunk.count(b"\n")
            buf[:0] = chunk
    lines = bytes(buf).decode("utf-8", errors="replace").splitlines()
    return lines[-n:], pos > 0 or len(lines) > n


def _log_tail_lines(path: Path | None, n: int, end: int | None = None) -> list[str]:
    """Return the last ``n`` lines of ``path`` (``log_tail`` without the flag).

    Args:
        path: The log file.
        n: The most lines to return.
        end: Read only the file's first ``end`` bytes, or all of it when None.
    """
    return log_tail(path, n, end)[0]


def _log_read_full_lines(path: Path | None) -> list[str]:
    if path is None or not path.exists():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def log_map_terminal_status(db_status: str) -> str:
    """The status a log answer says for a stored one: ``success`` for ``completed``."""
    return "success" if db_status == "completed" else db_status


def log_sse(payload: dict[str, Any], event_id: str | None = None) -> str:
    """One server-sent event carrying ``payload``, with ``event_id`` as its id when given."""
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}data: {json.dumps(payload)}\n\n"


def log_event_id(stdout_offset: int, stderr_offset: int) -> str:
    """The SSE id naming how far a live stream has read: ``<stdout>-<stderr>`` bytes."""
    return f"{stdout_offset}-{stderr_offset}"


def log_resume_offsets(last_event_id: str | None) -> tuple[int, int] | None:
    """The stdout and stderr byte offsets a reconnect's ``Last-Event-ID`` names.

    Args:
        last_event_id: The header's value, as the browser sent it.

    Returns:
        ``(stdout_offset, stderr_offset)``, or None when the header is absent
        or is not an id a log stream wrote.
    """
    if not last_event_id:
        return None
    parts = last_event_id.strip().split("-")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1])


def _log_file_size(path: Path | None) -> int:
    return path.stat().st_size if path is not None and path.exists() else 0


def terminal_frame(state: LogState | None) -> str:
    """The ``terminal`` event for a run in ``state`` (None: the row is gone)."""
    if state is None:
        return log_sse({"type": "terminal", "status": "unknown"})
    payload: dict[str, Any] = {
        "type": "terminal",
        "status": log_map_terminal_status(state.status),
    }
    if state.error_message is not None:
        payload["error_message"] = state.error_message
    if state.error_traceback is not None:
        payload["error_traceback"] = state.error_traceback
    return log_sse(payload)


def ended_run_frames(stdout_path: Path | None, stderr_path: Path | None, full: int,
                     tail: int, state: LogState) -> list[str]:
    """An ended run's whole stream: its log lines, then its terminal event (blocking)."""
    frames: list[str] = []
    for path, kind in ((stdout_path, "stdout"), (stderr_path, "stderr")):
        lines = _log_read_full_lines(path) if full else _log_tail_lines(path, tail)
        frames.extend(log_sse({"type": kind, "data": line}) for line in lines)
    frames.append(terminal_frame(state))
    return frames


def snapshot_frames(stdout_path: Path | None, stderr_path: Path | None,
                    tail: int) -> tuple[list[str], int, int]:
    """A live run's tail snapshot up to the sizes taken now, ending with its id (blocking).

    Returns:
        ``(frames, stdout_offset, stderr_offset)``.
    """
    stdout_offset = _log_file_size(stdout_path)
    stderr_offset = _log_file_size(stderr_path)
    frames = [log_sse({"type": "stdout", "data": line})
              for line in _log_tail_lines(stdout_path, tail, end=stdout_offset)]
    frames += [log_sse({"type": "stderr", "data": line})
               for line in _log_tail_lines(stderr_path, tail, end=stderr_offset)]
    frames.append(f"id: {log_event_id(stdout_offset, stderr_offset)}\n\n")
    return frames, stdout_offset, stderr_offset


def new_line_frames(stdout_path: Path | None, stderr_path: Path | None,
                    stdout_offset: int, stderr_offset: int
                    ) -> tuple[list[str], int, int]:
    """The lines written to two logs past the offsets, as events (blocking).

    A ``None`` path (an env build has one log) has no lines.

    Returns:
        ``(frames, stdout_offset, stderr_offset)``: one event per new
        non-empty line, each id naming the offsets read through it.
    """
    frames: list[str] = []
    for path, kind in ((stdout_path, "stdout"), (stderr_path, "stderr")):
        if path is None or not path.exists():
            continue
        size = path.stat().st_size
        offset = stdout_offset if kind == "stdout" else stderr_offset
        if size <= offset:
            continue
        with path.open("rb") as f:
            f.seek(offset)
            chunk = f.read(size - offset)
        for raw in chunk.splitlines(keepends=True):
            offset += len(raw)
            if kind == "stdout":
                stdout_offset = offset
            else:
                stderr_offset = offset
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                frames.append(log_sse({"type": kind, "data": line},
                                      log_event_id(stdout_offset, stderr_offset)))
    return frames, stdout_offset, stderr_offset
