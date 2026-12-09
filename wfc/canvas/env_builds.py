"""Env builds the canvas starts: the plan, the build on a thread, its state, cancel.

The Envs dialog and an agent's ``register_env`` register an env through the
routes in :mod:`wfc.canvas.routes.envs`, which call this module. Every check,
the plan's token, the job file and the one-build-per-name rule are
Environments' (:mod:`wfc.environments.register_env`,
:mod:`wfc.environments.jobs`); this module runs the core on a thread of the
server, keeps the build in the server's table
(:data:`wfc.canvas.state._env_builds`) so a cancel can set its stop event,
and reads a build's state from its job file, which every surface writes.

A build's id is ``envbuild-<uuid>`` (Environments' mint and form check), so
it never matches a pipeline id. A caller may choose it: a request repeating
an id whose job file exists returns that build and starts nothing, across a
canvas restart. A job file a restart cut off reads as ``interrupted``
(nothing recorded), straight from the job file.
"""

from __future__ import annotations

import io
import logging
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final

from axiom_annotations import AutoStep, Step, workflow

from ..environments import (
    BUILD_RUNNING,
    REFUSED,
    STOPPED,
    TOKEN_MISSING,
    TOKEN_STALE,
    RegisterEnvPlan,
    RegisterEnvRequest,
    jobs,
    plan_register_env,
    run_register_env,
)
from .state import EnvBuild, _env_builds

logger = logging.getLogger(__name__)

#: Who a build the canvas starts is started by, as a refusal names it.
STARTED_BY: Final = "the canvas"

#: The state of a build this server holds before its job file is written.
STARTING: Final = "starting"

#: Seconds the build route waits for the build to be claimed or refused.
SETTLE_WAIT_S: Final = 60.0

#: What a cancel answers when the build has not ended within its wait.
STOP_ASKED: Final = (
    "The stop was asked, but the build has not ended after {seconds} s. It "
    "records nothing and stops when Docker answers the stop, then reads "
    "cancelled: follow its state and log until then. If this canvas exits "
    "first, the build reads interrupted, and `wfc prune-envs` stops the "
    "Docker build it left running.")

#: The refusal kinds the routes answer with, by the core's kind.
ROUTE_KINDS: Final = {
    REFUSED: "build_refused",
    BUILD_RUNNING: "build_running",
    TOKEN_MISSING: "token_missing",
    TOKEN_STALE: "token_stale",
    STOPPED: "build_stopped",
}


class EnvBuildRefused(Exception):
    """A build request the routes refuse, with the refusal's parts.

    Attributes:
        status: The HTTP status.
        kind: The refusal's kind.
        message: The sentence a person reads.
        hint: What to do next, or ``None``.
        extra: Keys added beside the refusal shape's (``running``).
    """

    def __init__(self, status: int, kind: str, message: str, *,
                 hint: str | None = None, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind
        self.message = message
        self.hint = hint
        self.extra = extra


class _Discard(io.TextIOBase):
    """A text stream that keeps nothing: the phase lines go to the log only."""

    def write(self, text: str) -> int:
        """Drop *text*."""
        return len(text)

    def isatty(self) -> bool:
        """Not a terminal, so the registration keeps its heartbeat."""
        return False


@dataclass(frozen=True)
class EnvBuildView:
    """A build as the routes report it.

    Attributes:
        build_id: The build's id.
        name: The env being built.
        state: ``starting``, ``running``, ``done``, ``failed``,
            ``cancelled`` or ``interrupted``.
        job: The job file as read, or ``None`` before the claim.
        step: The build's current step, for a build this server runs.
        dependants: The methods to register again, for a done build this
            server ran.
        warnings: The warnings the registration printed.
        this_server: Whether this server runs (or ran) the build.
        message: What the server says of the build beyond its job file (a
            cancel that outlasted its wait), or ``None``.
    """

    build_id: str
    name: str
    state: str
    job: jobs.EnvBuildJob | None = None
    step: str | None = None
    dependants: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)
    this_server: bool = False
    message: str | None = None

    def as_json(self, **extra: Any) -> dict[str, Any]:
        """The build as the routes answer it.

        Args:
            **extra: Keys added (``existing``, ``noop``).

        Returns:
            ``{buildId, name, state, started, startedBy, source, ended,
            container, message, log, step, dependants, warnings,
            thisServer}`` plus *extra*.
        """
        job = self.job
        return {
            "buildId": self.build_id,
            "name": self.name,
            "state": self.state,
            "started": None if job is None else job.started,
            "startedBy": STARTED_BY if job is None else job.started_by,
            "source": None if job is None else job.source,
            "ended": None if job is None else job.ended,
            "container": None if job is None else job.container,
            "message": self.message or (None if job is None else job.message),
            "log": None if job is None else job.log,
            "step": self.step,
            "dependants": list(self.dependants),
            "warnings": list(self.warnings),
            "thisServer": self.this_server,
            **extra,
        }


def docker_gate() -> str | None:
    """The Docker readiness probe a build asks: its message, or ``None`` when ready.

    The probe and its wording are Execution's (``wfc doctor``'s, ``wfc
    register-env``'s and the run route's), on the one line a plan check and a
    refused build carry.
    """
    from ..execution import docker_not_ready

    return docker_not_ready(one_line=True)


