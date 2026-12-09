"""Process state of the canvas server.

The job table, the archive job and its progress writer, the provider
binding with its refusal, the open canvas tabs with the pipelines drawn
for them (``CanvasTabs``), and the env builds this server started
(``EnvBuilds``). Route modules read these; this module imports
neither the app module nor any route module.

``_wfc_provider`` is rebound by ``lifespan`` and ``POST /api/wfc/load``,
so readers go through this module (``state._wfc_provider``) or
``_require_provider``, never a from-import copy.
"""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

from ..persistence import get_session
from ..persistence import project_root as _resolve_project_root
from ..storage import unarchived_outputs
from .refusals import NoProjectError
from .wfc_provider import WfcProvider

# ---------------------------------------------------------------------------
# Provider state
# ---------------------------------------------------------------------------

_wfc_provider: WfcProvider | None = None

# ---------------------------------------------------------------------------
# Active job tracking (one entry per submitted pipeline)
# ---------------------------------------------------------------------------

_active_jobs: dict[str, dict[str, Any]] = {}

# ---------------------------------------------------------------------------
# Reached pipelines: ones another process (or this server before a restart)
# runs, which the status or cancel route answered from their pipeline record
# and a readable frozen document. Each entry holds the step map and log
# directory the status route reads, so the route keeps answering from the
# rows once the record is gone (the pipeline ended or was closed out), as it
# does for an ended in-memory job. A pipeline answered without a record, or
# without a readable frozen document, is never kept here.
# ---------------------------------------------------------------------------

_reached_pipelines: dict[str, dict[str, Any]] = {}

# ---------------------------------------------------------------------------
# Archive job tracking (single archive pass at a time)
# ---------------------------------------------------------------------------

_archive_job: dict[str, Any] = {"thread": None, "progress": None}
_archive_lock = threading.RLock()


def _pipeline_running() -> bool:
    """True while any submitted pipeline's run thread is alive."""
    return any(
        j.get("thread") is not None and j["thread"].is_alive()
        for j in _active_jobs.values()
    )


def _server_project_root() -> Path:
    """The one project this server serves — the canonical resolver's answer.

    ``WFC_PROJECT_ROOT`` (set by ``wfc canvas``) validated against the
    marker, else the upward walk from the process cwd, else the resolver's
    ``RuntimeError``. Never the cwd as a fallback: a handler that cannot
    resolve a project errors instead of serving whatever directory the
    server process happens to sit in.

    Raises:
        NoProjectError: No project resolves (a ``RuntimeError``, so a caller
            that catches the resolver's error keeps working; the app answers
            a 503 ``no_project``).
    """
    try:
        return _resolve_project_root()
    except NoProjectError:
        raise
    except RuntimeError as exc:
        raise NoProjectError(str(exc)) from exc


def _pending_archive_snapshot() -> dict[str, Any]:
    """Group unarchived outputs by run — the initial progress payload.

    Reads Storage's ``unarchived_outputs``, the selection ``archive_outputs``
    archives: RunOutput rows with NULL content_hash on completed runs.
    """
    per_run: dict[int, dict[str, Any]] = {}
    with get_session() as session:
        for ro, run in unarchived_outputs(session):
            entry = per_run.get(ro.run_id)
            if entry is None:
                try:
                    method_name = run.method.name if run.method else None
                except Exception:
                    method_name = None
                if method_name:
                    label = f"{method_name}:{run.sample}" if run.sample else method_name
                else:
                    label = f"run {ro.run_id}"
                entry = {
                    "run_id": ro.run_id,
                    "label": label,
                    "done": 0,
                    "total": 0,
                    "outputs": [],
                }
                per_run[ro.run_id] = entry
            entry["outputs"].append(
                {"name": ro.output_name or "<unknown>", "status": "pending"}
            )
            entry["total"] += 1
    return {
        "runs_done": 0,
        "runs_total": len(per_run),
        "current_output": None,
        "per_run": list(per_run.values()),
    }


class _ArchiveProgressWriter(Protocol):
    """The archive progress callback, carrying its eager-snapshot ``ensure``."""

    ensure: Callable[[], None]

    def __call__(self, run_id: Any, output_name: str, status: str) -> None: ...


