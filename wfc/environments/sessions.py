"""The project's sessions: the running ``wfc jupyter``, ``wfc shell`` and ``wfc exec`` containers.

A session's container carries the session labels the dev loop gives it
(:func:`wfc.environments.containers.session_labels`): the verb, the wfc
process that started it (``<pid>:<creation time>``, the creator label's
form), the env and, for ``jupyter``, the notebook's file name.
:func:`list_sessions` answers, for one project, every running session: a
short id (the first :data:`SHORT_ID_CHARS` characters of the container's
id, which Docker gives the container when it is created and which never
changes while it runs), the verb, env, notebook, when the container was
created, and its state:

- :data:`CONNECTED`: the process that started it is still that process (same
  pid, same creation time), or its owner label cannot be read (when in
  doubt, a session is connected);
- :data:`DISCONNECTED`: that process is gone, or its pid now names another
  process.

:func:`session_state` is the decision over a process table; the listing
reads the table once and Docker once (one ``ps`` of this project's running
containers through :func:`wfc.environments.containers._docker`, bounded as
every listing there is). A container with the project label and no session
label (one an older wfc started) is not a session and is not listed.
Docker not answering raises :class:`ContainerQueryError`; nothing is
guessed.

``wfc sessions`` prints :func:`listing_lines` (the table, then the
guidance for the states listed) or, with ``--json``, :func:`session_items`;
``wfc list-envs`` adds :func:`disconnected_pointer`'s one line while a
session is disconnected.

``wfc close-sessions`` is a plan, then an apply.
:func:`plan_close_sessions` takes exactly one form (ids, every
disconnected session, all of them), lists the sessions once and picks what
the form names; an id is a session's id or a beginning of at least
:data:`MIN_ID_CHARS` characters matching exactly one session, else the
whole command is refused. It writes nothing. :func:`apply_close_sessions`
lists the sessions again and stops each planned one still listed by its
labels (:func:`wfc.environments.containers.stop_containers`, the project
label always named); one gone is left alone, and under ``--disconnected``
so is one found connected; one whose labels another listed session also
carries is not closed (a stop by its labels would stop both). Ctrl-C during
the apply ends with :func:`close_interrupted_text`'s one line. The words for one session
(:func:`session_phrase`) are shared by the listing, the plan and the
result.

The process table is the one :mod:`wfc.environments.build_clients` reads;
nothing here imports Execution. The leftovers search
(:mod:`wfc.environments.leftovers`) never lists a session and is not
consulted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from axiom_annotations import AutoStep, Step, task

from . import build_clients as _build_clients
from . import containers as _containers
from .build_clients import _CREATED_TOLERANCE_S, ProcessInfo
from .containers import (
    PROJECT_LABEL,
    SESSION_ENV_LABEL,
    SESSION_LABEL,
    SESSION_NOTEBOOK_LABEL,
    SESSION_OWNER_LABEL,
    ContainerQueryError,
    _first_line,
    parse_creator_label,
    project_label,
    session_labels,
    stop_containers,
)

#: A session whose wfc command is still running (or cannot be told).
CONNECTED: Final[str] = "connected"
#: A session whose wfc command has ended: its owner is gone or its pid reused.
DISCONNECTED: Final[str] = "disconnected"
#: Characters of the container's id a session's short id keeps.
SHORT_ID_CHARS: Final[int] = 8

#: The labels the listing reads, in its columns' order after id and creation time.
_LISTED_LABELS: Final[tuple[str, ...]] = (
    PROJECT_LABEL, SESSION_LABEL, SESSION_OWNER_LABEL, SESSION_ENV_LABEL,
    SESSION_NOTEBOOK_LABEL)

#: The listing: each running container's id, creation time and the
#: session's labels, tab-separated (a label it lacks prints empty).
_LISTING_FORMAT: Final[str] = "\t".join(
    ("{{.ID}}", "{{.CreatedAt}}",
     *(f'{{{{.Label "{label}"}}}}' for label in _LISTED_LABELS)))


@dataclass(frozen=True)
class Session:
    """One running session of the project.

    Attributes:
        id: The container's full id.
        verb: ``jupyter``, ``shell`` or ``exec``.
        env: The env's name.
        notebook: The notebook's file name (``jupyter``), or ``None``.
        started: When Docker created the container (timezone-aware), or
            ``None`` when Docker's time could not be read.
        state: :data:`CONNECTED` or :data:`DISCONNECTED`.
        owner: The owner label's value as the container carries it (``""``
            when it has none); a close names it among the session's labels.
    """

    id: str
    verb: str
    env: str
    notebook: str | None
    started: datetime | None
    state: str
    owner: str = ""

    @property
    def short_id(self) -> str:
        """The session's id as users see it: the container id's first characters."""
        return self.id[:SHORT_ID_CHARS]

    @property
    def disconnected(self) -> bool:
        """True when the wfc command that started it has ended."""
        return self.state == DISCONNECTED


def session_state(owner: str, processes: Mapping[int, ProcessInfo]) -> str:
    """Say whether a session is connected or disconnected, from its owner label.

    Args:
        owner: The owner label's value (``<pid>:<creation time>``).
        processes: The process table, ``{pid: ProcessInfo}``.

    Returns:
        :data:`CONNECTED` when the label names a process the table holds with the
        same creation time, or when the label cannot be read;
        :data:`DISCONNECTED` when the pid is absent or names a process
        created at another time.
    """
    parsed = parse_creator_label(owner)
    if parsed is None:
        return CONNECTED
    pid, created = parsed
    info = processes.get(pid)
    if info is not None and abs(info.created - created) <= _CREATED_TOLERANCE_S:
        return CONNECTED
    return DISCONNECTED


def _docker_time(text: str) -> datetime | None:
    """Read Docker's ``CreatedAt`` (``2026-12-03 09:14:22 +0100 CET``); ``None`` when it is not one."""
    parts = (text or "").split()
    if len(parts) < 3:
        return None
    try:
        return datetime.strptime(" ".join(parts[:3]), "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return None


def sessions_from(rows: Iterable[Mapping[str, str]], project: str,
                  processes: Mapping[int, ProcessInfo]) -> list[Session]:
    """Pick a project's sessions out of listed containers and say each one's state.

    Args:
        rows: One mapping per running container: ``"id"``, ``"created"``
            (Docker's text) and each of the session's labels by name (a
            label the container lacks is ``""`` or absent).
        project: This project's label value (:func:`project_label`).
        processes: The process table.

    Returns:
        The sessions, in the rows' order: only containers carrying this
        project's label and a session label.
    """
    found = []
    for row in rows:
        if row.get(PROJECT_LABEL, "") != project or not row.get(SESSION_LABEL, ""):
            continue
        found.append(Session(
            id=row.get("id", ""), verb=row[SESSION_LABEL],
            env=row.get(SESSION_ENV_LABEL, ""),
            notebook=row.get(SESSION_NOTEBOOK_LABEL) or None,
            started=_docker_time(row.get("created", "")),
            state=session_state(row.get(SESSION_OWNER_LABEL, ""), processes),
            owner=row.get(SESSION_OWNER_LABEL, "")))
    return found


def _listed_rows(project: str) -> list[dict[str, str]]:
    """List this project's running containers with their creation time and session labels.

    One Docker call, bounded as every listing in
    :mod:`wfc.environments.containers` is.

    Raises:
        ContainerQueryError: Docker did not answer, could not be started or
            refused the listing.
    """
    from .docker import DockerTimeoutError

    try:
        proc = _containers._docker(
            ["ps", "--no-trunc", "--filter", f"label={PROJECT_LABEL}={project}",
             "--format", _LISTING_FORMAT], what="listing the sessions")
    except DockerTimeoutError as exc:
        raise ContainerQueryError(str(exc)) from exc
    except OSError as exc:
        raise ContainerQueryError(f"Docker could not be started: {exc}") from exc
    if proc.returncode != 0:
        why = _first_line(proc.stderr) or f"exit status {proc.returncode}"
        raise ContainerQueryError(f"Docker could not list the containers: {why}")
    width = 2 + len(_LISTED_LABELS)
    rows = []
    for line in (proc.stdout or "").splitlines():
        if not line.strip():
            continue
        cells = [cell.strip() for cell in (line.split("\t") + [""] * width)[:width]]
        rows.append({"id": cells[0], "created": cells[1],
                     **dict(zip(_LISTED_LABELS, cells[2:], strict=True))})
    return rows


@task(purpose="List one project's running sessions (wfc jupyter, shell, exec "
              "containers) with a short id, verb, env, notebook, when started, "
              "and whether each is connected or disconnected",
      inputs="the project root",
      outputs="list[Session], in Docker's order (newest first)",
      critical="one Docker listing and at most one process-table read; a "
               "container without a session label is never listed; an owner "
               "that cannot be read counts as connected; Docker not answering "
               "raises ContainerQueryError, never guessed")
def list_sessions(project_root: str | Path) -> list[Session]:
    """Return the project's running sessions, each connected or disconnected.

    Args:
        project_root: The project root.

    Returns:
        The sessions, in Docker's order.

    Raises:
        ContainerQueryError: Docker did not answer or refused the listing.
    """
    project = project_label(project_root)
    口 = Step(step_num=1, name="List the project's running containers",
             purpose="One bounded Docker listing filtered on the project label, "
                     "with each container's creation time and session labels")
    rows = _listed_rows(project)
    口 = Step(step_num=2, name="Read the process table once",
             purpose="Only when a listed container is a session: the owners' "
                     "pids and creation times, as build_clients reads them")
    sessions_listed = [row for row in rows if row.get(SESSION_LABEL)]
    processes: Mapping[int, ProcessInfo] = (
        _build_clients._process_table() if sessions_listed else {})
    口 = Step(step_num=3, name="Say each session's state",
             purpose="Connected while its owner is still that process or cannot "
                     "be read; disconnected when the owner is gone or its pid reused")
    return sessions_from(sessions_listed, project, processes)


# ----------------------------------------------------------------------------
# Words: one session, as the listing, the close plan and its result say it
# ----------------------------------------------------------------------------


def started_text(session: Session) -> str | None:
    """When the session started, as users read it (``2026-12-03 09:14``), or ``None``.

    The time is Docker's creation time as Docker printed it (its own offset).
    """
    return session.started.strftime("%Y-%m-%d %H:%M") if session.started else None


def session_phrase(session: Session, *, full: bool = False) -> str:
    """Word one session: ``jupyter, env cellpose`` or the plan's whole line.

    Args:
        session: The session.
        full: Add the notebook (when there is one), when it started (when
            known) and its state, as the close plan lists it.

    Returns:
        The words, comma-separated, without the id.
    """
    parts = [session.verb, f"env {session.env}"]
    if not full:
        return ", ".join(parts)
    if session.notebook:
        parts.append(f"notebook {session.notebook}")
    started = started_text(session)
    if started:
        parts.append(f"started {started}")
    parts.append(session.state)
    return ", ".join(parts)


def listing_failed_text(error: BaseException | str) -> str:
    """The two lines said when the sessions could not be listed.

    Args:
        error: Why (a :class:`ContainerQueryError`, or its text).

    Returns:
        ``The sessions could not be listed.`` and the ``Cause:`` line, without
        the ``ERROR:`` the caller prints before them.
    """
    why = str(error).strip().rstrip(".") or "no reason was given"
    return f"The sessions could not be listed.\nCause: {why}."


# ----------------------------------------------------------------------------
# wfc sessions: the table, its guidance, its JSON; list-envs' pointer
# ----------------------------------------------------------------------------

#: ``wfc sessions``' columns.
LISTING_COLUMNS: Final[tuple[str, ...]] = (
    "ID", "VERB", "ENV", "NOTEBOOK", "STARTED", "STATE")
#: Said by ``wfc sessions`` when none is running.
NONE_RUNNING: Final[str] = "No sessions are running for this project."
#: The guidance under the table when a connected session is listed; names its id.
CONNECTED_GUIDANCE: Final[str] = (
    "A connected session stops with Ctrl+C in the window it was started from (a "
    "shell: type exit). If you lost that window, `wfc close-sessions {id}` closes it.")
#: The guidance under the table when a disconnected session is listed.
DISCONNECTED_GUIDANCE: Final[str] = (
    "A disconnected session is one whose wfc command has ended: it can no longer "
    "look up runs and samples. Save anything open in it, then run `wfc "
    "close-sessions --disconnected`.")


def _table(rows: list[tuple[str, ...]]) -> list[str]:
    """The listing's lines: columns padded to their widest cell, an empty cell as ``-``."""
    cells = [LISTING_COLUMNS] + [tuple(value or "-" for value in row) for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(LISTING_COLUMNS))]
    return ["  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True))
            .rstrip() for row in cells]


