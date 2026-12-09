"""Log routes: a run's stdout and stderr, as a one-shot tail or a server-sent event stream.

The file reads and the stream's frames are ``wfc.canvas.log_reader``'s, shared
with the env build log routes; this module reads the run's row and runs the
live stream's loop.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse
from sqlmodel import select

from ... import layout
from ...persistence import Run, get_session
from ..log_reader import (
    LogState,
    ended_run_frames,
    log_event_id,
    log_map_terminal_status,
    log_resume_offsets,
    log_sse,
    log_tail,
    new_line_frames,
    snapshot_frames,
    terminal_frame,
)
from ..models import RunLogsTail
from ..refusals import refuse
from ..state import _server_project_root

router = APIRouter()


# ---------------------------------------------------------------------------
# SSE log streaming — /api/wfc/run/{run_id}/stream-logs
# ---------------------------------------------------------------------------

_LOG_TERMINAL_STATUSES = {"completed", "success", "failed", "cancelled"}
_LOG_LIVE_POLL_SECONDS = 0.2
_LOG_LIVE_MAX_WALL_SECONDS = 60 * 60


def _read_run_state(rid: int) -> LogState | None:
    """Read run ``rid``'s status and error from the database (blocking).

    Returns:
        The run's state, or None when no run has that id.
    """
    with get_session() as session:
        row = session.exec(select(Run).where(Run.id == rid)).first()
    if row is None:
        return None
    return LogState(row.status or "unknown", row.error_message, row.error_traceback)


def _run_id_or_404(run_id: str) -> int:
    """The integer id ``run_id`` names, or the routes' 404 refusal."""
    try:
        return int(run_id)
    except (TypeError, ValueError) as exc:
        raise refuse(404, "not_found", f"Run not found: {run_id}") from exc


def _open_run(run_id: str) -> tuple[int, LogState, Path, Path]:
    """Read a run's state and find its two log files (blocking).

    Args:
        run_id: The id from the request path.

    Returns:
        ``(rid, state, stdout_path, stderr_path)``.

    Raises:
        HTTPException: The 404 refusal when no run has that id.
    """
    rid = _run_id_or_404(run_id)
    state = _read_run_state(rid)
    if state is None:
        raise refuse(404, "not_found", f"Run not found: {run_id}")
    run_dir = layout.run_archive_dir(_server_project_root(), rid)
    return rid, state, run_dir / "stdout.log", run_dir / "stderr.log"


def _poll_frames(rid: int, stdout_path: Path, stderr_path: Path, stdout_offset: int,
                 stderr_offset: int) -> tuple[LogState | None, list[str], int, int]:
    """One poll of a live run: its state, then the lines written past the offsets (blocking).

    The state is read before the files, so a run seen ended has had every
    line it wrote read.

    Returns:
        ``(state, frames, stdout_offset, stderr_offset)``: one event per new
        non-empty line, each id naming the offsets read through it.
    """
    state = _read_run_state(rid)
    frames, stdout_offset, stderr_offset = new_line_frames(
        stdout_path, stderr_path, stdout_offset, stderr_offset)
    return state, frames, stdout_offset, stderr_offset


@router.get("/api/wfc/run/{run_id}/logs", response_model=RunLogsTail)
def run_logs_tail(run_id: str, tail: int = Query(200, ge=0)) -> RunLogsTail:
    """A run's status and the last ``tail`` lines of its stdout and stderr, read once.

    ``truncated`` is True when either log holds lines before those returned.
    The status is the stream's: ``success`` for a completed run.
    """
    _rid, state, stdout_path, stderr_path = _open_run(run_id)
    stdout, stdout_cut = log_tail(stdout_path, tail)
    stderr, stderr_cut = log_tail(stderr_path, tail)
    return RunLogsTail(
        status=log_map_terminal_status(state.status),
        stdout=stdout,
        stderr=stderr,
        truncated=stdout_cut or stderr_cut,
        error_message=state.error_message,
    )


@router.get("/api/wfc/run/{run_id}/stream-logs")
async def stream_run_logs(run_id: str, full: int = 0, tail: int = 500,
                          last_event_id: str | None = Header(default=None)):
    """Stream a run's stdout/stderr as SSE events, ending with a `terminal` event.

    - Terminal runs (status in {completed, success, failed, cancelled})
      reached with no resume id: read the on-disk log files, emit each line
      as a `stdout`/`stderr` event, then emit the `terminal` event and
      close. ``?full=1`` returns the whole file; default tails the last
      ``tail`` lines (default 500).
    - Running runs: emit a tail snapshot, then poll the log files every
      ~200 ms, emit new lines as they appear, stop when the DB status
      transitions off ``running`` and emit a final `terminal` event. Each
      live line's event carries an SSE ``id`` naming the stdout and stderr
      byte offsets read through it (the snapshot's end is marked by an
      id-only frame). A reconnect sending that id as ``Last-Event-ID`` (the
      browser's auto-reconnect does) opens with an id-only frame naming
      the same offsets, then resumes from them with no snapshot, so no line
      repeats and none is missed across a server restart. A run that ended
      while the connection was down gets only the bytes after the offsets,
      then its `terminal` event. An absent or malformed id gets the
      snapshot, as a first connection does.

    Every database and file read runs in a worker thread, so a stream never
    holds the event loop while it waits on the disk or the database.
    """
    rid, state, stdout_path, stderr_path = await asyncio.to_thread(_open_run, run_id)
    resume = log_resume_offsets(last_event_id)

    async def stream():
        if state.status in _LOG_TERMINAL_STATUSES and resume is None:
            frames = await asyncio.to_thread(
                ended_run_frames, stdout_path, stderr_path, full, tail, state)
            for frame in frames:
                yield frame
            return

        if resume is not None:
            # A reconnect: carry on from where the last connection's id says.
            # One frame first, so the browser sees the reconnect answered
            # even while the step prints nothing. A run that ended meanwhile
            # gets the rest of its bytes from the loop, then its terminal.
            stdout_offset, stderr_offset = resume
            yield f"id: {log_event_id(stdout_offset, stderr_offset)}\n\n"
        else:
            # Live run: emit a tail snapshot up to the sizes taken now, mark
            # its end with an id, then the bytes written after it.
            frames, stdout_offset, stderr_offset = await asyncio.to_thread(
                snapshot_frames, stdout_path, stderr_path, tail)
            for frame in frames:
                yield frame

        elapsed = 0.0
        while True:
            cur, frames, stdout_offset, stderr_offset = await asyncio.to_thread(
                _poll_frames, rid, stdout_path, stderr_path, stdout_offset, stderr_offset)
            for frame in frames:
                yield frame
            if cur is None or cur.status != "running":
                yield terminal_frame(cur)
                return

            await asyncio.sleep(_LOG_LIVE_POLL_SECONDS)
            elapsed += _LOG_LIVE_POLL_SECONDS
            if elapsed >= _LOG_LIVE_MAX_WALL_SECONDS:
                yield log_sse({"type": "terminal", "status": cur.status})
                return

    return StreamingResponse(stream(), media_type="text/event-stream")