def _make_archive_progress_writer() -> _ArchiveProgressWriter:
    """Build a (run_id, output_name, status) callback feeding ``_archive_job``.

    Lazily snapshots pending outputs on first event, so the same writer
    serves both the manual archive endpoint and run_pipeline's end-of-run
    pass (where pending rows only exist once the pipeline completes).
    Call ``writer.ensure()`` to snapshot eagerly.  When every output has
    reached a terminal status the live progress handle is cleared and
    archive-status falls back to plain DB counts.
    """
    state: dict[str, Any] = {"progress": None, "index": None}

    def ensure() -> None:
        if state["progress"] is None:
            snap = _pending_archive_snapshot()
            state["progress"] = snap
            state["index"] = {r["run_id"]: r for r in snap["per_run"]}
            with _archive_lock:
                _archive_job["progress"] = snap

    def writer(run_id, output_name, status) -> None:
        ensure()
        progress = state["progress"]
        run = state["index"].get(run_id)
        if run is None:
            # Row appeared after the snapshot; track it defensively.
            run = {
                "run_id": run_id,
                "label": f"run {run_id}",
                "done": 0,
                "total": 0,
                "outputs": [],
            }
            state["index"][run_id] = run
            progress["per_run"].append(run)
            progress["runs_total"] += 1
        out = next(
            (
                o
                for o in run["outputs"]
                if o["name"] == output_name and o["status"] in ("pending", "hashing")
            ),
            None,
        )
        if out is None:
            out = {"name": output_name, "status": "pending"}
            run["outputs"].append(out)
            run["total"] += 1
        if status == "hashing":
            out["status"] = "hashing"
            progress["current_output"] = output_name
            return
        was_pending = out["status"] in ("pending", "hashing")
        out["status"] = status
        if was_pending:
            run["done"] += 1
            if run["done"] >= run["total"]:
                progress["runs_done"] += 1
        if progress["runs_done"] >= progress["runs_total"]:
            with _archive_lock:
                if _archive_job.get("progress") is progress:
                    _archive_job["progress"] = None

    progress_writer = cast(_ArchiveProgressWriter, writer)
    progress_writer.ensure = ensure
    return progress_writer


def _now() -> datetime:
    """The wall clock as a UTC datetime."""
    return datetime.fromtimestamp(time.time(), UTC)


class TabNotOpen(LookupError):
    """A draw or a read named a tab that has no page open on the event stream."""


class DrawNotFound(LookupError):
    """An answer named a draw this server does not hold."""


class DrawAlreadyAnswered(RuntimeError):
    """An answer named a draw its tab has already answered."""


@dataclass
class CanvasTab:
    """One canvas tab, as it last pushed its Builder.

    Attributes:
        tab_id: The id the tab keeps in its ``sessionStorage``.
        pipeline: The tab's Builder pipeline as it last pushed it, or ``None``
            before its first push.
        selection: The node ids selected in its Builder.
        stamp: The tab's stamp for that pipeline (its fingerprint without
            positions), or ``None``.
        last_active: When the tab last pushed or connected (UTC), for display.
        activity: The table's sequence number at the tab's last push or
            connect: the higher, the more recent, ties impossible. The
            active tab is the open tab with the highest.
        streams: How many event-stream connections it holds open; a tab
            with none has no page open.
        closed_since: When (``time.monotonic()``) it last had no page open:
            its last stream closed, or it pushed before connecting; ``None``
            while a stream is open.
    """

    tab_id: str
    pipeline: dict[str, Any] | None = None
    selection: list[str] = field(default_factory=list)
    stamp: str | None = None
    last_active: datetime = field(default_factory=lambda: _now())
    activity: int = 0
    streams: int = 0
    closed_since: float | None = field(default_factory=lambda: time.monotonic())

    @property
    def name(self) -> str | None:
        """The pipeline's name, or ``None`` when it has none."""
        name = (self.pipeline or {}).get("name")
        return name if isinstance(name, str) and name else None

    @property
    def is_empty(self) -> bool:
        """True when the tab's Builder holds no node (or it has not pushed yet)."""
        return not (self.pipeline or {}).get("nodes")

    def listing(self) -> dict[str, Any]:
        """The tab as a tab list names it: id, pipeline name, last active."""
        return {"tabId": self.tab_id, "name": self.name,
                "lastActive": self.last_active.isoformat()}