def listing_lines(sessions: Iterable[Session]) -> list[str]:
    """``wfc sessions``' text: the table, then the guidance for the states listed.

    Args:
        sessions: The project's sessions (:func:`list_sessions`).

    Returns:
        The table and, after a blank line, :data:`CONNECTED_GUIDANCE` (naming
        the first connected session's id) when a connected one is listed and
        :data:`DISCONNECTED_GUIDANCE` when a disconnected one is; or
        :data:`NONE_RUNNING` alone.
    """
    sessions = list(sessions)
    if not sessions:
        return [NONE_RUNNING]
    lines = _table([(s.short_id, s.verb, s.env, s.notebook or "",
                     started_text(s) or "", s.state) for s in sessions])
    connected = [s for s in sessions if not s.disconnected]
    guidance = []
    if connected:
        guidance.append(CONNECTED_GUIDANCE.format(id=connected[0].short_id))
    if len(connected) < len(sessions):
        guidance.append(DISCONNECTED_GUIDANCE)
    return [*lines, "", *guidance]


def session_items(sessions: Iterable[Session]) -> list[dict[str, str | None]]:
    """``wfc sessions --json``' items: the table's facts, one dict per session.

    Args:
        sessions: The project's sessions.

    Returns:
        ``id`` (the short id), ``verb``, ``env``, ``notebook`` (or ``None``),
        ``started`` (ISO 8601 with Docker's offset, or ``None``) and ``state``.
    """
    return [{"id": s.short_id, "verb": s.verb, "env": s.env, "notebook": s.notebook,
             "started": s.started.isoformat() if s.started else None, "state": s.state}
            for s in sessions]