def plan_env_build(request: RegisterEnvRequest, project_root: Path) -> RegisterEnvPlan:
    """Plan a build: Environments' checks and token; nothing is written.

    Args:
        request: What to register.
        project_root: The served project.

    Returns:
        The plan.
    """
    return plan_register_env(request, project_dir=project_root,
                             docker_gate=docker_gate)


def plan_json(plan: RegisterEnvPlan, project_root: Path) -> dict[str, Any]:
    """A plan as the plan route answers it.

    Args:
        plan: The plan.
        project_root: The served project.

    Returns:
        ``{ok, checks: [{name, ok, message}], token, refusal, message,
        running}``: ``refusal`` is the kind the build route would answer
        with, ``running`` the build of the name that runs, if any.
    """
    running = None
    if plan.running is not None:
        view = build_view(project_root, plan.running.id)
        running = None if view is None else view.as_json()
    return {
        "ok": plan.refusal is None,
        "checks": [{"name": c.name, "ok": c.ok, "message": c.message}
                   for c in plan.checks],
        "token": plan.token,
        "refusal": None if plan.refusal is None else ROUTE_KINDS.get(
            plan.refusal, "build_refused"),
        "message": plan.message,
        "running": running,
    }


def _rebuild_references(request: RegisterEnvRequest, project_root: Path):
    """What a rebuild (``force``) of the env touches: Registration's one reading.

    Args:
        request: The request.
        project_root: The served project.

    Returns:
        :class:`wfc.registration.RebuildReferences` (empty without ``force``).
    """
    from ..registration import RebuildReferences, rebuild_references

    if not request.force:
        return RebuildReferences()
    return rebuild_references(request.name, project_root)


@workflow(purpose="Run one env build the canvas started on its own thread: read "
                  "what a rebuild touches from Registration, register the env "
                  "through Environments' core with the plan's token and the "
                  "build's stop event, keep the result, and end a job an "
                  "unexpected error cut off as failed")
def run_env_build(build: EnvBuild, request: RegisterEnvRequest, *,
                  project_root: Path, token: str | None) -> None:
    """Register an env for the canvas; the build's thread runs this.

    Args:
        build: The build's entry in the server's table.
        request: What to register.
        project_root: The served project.
        token: The plan's token the request carried.
    """
    def claimed(job: jobs.EnvBuildJob, reporter) -> None:
        build.job = job
        build.output = reporter.output_stream
        build.settled.set()

    try:
        口 = Step(step_num=1, name="Read what a rebuild touches",
                 purpose="With force, the methods to register again and the "
                         "versions recording the env, from Registration")
        references = _rebuild_references(request, project_root)

        口 = AutoStep(step_num=2, name="Register the env")
        result = run_register_env(
            request, project_dir=project_root, docker_gate=docker_gate,
            dependants=references.dependants,
            recording_versions=references.recording,
            recording_read_error=references.recording_error, token=token,
            check_token=True, stop=build.stop, spinner=False,
            stream=_Discard(), build_id=build.build_id,
            started_by=STARTED_BY, on_start=claimed)
        build.result = result
    except Exception as exc:
        口 = Step(step_num=3, name="End a job an unexpected error cut off",
                 purpose="Log the error and write the job file's end as failed "
                         "when it still says running, so the build does not "
                         "read as running while this server lives",
                 critical="An error is a bug in wfc; the thread never raises")
        build.error = f"{type(exc).__name__}: {exc}"
        logger.error("env build %s failed", build.build_id, exc_info=exc)
        if build.job is not None:
            current = jobs.read_build(project_root, build.build_id)
            if current is not None and current.state == jobs.RUNNING:
                jobs.finish_build(project_root, build.job, jobs.FAILED,
                                  message=f"ERROR: the build failed: {build.error}")
    finally:
        build.ended.set()
        build.settled.set()


def build_view(project_root: Path, build_id: str) -> EnvBuildView | None:
    """Read a build: its job file, and what this server holds of it.

    Args:
        project_root: The served project.
        build_id: The build's id.

    Returns:
        The build, or ``None`` when no job file and no build of this server
        has the id.
    """
    held = _env_builds.get(build_id)
    job = jobs.read_build(project_root, build_id) if jobs.is_build_id(build_id) else None
    if job is None:
        if held is None:
            return None
        return EnvBuildView(build_id, held.name, STARTING, this_server=True)
    step = dependants = warnings = None
    if held is not None:
        if job.state == jobs.RUNNING and held.output is not None:
            step = held.output.current_step
        if held.result is not None:
            dependants = held.result.dependants
            warnings = held.result.warnings
    return EnvBuildView(build_id, job.name, job.state, job, step=step,
                        dependants=tuple(dependants or ()),
                        warnings=tuple(warnings or ()),
                        this_server=held is not None)