@dataclass
class Draw:
    """A pipeline the server holds for a tab until the tab answers.

    Attributes:
        draw_id: The draw's id.
        tab_id: The tab it was sent to.
        event: The event the tab was sent (re-sent if it reconnects unanswered).
        answer: Fulfilled with the tab's answer; done once answered.
        waited_out: True once the draw route stopped waiting for the answer;
            set under the table's lock, and final once the draw is answered.
        sent_at: When (``time.monotonic()``) it was sent.
    """

    draw_id: str
    tab_id: str
    event: dict[str, Any]
    answer: Future = field(default_factory=Future)
    waited_out: bool = False
    sent_at: float = field(default_factory=lambda: time.monotonic())


class CanvasTabs:
    """The open canvas tabs, their event streams and the drawn pipelines.

    A tab is open while it holds an event-stream connection. The active tab
    ("the Builder") is the open tab that pushed or connected most recently,
    by a sequence number taken under the lock, so two pushes in one clock
    tick still order. Routes run in the event loop and in worker threads
    alike, so every change is made under one lock and an event reaches a
    stream through its own loop (``call_soon_threadsafe``).

    The table stays bounded: a tab with no page open is forgotten, with the
    draws held for it, once closed :attr:`CLOSED_TAB_SECONDS` or when more
    than :attr:`KEEP_CLOSED_TABS` are closed (the longest closed first); a
    draw nobody answered is dropped after :attr:`UNANSWERED_DRAW_SECONDS`;
    only the newest :attr:`KEEP_ANSWERED` answered draws are kept. Each
    push, connect, disconnect and draw prunes.
    """

    #: Answered draws kept for a late reader, beyond those still unanswered.
    KEEP_ANSWERED = 20
    #: Seconds a tab with no page open is kept (its pipeline, its unanswered draws).
    CLOSED_TAB_SECONDS = 600.0
    #: The most tabs with no page open kept; past it the longest closed go first.
    KEEP_CLOSED_TABS = 50
    #: Seconds a draw nobody answered is held.
    UNANSWERED_DRAW_SECONDS = 3600.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tabs: dict[str, CanvasTab] = {}
        self._streams: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = {}
        self._draws: dict[str, Draw] = {}
        self._activity = itertools.count(1)

    def reset(self) -> None:
        """Forget every tab, stream and draw (a fresh server)."""
        with self._lock:
            self._tabs.clear()
            self._streams.clear()
            self._draws.clear()

    def _touch(self, tab: CanvasTab) -> None:
        """Mark *tab* the most recently active (call under the lock)."""
        tab.activity = next(self._activity)
        tab.last_active = _now()

    def _tab(self, tab_id: str) -> CanvasTab:
        tab = self._tabs.get(tab_id)
        if tab is None:
            tab = self._tabs[tab_id] = CanvasTab(tab_id)
        return tab

    def push(self, tab_id: str, pipeline: dict[str, Any] | None,
             selection: list[str], stamp: str | None) -> CanvasTab:
        """Record a tab's Builder; the tab becomes the active one.

        Args:
            tab_id: The pushing tab.
            pipeline: Its Builder pipeline.
            selection: The node ids selected in it.
            stamp: Its stamp for that pipeline.

        Returns:
            The tab as recorded.
        """
        with self._lock:
            self._prune()
            tab = self._tab(tab_id)
            tab.pipeline, tab.selection, tab.stamp = pipeline, list(selection), stamp
            self._touch(tab)
            return tab

    def subscribe(self, tab_id: str, loop: asyncio.AbstractEventLoop,
                  queue: asyncio.Queue) -> None:
        """Open an event stream for a tab; its unanswered draws are sent again.

        Args:
            tab_id: The tab.
            loop: The loop the stream runs in.
            queue: The stream's queue of events.
        """
        with self._lock:
            self._prune()
            tab = self._tab(tab_id)
            tab.streams += 1
            tab.closed_since = None
            self._touch(tab)
            self._streams.setdefault(tab_id, []).append((loop, queue))
            for draw in self._draws.values():
                if draw.tab_id == tab_id and not draw.answer.done():
                    queue.put_nowait(draw.event)

    def unsubscribe(self, tab_id: str, queue: asyncio.Queue) -> None:
        """Close one of a tab's event streams."""
        with self._lock:
            streams = self._streams.get(tab_id, [])
            self._streams[tab_id] = [s for s in streams if s[1] is not queue]
            tab = self._tabs.get(tab_id)
            if tab is not None:
                tab.streams = max(0, tab.streams - 1)
                if tab.streams == 0:
                    tab.closed_since = time.monotonic()
            self._prune()

    def open_tabs(self) -> list[CanvasTab]:
        """The tabs with a page open, the active one first, then by last activity."""
        with self._lock:
            tabs = [t for t in self._tabs.values() if t.streams > 0]
        return sorted(tabs, key=lambda t: t.activity, reverse=True)

    def open_tab(self, tab_id: str | None) -> CanvasTab:
        """The named open tab, or the active one when none is named.

        Raises:
            TabNotOpen: No page is open, or the named tab has none.
        """
        tabs = self.open_tabs()
        if tab_id is None:
            if not tabs:
                raise TabNotOpen(None)
            return tabs[0]
        for tab in tabs:
            if tab.tab_id == tab_id:
                return tab
        raise TabNotOpen(tab_id)

    def send_draw(self, tab_id: str, event: dict[str, Any]) -> Draw:
        """Hold a drawn pipeline for a tab and send it the draw event.

        Args:
            tab_id: The open tab the draw goes to.
            event: The event, without its ``drawId`` (added here).

        Returns:
            The held draw, whose ``answer`` the tab's answer fulfils.
        """
        draw_id = uuid.uuid4().hex
        draw = Draw(draw_id, tab_id, {**event, "drawId": draw_id, "tabId": tab_id})
        with self._lock:
            self._draws[draw_id] = draw
            self._prune()
            streams = list(self._streams.get(tab_id, []))
        for loop, queue in streams:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, draw.event)
            except RuntimeError:
                # The stream's loop is closed: that connection is gone.
                self.unsubscribe(tab_id, queue)
        return draw

    def answer(self, draw_id: str, answer: dict[str, Any]) -> Draw:
        """Record a tab's answer to a draw.

        Raises:
            DrawNotFound: No such draw is held.
            DrawAlreadyAnswered: The draw was answered before.
        """
        with self._lock:
            draw = self._draws.get(draw_id)
            if draw is None:
                raise DrawNotFound(draw_id)
            if draw.answer.done():
                raise DrawAlreadyAnswered(draw_id)
            draw.answer.set_result(answer)
            return draw

    def wait_answer(self, draw: Draw, timeout: float) -> dict[str, Any] | None:
        """Wait for a tab's answer to a draw, at most *timeout* seconds.

        When the wait ends unanswered, the draw is marked waited out under
        the lock :meth:`answer` takes, so an answer landing as the wait ends
        is either returned here or reported ``late``, never neither.

        Args:
            draw: The held draw.
            timeout: Seconds to wait.

        Returns:
            The tab's answer, or ``None`` when the wait ended first (the
            draw is then waited out: a later answer is late).
        """
        try:
            return draw.answer.result(timeout=timeout)
        except FutureTimeout:
            with self._lock:
                if draw.answer.done():
                    return draw.answer.result()
                draw.waited_out = True
                return None

    def last_draw(self, tab_id: str) -> Draw | None:
        """The newest draw sent to a tab, answered or not."""
        with self._lock:
            draws = [d for d in self._draws.values() if d.tab_id == tab_id]
        return draws[-1] if draws else None

    def _prune(self) -> None:
        """Forget closed tabs and draws past their bounds (call under the lock)."""
        now = time.monotonic()
        closed = sorted((t for t in self._tabs.values() if t.streams == 0),
                        key=lambda t: now if t.closed_since is None else t.closed_since)
        excess = len(closed) - self.KEEP_CLOSED_TABS
        for i, tab in enumerate(closed):
            since = now if tab.closed_since is None else tab.closed_since
            if i < excess or now - since > self.CLOSED_TAB_SECONDS:
                del self._tabs[tab.tab_id]
                self._streams.pop(tab.tab_id, None)
        unanswered = [k for k, d in self._draws.items() if not d.answer.done() and (
            d.tab_id not in self._tabs or now - d.sent_at > self.UNANSWERED_DRAW_SECONDS)]
        for key in unanswered:
            del self._draws[key]
        answered = [k for k, d in self._draws.items() if d.answer.done()]
        for key in answered[:max(0, len(answered) - self.KEEP_ANSWERED)]:
            del self._draws[key]