def disconnected_pointer(sessions: Iterable[Session]) -> str | None:
    """``wfc list-envs``' one line about sessions, or ``None`` when none is disconnected.

    Args:
        sessions: The project's sessions.

    Returns:
        ``1 session disconnected: see `wfc sessions`.`` (the number counted),
        or ``None``.
    """
    count = sum(1 for s in sessions if s.disconnected)
    if not count:
        return None
    noun = "session" if count == 1 else "sessions"
    return f"{count} {noun} disconnected: see `wfc sessions`."


# ----------------------------------------------------------------------------
# Closing sessions: the plan, then the apply
# ----------------------------------------------------------------------------

#: The fewest characters of an id that may name a session.
MIN_ID_CHARS: Final[int] = 4

#: The close forms: sessions named by id, every disconnected one, all of them.
FORM_IDS: Final[str] = "ids"
FORM_DISCONNECTED: Final[str] = "disconnected"
FORM_ALL: Final[str] = "all"

#: What happened to one planned session.
CLOSED: Final[str] = "closed"
ALREADY_CLOSED: Final[str] = "already closed"
STILL_CONNECTED: Final[str] = "still connected"
NOT_CLOSED: Final[str] = "not closed"

#: The plan's warning, always under its list.
CLOSE_WARNING: Final[str] = (
    "Closing a session ends its JupyterLab or shell. Saved files stay; changes "
    "not saved in an open notebook are lost.")