def list_views(project_root: Path) -> list[EnvBuildView]:
    """Every build the project's job files record, newest first.

    Args:
        project_root: The served project.

    Returns:
        The builds, as :func:`build_view` reads each.
    """
    views = [build_view(project_root, job.id) for job in jobs.list_builds(project_root)]
    return [view for view in reversed(views) if view is not None]


def _refusal(result, project_root: Path) -> EnvBuildRefused:
    """The route's refusal of a build the core refused before its claim."""
    kind = ROUTE_KINDS.get(result.refusal, "build_refused")
    if result.refusal == TOKEN_MISSING:
        return EnvBuildRefused(
            400, kind, result.message,
            hint="Ask for the plan first, then build with the token it gives.")
    if result.refusal == TOKEN_STALE:
        return EnvBuildRefused(
            409, kind, result.message,
            hint="Ask for the plan again and build with its new token.")
    if result.refusal == BUILD_RUNNING:
        running = result.running
        view = None if running is None else build_view(project_root, running.id)
        return EnvBuildRefused(
            409, kind, result.message,
            hint="Wait for that build to end, or cancel it, then build again.",
            running=None if view is None else view.as_json())
    return EnvBuildRefused(400, kind, result.message,
                           hint="Fix what the message names, then ask for the "
                                "plan again.")


def start_env_build(request: RegisterEnvRequest, *, project_root: Path,
                    token: str | None, build_id: str | None = None
                    ) -> tuple[EnvBuildView, bool]:
    """Start a build on a thread, or return the build a repeated id names.

    The route waits until the build is claimed (its job file written: it
    runs) or the core refused it first (the token, the arguments, a running
    build of the name), so those refusals answer the request itself.

    Args:
        request: What to register.
        project_root: The served project.
        token: The plan's token.
        build_id: A caller-chosen build id, or ``None`` to mint one.

    Returns:
        ``(build, existing)``: the build, and whether the id named one that
        already existed (nothing was started).

    Raises:
        EnvBuildRefused: The id is not in the form the server mints, or the
            core refused the build before its claim.
        RuntimeError: The build's thread failed before its claim (a bug).
    """
    if build_id is not None:
        if not jobs.is_build_id(build_id):
            raise EnvBuildRefused(
                400, "invalid_build_id",
                f"The build id '{build_id}' is not in the form wfc mints: "
                f"{jobs.BUILD_ID_PREFIX} followed by a lowercase hyphenated "
                f"version-4 UUID.",
                hint=f"Send no build_id to let the server mint one, or send "
                     f"{jobs.BUILD_ID_PREFIX}<new uuid4>.")
        existing = build_view(project_root, build_id)
        if existing is not None:
            return existing, True
    build, created = _env_builds.add(EnvBuild(build_id or jobs.new_build_id(),
                                              request.name))
    if not created:
        return build_view(project_root, build.build_id) or EnvBuildView(
            build.build_id, build.name, STARTING, this_server=True), True
    build.thread = threading.Thread(
        target=run_env_build, args=(build, request),
        kwargs={"project_root": project_root, "token": token},
        daemon=True, name=f"env-build-{build.build_id}")
    build.thread.start()
    build.settled.wait(SETTLE_WAIT_S)
    if build.ended.is_set() and build.job is None:
        _env_builds.discard(build.build_id)
        if build_id is not None and (again := build_view(project_root, build_id)):
            # Another request with this id claimed it first.
            return again, True
        if build.result is None:
            raise RuntimeError(f"the env build failed before it started: {build.error}")
        raise _refusal(build.result, project_root)
    view = build_view(project_root, build.build_id)
    return view or EnvBuildView(build.build_id, build.name, STARTING,
                                this_server=True), False


def cancel_env_build(project_root: Path, build_id: str, *,
                     wait_s: float = 25.0) -> tuple[EnvBuildView | None, bool]:
    """Cancel a build this server runs: set its stop event and wait for its end.

    A build that already ended (or was interrupted) is left as it is. The
    stop ends a running ``docker build`` as Ctrl-C does: the interrupt goes
    to the build client's own process group, then its tree is ended if it
    ignores it; nothing is recorded.

    Args:
        project_root: The served project.
        build_id: The build's id.
        wait_s: Seconds to wait for the stopped build to end.

    Returns:
        ``(build, noop)``: the build as read after the cancel (``None``: no
        such build), and whether there was nothing to stop.

    Raises:
        EnvBuildRefused: The build runs in another process (``wfc
            register-env``, or another canvas), which this server cannot stop.
    """
    held = _env_builds.get(build_id)
    if held is not None and not held.ended.is_set():
        held.stop.set()
        ended = held.ended.wait(wait_s)
        view = build_view(project_root, build_id)
        if not ended and view is not None:
            view = replace(view, message=STOP_ASKED.format(seconds=round(wait_s)))
        return view, False
    view = build_view(project_root, build_id)
    if view is None:
        return None, True
    if view.state == jobs.RUNNING and view.job is not None:
        raise EnvBuildRefused(
            409, "build_not_here",
            f"This canvas cannot stop {view.job.describe()}: it runs in "
            f"another process (pid {view.job.pid}).",
            hint="Stop it where it was started: Ctrl-C in the terminal "
                 "running wfc register-env, or the canvas that started it.")
    return view, True