#: The one table of canvas tabs this server keeps.
_canvas_tabs = CanvasTabs()


# ---------------------------------------------------------------------------
# Env builds this server started (``wfc.canvas.env_builds``). The job files
# (``wfc.environments.jobs``) are the project's record of every build, from
# any surface; this table holds what only the running thread knows: its stop
# event, its output stream and its result.
# ---------------------------------------------------------------------------


@dataclass
class EnvBuild:
    """One env build this server started, on its own thread.

    Attributes:
        build_id: The build's id (``envbuild-<uuid>``).
        name: The env being built.
        stop: Set to cancel the build (the build's stop event).
        settled: Set once the build is claimed (its job file written) or
            has ended, whichever comes first.
        ended: Set once the build's thread is done.
        thread: The thread running the build.
        job: The build's job as claimed, or ``None`` before the claim.
        output: The registration's output stream (lines as they are
            logged), once claimed.
        result: The registration's result, once it returned.
        error: An unexpected error the build ended on, as text.
    """

    build_id: str
    name: str
    stop: threading.Event = field(default_factory=threading.Event)
    settled: threading.Event = field(default_factory=threading.Event)
    ended: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    job: Any = None
    output: Any = None
    result: Any = None
    error: str | None = None


class EnvBuilds:
    """The env builds this server started, by build id.

    Past :attr:`KEEP_ENDED` ended builds, the longest held are dropped when
    a build is added: the job file stays the build's record, and only what
    the thread alone knew (its result's dependants and warnings) goes.
    """

    #: Ended builds kept, beyond those still running.
    KEEP_ENDED = 20

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._builds: dict[str, EnvBuild] = {}

    def reset(self) -> None:
        """Forget every build (a fresh server); a running thread runs on."""
        with self._lock:
            self._builds.clear()

    def add(self, build: EnvBuild) -> tuple[EnvBuild, bool]:
        """Hold a build, unless one of its id is held already.

        Args:
            build: The new build.

        Returns:
            ``(held, created)``: the build held under the id, and whether it
            is *build* (False: another request holds the id).
        """
        with self._lock:
            held = self._builds.get(build.build_id)
            if held is not None:
                return held, False
            ended = [key for key, b in self._builds.items() if b.ended.is_set()]
            for key in ended[:max(0, len(ended) - self.KEEP_ENDED)]:
                del self._builds[key]
            self._builds[build.build_id] = build
            return build, True

    def get(self, build_id: str) -> EnvBuild | None:
        """The build of that id this server started, or ``None``."""
        with self._lock:
            return self._builds.get(build_id)

    def discard(self, build_id: str) -> None:
        """Forget one build (refused before its claim, so its id stays free)."""
        with self._lock:
            self._builds.pop(build_id, None)


#: The one table of env builds this server keeps.
_env_builds = EnvBuilds()


def _require_provider() -> WfcProvider:
    """The loaded provider.

    Raises:
        NoProjectError: No project is loaded (the app answers a 503
            ``no_project``).
    """
    if _wfc_provider is None:
        raise NoProjectError("No wfc project configured. Call POST /api/wfc/load first.")
    return _wfc_provider