#: The plan's second warning, when a connected session is listed.
CONNECTED_WARNING: Final[str] = (
    "Closing a connected session also ends the wfc command in the window it was "
    "started from.")
NOTHING_DISCONNECTED: Final[str] = "No session is disconnected. Nothing to close."
NOTHING_RUNNING: Final[str] = "No sessions are running for this project. Nothing to close."
#: Said after a no (or Ctrl-C) at the question.
NOTHING_CLOSED: Final[str] = "Nothing was closed."
#: Said with no terminal to ask on and no ``--yes``.
CLOSE_NEEDS_CONFIRMATION: Final[str] = (
    "wfc close-sessions: closing needs confirmation and there is no terminal to "
    "ask on. Nothing was closed. Re-run with --yes to close what is listed above.")
_ONE_FORM: Final[str] = (
    "ERROR: wfc close-sessions takes session ids, --disconnected or --all: one of "
    "the three. `wfc sessions` lists the ids.")


class CloseSessionsRefused(ValueError):
    """The close cannot be planned as asked; nothing was closed.

    Its text is what the user reads, every line of it.
    """


@dataclass(frozen=True)
class ClosePlan:
    """The sessions a close will close, as found at the first look.

    Attributes:
        project_root: The project root.
        form: :data:`FORM_IDS`, :data:`FORM_DISCONNECTED` or :data:`FORM_ALL`.
        sessions: The sessions to close, in the listing's order (ids: in
            the order they were named).
    """

    project_root: Path
    form: str
    sessions: tuple[Session, ...]

    @property
    def to_close(self) -> bool:
        """True when there is something to close (and so a question to ask)."""
        return bool(self.sessions)

    def lines(self) -> list[str]:
        """The plan as printed before the question; or what says nothing is to close."""
        if not self.sessions:
            return [NOTHING_DISCONNECTED if self.form == FORM_DISCONNECTED
                    else NOTHING_RUNNING]
        lines = [f"Sessions to close ({len(self.sessions)}):"]
        lines += [f"  {s.short_id}  {session_phrase(s, full=True)}" for s in self.sessions]
        lines.append(CLOSE_WARNING)
        if any(not s.disconnected for s in self.sessions):
            lines.append(CONNECTED_WARNING)
        return lines


@dataclass(frozen=True)
class SessionClose:
    """What the apply did with one planned session.

    Attributes:
        session: The session as planned.
        outcome: :data:`CLOSED`, :data:`ALREADY_CLOSED`,
            :data:`STILL_CONNECTED` or :data:`NOT_CLOSED`.
        why: For :data:`NOT_CLOSED`, the observed error; else ``None``.
    """

    session: Session
    outcome: str
    why: str | None = None


@dataclass(frozen=True)
class CloseResult:
    """What a close did, session by session."""

    closes: tuple[SessionClose, ...]

    @property
    def exit_code(self) -> int:
        """1 when a session could not be closed, else 0."""
        return 1 if any(c.outcome == NOT_CLOSED for c in self.closes) else 0

    def lines(self) -> list[str]:
        """One line per planned session, then each distinct ``Cause:`` line last."""
        lines: list[str] = []
        causes: list[str] = []
        for close in self.closes:
            name = f"session {close.session.short_id} ({session_phrase(close.session)})"
            if close.outcome == CLOSED:
                lines.append(f"Closed {name}.")
            elif close.outcome == ALREADY_CLOSED:
                lines.append(f"Left alone: {name}: already closed.")
            elif close.outcome == STILL_CONNECTED:
                lines.append(f"Left alone: {name}: it is connected.")
            else:
                lines.append(f"Could not close: {name}.")
                why = (close.why or "no reason was given").strip().rstrip(".")
                if why not in causes:
                    causes.append(why)
        lines += [f"Cause: {why}." for why in causes]
        return lines


def _named(sessions: Iterable[Session], ids: Iterable[str]) -> list[Session]:
    """The sessions the ids name, each once, in the order named.

    Raises:
        CloseSessionsRefused: An id names no session, several, or is shorter
            than :data:`MIN_ID_CHARS`; every such id is said.
    """
    sessions = list(sessions)
    chosen: list[Session] = []
    errors: list[str] = []
    for typed in ids:
        key = typed.strip().lower()
        matches = [s for s in sessions if key and s.id.lower().startswith(key)]
        if not matches:
            errors.append(f"ERROR: No running session of this project has an id "
                          f"starting with '{typed}'. `wfc sessions` lists them.")
        elif len(matches) > 1:
            names = ", ".join(s.short_id for s in matches)
            errors.append(f"ERROR: '{typed}' matches more than one session ({names}). "
                          f"Type more of the id.")
        elif len(key) < MIN_ID_CHARS:
            errors.append(f"ERROR: '{typed}' is too short to name a session: type at "
                          f"least {MIN_ID_CHARS} characters of its id.")
        elif matches[0] not in chosen:
            chosen.append(matches[0])
    if errors:
        raise CloseSessionsRefused("\n".join(errors))
    return chosen


@task(purpose="Plan a close of this project's sessions: check the command names "
              "exactly one form (ids, --disconnected, --all), list the sessions "
              "once and pick the ones the form names",
      inputs="the project root; the ids typed, or the --disconnected or --all flag",
      outputs="ClosePlan: the sessions to close, worded with its warnings",
      critical="writes nothing; an id is a session's id or a beginning of at least "
               "MIN_ID_CHARS characters matching exactly one session of this "
               "project, else the whole command is refused; no form or two "
               "forms are refused; the sessions not listed is refused, never "
               "guessed")
def plan_close_sessions(project_root: str | Path, *, ids: Iterable[str] = (),
                        disconnected: bool = False,
                        all_sessions: bool = False) -> ClosePlan:
    """Say which of the project's sessions a close would close.

    Args:
        project_root: The project root.
        ids: The ids (or beginnings) typed; empty for another form.
        disconnected: ``--disconnected``: every disconnected session.
        all_sessions: ``--all``: every session of the project.

    Returns:
        The plan; empty when the form names no session.

    Raises:
        CloseSessionsRefused: No form or more than one, an id that names no
            session or several, or the sessions could not be listed. Its
            text is the user's.
    """
    ids = tuple(ids)
    口 = Step(step_num=1, name="Check the command names one form",
             purpose="Exactly one of ids, --disconnected, --all")
    if sum((bool(ids), bool(disconnected), bool(all_sessions))) != 1:
        raise CloseSessionsRefused(_ONE_FORM)
    form = FORM_IDS if ids else FORM_DISCONNECTED if disconnected else FORM_ALL
    try:
        口 = AutoStep(step_num=2, name="List the project's sessions")
        sessions = list_sessions(project_root)
    except ContainerQueryError as exc:
        raise CloseSessionsRefused(f"ERROR: {listing_failed_text(exc)}") from exc
    口 = Step(step_num=3, name="Pick what the form names",
             purpose="--all: every session; --disconnected: the disconnected ones; "
                     "ids: the one session each names, or refuse the whole command")
    if form == FORM_ALL:
        chosen = sessions
    elif form == FORM_DISCONNECTED:
        chosen = [s for s in sessions if s.disconnected]
    else:
        chosen = _named(sessions, ids)
    return ClosePlan(project_root=Path(project_root), form=form, sessions=tuple(chosen))


def _close_labels(project_root: Path, session: Session) -> dict[str, str]:
    """The labels a close stops *session* by: the project's, then every session label it carries."""
    return session_labels(project_root, verb=session.verb, owner=session.owner,
                          env=session.env, notebook=session.notebook)


def _shared_labels_why(session: Session) -> str:
    """The cause of a close refused because another session carries *session*'s labels."""
    owner = " (no owner label)" if not session.owner else ""
    return (f"another running session carries the same labels{owner}, so stopping "
            f"this one by its labels would stop that one too")


@task(purpose="Close the planned sessions: look at the project's sessions again, "
              "leave one already gone (and, under --disconnected, one connected "
              "now) alone, refuse one whose labels another listed session also "
              "carries, and stop each other one by its labels, the project "
              "label always named",
      inputs="ClosePlan",
      outputs="CloseResult: per session closed, left alone (and why) or not "
              "closed with the observed error",
      critical="never reaches another project's container (every stop names "
               "this project's label); never closes a session the second look "
               "does not list; under --disconnected never closes a session the "
               "second look finds connected; never stops a session whose whole "
               "label set another listed session carries (it would stop both); "
               "never raises for a failed stop")
def apply_close_sessions(plan: ClosePlan) -> CloseResult:
    """Close what *plan* lists, each session looked at again just before.

    A session whose labels another session of the second look also carries
    (two sessions with no owner label and the same verb, env and notebook)
    is not stopped: a stop by its labels would stop both. It is said as not
    closed, with that cause.

    Args:
        plan: The plan :func:`plan_close_sessions` made and the user confirmed.

    Returns:
        What happened to each planned session.
    """
    try:
        口 = AutoStep(step_num=1, name="Look at the project's sessions again")
        listed = list_sessions(plan.project_root)
    except ContainerQueryError as exc:
        return CloseResult(tuple(SessionClose(s, NOT_CLOSED, str(exc))
                                 for s in plan.sessions))
    current = {s.id: s for s in listed}
    label_sets = {s.id: _close_labels(plan.project_root, s) for s in listed}
    口 = Step(step_num=2, name="Close each planned session",
             purpose="From the second look: gone is left alone, connected under "
                     "--disconnected is left alone, one sharing its labels with "
                     "another session is not closed, the rest are stopped")
    closes: list[SessionClose] = []
    for planned in plan.sessions:
        口 = Step(step_num=2.1, name="Decide from the second look",
                 purpose="Gone: already closed; under --disconnected, connected now: "
                         "left alone; its labels carried by another listed "
                         "session: not closed")
        now = current.get(planned.id)
        if now is None:
            closes.append(SessionClose(planned, ALREADY_CLOSED))
            continue
        if plan.form == FORM_DISCONNECTED and not now.disconnected:
            closes.append(SessionClose(planned, STILL_CONNECTED))
            continue
        labels = label_sets[now.id]
        if any(other != now.id and other_labels == labels
               for other, other_labels in label_sets.items()):
            closes.append(SessionClose(planned, NOT_CLOSED, _shared_labels_why(now)))
            continue
        口 = AutoStep(step_num=2.2, name="Stop it by its labels")
        stop = stop_containers(labels)
        if stop.error is not None:
            closes.append(SessionClose(planned, NOT_CLOSED, stop.error))
        elif stop.stopped:
            closes.append(SessionClose(planned, CLOSED))
        else:
            closes.append(SessionClose(planned, ALREADY_CLOSED))
    return CloseResult(tuple(closes))


def close_interrupted_text(plan: ClosePlan) -> str:
    """The one line a close ends with when Ctrl-C interrupts its apply.

    The planned sessions still running are counted again (one more listing);
    a listing that fails, or a second Ctrl-C, leaves the count out.

    Args:
        plan: The plan whose apply was interrupted.

    Returns:
        That the close was interrupted, which planned sessions are still
        running and the command that finishes it (the same ``--disconnected``,
        else their ids).
    """
    try:
        listed = {s.id for s in list_sessions(plan.project_root)}
    except (KeyboardInterrupt, Exception):  # noqa: BLE001 - the line still prints
        return ("Stopped: the close was interrupted; what is left was not counted. "
                "`wfc sessions` lists the sessions still running.")
    left = [s.short_id for s in plan.sessions if s.id in listed]
    if not left:
        return "Stopped: the close was interrupted; every session listed is closed."
    again = "--disconnected" if plan.form == FORM_DISCONNECTED else " ".join(left)
    return (f"Stopped: the close was interrupted; still running: {', '.join(left)}. "
            f"Run `wfc close-sessions {again}` to finish.")
