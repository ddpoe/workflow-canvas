"""Environment routes: the env list, a registered env's packages, and env builds.

An env build is planned (the checks and a token, nothing written), then
started with the token on a thread of the server (``wfc.canvas.env_builds``),
read by its build id, cancelled, and followed through its log: a one-shot
tail in the run logs route's shape, or a server-sent event stream.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlmodel import select

from ...environments import RegisterEnvRequest, jobs
from ...execution import run_tallies
from ...persistence import Method, Module, get_session, stored_time_iso
from .. import env_builds
from ..log_reader import (
    LogState,
    ended_run_frames,
    log_event_id,
    log_resume_offsets,
    log_tail,
    new_line_frames,
    snapshot_frames,
    terminal_frame,
)
from ..models import Refusal, RunLogsTail
from ..refusals import refuse
from ..state import _server_project_root

router = APIRouter()


# =============================================================================
# Envs registry endpoints
# =============================================================================
#
# Surfaces env specs referenced by registered methods with their run stats
# and registered backend, and a registered env's package list, read from the
# image's committed captures folder.

@router.get("/api/registry/envs")
def get_registry_envs():
    """List distinct env specs referenced by registered methods.

    One row per ``Method.env`` value. Lists the method names sharing that
    env, takes its run count and most-recent run start from Execution's run
    tallies (:func:`wfc.execution.run_tallies`), and resolves the registered env's ``backend``
    plus a ``has_packages`` flag: whether the captures folder of the env's
    current image holds a package list (a byo image's holds none). It does
    not verify the list: ``GET .../packages`` does, and refuses one whose
    bytes no longer match the record.

    Each row's ``registry`` says where the env's images are, read from the
    captures folders and the local daemon, never the registry: ``state``
    (``pushed``, ``not_pushed``, ``none`` for no registry, ``cannot_push``
    for an image on this machine whose env name no registry accepts,
    ``missing``, or ``unknown`` when Docker does not answer), ``base``,
    ``older_not_pushed`` (older images method versions record that are not
    pushed), ``older_missing`` (versions whose older image is gone),
    ``recreate`` (the command that recreates the image), ``own_registry``
    (for a byo image pulled from its own registry, that ref; else ``null``)
    and ``reason`` (for ``cannot_push``, why the name cannot be pushed and
    the fixes; else ``null``). It is ``null`` for an env with no record.
    """
    from dataclasses import asdict

    from ...contracts import parse_env_spec
    from ...environments import env_record_for_spec, has_package_list, registry_chip
    from ...registration import version_fingerprints_recording_env

    project_root = _server_project_root()
    with get_session() as session:
        # Methods grouped by env spec.
        methods = session.exec(select(Method)).all()
        modules_by_id: dict[int, str] = {
            m.id: m.name for m in session.exec(select(Module)).all()
        }

        by_env: dict[str, dict[str, Any]] = {}
        for meth in methods:
            spec = meth.env
            row = by_env.setdefault(
                spec,
                {
                    "spec": spec,
                    "methods": [],
                    "backend": None,
                    "has_packages": False,
                    "registry": None,
                    "last_run_at": None,
                    "run_count": 0,
                },
            )
            mod_name = modules_by_id.get(meth.module_id, "?")
            row["methods"].append(f"{mod_name}.{meth.name}")

        # Execution's run tallies, merged by env spec.
        tallies = run_tallies()
        for spec, row in by_env.items():
            tally = tallies.for_env(spec)
            row["run_count"] = tally.count
            if tally.last_run_at is not None:
                # A browser reads a zoneless time as its own local time.
                row["last_run_at"] = stored_time_iso(tally.last_run_at)

        # Resolve the backend from the env manifest and the package-list
        # state from the current image's captures folder.
        for spec, row in by_env.items():
            record, backend = env_record_for_spec(spec, project_root)
            row["backend"] = backend
            row["has_packages"] = record is not None and has_package_list(
                parse_env_spec(spec), record.env_fingerprint, project_root
            )
            if record is not None:
                name = parse_env_spec(spec)
                try:
                    versions = version_fingerprints_recording_env(name, project_root)
                except ValueError:
                    versions = []
                row["registry"] = asdict(registry_chip(
                    name, project_root, container=record.container,
                    fingerprint=record.env_fingerprint, versions=versions))

        # Sorted: most-recently-run first, then alphabetical for ties.
        envs = sorted(
            by_env.values(),
            key=lambda r: (r["last_run_at"] is None, -(len(r["methods"])), r["spec"]),
        )
    return {"envs": envs}


@router.get("/api/registry/envs/{spec:path}/packages")
def get_registry_env_packages(spec: str):
    """Installed-package list for a registered env.

    Resolves *spec* to its :class:`wfc.environments.EnvRecord`, asks
    Environments for the package list of the env's current image
    (:func:`wfc.environments.verified_package_list`, read from the committed
    captures folder and checked against the record's ``source_fingerprint``),
    and parses it into a sorted, de-duplicated, source-tagged package list
    via :func:`wfc.environments.parse_packages`.

    Honest empty state: a byo env, an env that never staged source content,
    or an unmatched spec returns ``captured: false`` with ``packages: []`` —
    never a fabricated list. A captures folder changed outside wfc is a
    409: a package list that is missing or whose bytes no longer match the
    record, or an ``image.json`` that is missing or unreadable. Its detail
    names the file and the remedy register-env's refusal names for the
    same folder (:func:`wfc.environments.capture_remedy`): register the env
    again under a new name.

    Response::

        {"spec": "demo",
         "backend": "pixi" | "conda" | "uv" | "byo" | null,
         "captured": true,
         "packages": [{"name": ..., "version": ..., "source": "pixi"}, ...]}
    """
    from ...contracts import parse_env_spec
    from ...environments import (
        CaptureError,
        capture_remedy,
        env_record_for_spec,
        image_info,
        parse_packages,
        verified_package_list,
    )

    project_root = _server_project_root()
    record, backend = env_record_for_spec(spec, project_root)

    if record is None or not record.source_fingerprint:
        return {"spec": spec, "backend": backend, "captured": False, "packages": []}

    # Environments reads the captures folder and verifies its bytes; a
    # missing or drifted package list is refused naming capture_remedy. The
    # image's Python minor (uv) picks which marker-guarded lines it
    # installed; a missing or unreadable image.json is refused with the same
    # remedy, whatever the backend.
    env = parse_env_spec(spec)
    try:
        blob = verified_package_list(env, project_root)
    except CaptureError as exc:
        raise refuse(409, "conflict", str(exc)) from exc
    try:
        minor = image_info(env, record.env_fingerprint, project_root).python_minor
    except CaptureError as exc:
        raise refuse(
            409, "conflict",
            f"{exc}. "
                   f"{capture_remedy(env, record.env_fingerprint)}",
        ) from exc
    packages = parse_packages(blob or "", record.backend, python_minor=minor,
                              env_name=env)
    return {"spec": spec, "backend": backend, "captured": True, "packages": packages}


# =============================================================================
# Env builds: plan, build, read, cancel, and the build's log
# =============================================================================


class EnvBuildRequestBody(BaseModel):
    """What to register: ``wfc register-env``'s arguments, by their CLI names.

    ``spec`` is a typed spec (``conda:<env>``, ``pixi:...``, ``uv:<folder>``);
    ``from_path`` is ``--from``; ``no_push`` keeps the image on this machine
    (otherwise the push follows the project's registry base, as the CLI's).
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    spec: str | None = None
    backend: str | None = None
    from_path: str | None = None
    image: str | None = None
    base_image: str | None = None
    force: bool = False
    interpreter_path: str | None = None
    python_path: str | None = None
    groups: list[str] = []
    extras: list[str] = []
    no_push: bool = False

    def request(self) -> RegisterEnvRequest:
        """The request as Environments' core takes it."""
        return RegisterEnvRequest(
            name=self.name, spec=self.spec, backend=self.backend,
            from_path=self.from_path, image=self.image,
            base_image=self.base_image, force=self.force,
            interpreter_path=self.interpreter_path,
            python_path=self.python_path, groups=tuple(self.groups),
            extras=tuple(self.extras), no_push=self.no_push)


class EnvBuildStart(EnvBuildRequestBody):
    """A build: the request, the plan's token and an optional caller-chosen id."""

    token: str | None = None
    #: ``envbuild-<uuid4>``; repeating one whose build exists returns it.
    build_id: str | None = None


class EnvBuildOut(BaseModel):
    """An env build as the routes report it."""

    buildId: str
    name: str
    #: ``starting``, ``running``, ``done``, ``failed``, ``cancelled`` or
    #: ``interrupted`` (a running job whose process is gone: nothing recorded).
    state: str
    started: str | None = None
    startedBy: str | None = None
    source: str | None = None
    ended: str | None = None
    container: str | None = None
    message: str | None = None
    log: str | None = None
    #: The build's current step, for a running build this server runs.
    step: str | None = None
    dependants: list[str] = []
    warnings: list[str] = []
    thisServer: bool = False
    #: The build route: the id named a build that already existed.
    existing: bool = False
    #: The cancel route: there was nothing to stop.
    noop: bool = False


class PlanCheckOut(BaseModel):
    """One check of a plan."""

    name: str
    ok: bool
    message: str | None = None


class EnvBuildPlanOut(BaseModel):
    """A build's plan: its checks, and the token the build carries."""

    ok: bool
    checks: list[PlanCheckOut]
    token: str
    #: The kind the build route would refuse with, or None.
    refusal: str | None = None
    message: str | None = None
    running: EnvBuildOut | None = None


class EnvBuildList(BaseModel):
    """The builds the project's job files record, newest first."""

    builds: list[EnvBuildOut]


def _build_or_404(build_id: str) -> tuple[Path, env_builds.EnvBuildView]:
    """The served project and the build of that id, or the 404 refusal (blocking)."""
    project_root = _server_project_root()
    view = env_builds.build_view(project_root, build_id)
    if view is None:
        raise _unknown_build(build_id)
    return project_root, view


def _unknown_build(build_id: str):
    """The 404 for a build id no job file and no build of this server has."""
    return refuse(404, "not_found", f"No env build has the id {build_id}.",
                  hint="Use the id the build's start answered with; the list of envs "
                       "shows which envs are built.")


def _refused(exc: env_builds.EnvBuildRefused):
    """The refusal a build route raises for an ``EnvBuildRefused``."""
    return refuse(exc.status, exc.kind, exc.message, hint=exc.hint, **exc.extra)


@router.post("/api/registry/envs/plan", response_model=EnvBuildPlanOut)
def plan_env_build(body: EnvBuildRequestBody):
    """Plan an env build: the checks and a token; nothing is written.

    The checks are Environments' (``wfc.environments.plan_register_env``):
    the name, the arguments, an existing env (replacing one needs
    ``force``), a running build of the name, and Docker. A failing check
    is answered here too (``ok: false``, ``refusal`` the kind the build
    route would answer with, ``running`` the build of the name that runs),
    not refused. The token covers the request and the env's current
    record: a build carrying it is refused once either changes.
    """
    project_root = _server_project_root()
    plan = env_builds.plan_env_build(body.request(), project_root)
    return env_builds.plan_json(plan, project_root)


@router.post("/api/registry/envs/build", response_model=EnvBuildOut,
             responses={400: {"model": Refusal}, 409: {"model": Refusal}})
def start_env_build(body: EnvBuildStart):
    """Start an env build with the plan's token; it runs on a thread of the server.

    Answers once the build is claimed (its job file written, ``state``
    ``running``). A caller may choose the build id (``build_id``,
    ``envbuild-<uuid4>``; the canvas UI sends none): repeating an id whose
    build exists returns it with ``existing: true`` and starts nothing,
    across a canvas restart. Refusals:

    - 400 ``invalid_build_id``: the id is in another form.
    - 400 ``token_missing``: no token; 409 ``token_stale``: the request or
      the env's record changed since the plan.
    - 409 ``build_running``: a build of the name runs (from any surface);
      ``running`` names it.
    - 400 ``build_refused``: the arguments, or a name no registry accepts.

    A refusal after the claim (an existing env, Docker down, the build
    failing) ends the build ``failed``, read through the build's state.
    """
    project_root = _server_project_root()
    try:
        view, existing = env_builds.start_env_build(
            body.request(), project_root=project_root, token=body.token,
            build_id=body.build_id)
    except env_builds.EnvBuildRefused as exc:
        raise _refused(exc) from exc
    return view.as_json(existing=existing)


@router.get("/api/registry/envs/builds", response_model=EnvBuildList)
def list_env_builds():
    """Every env build the project's job files record, newest first.

    A build whose process is gone while its job file says running reads
    ``interrupted``: nothing was recorded.
    """
    project_root = _server_project_root()
    return {"builds": [v.as_json() for v in env_builds.list_views(project_root)]}


@router.get("/api/registry/envs/builds/{build_id}", response_model=EnvBuildOut,
            responses={404: {"model": Refusal}})
def get_env_build(build_id: str):
    """One env build: its state, read from its job file, and its current step.

    A build a canvas restart (or a killed ``wfc register-env``) cut off
    reads ``interrupted``, with nothing recorded.
    """
    _project_root, view = _build_or_404(build_id)
    return view.as_json()


@router.post("/api/registry/envs/builds/{build_id}/cancel",
             response_model=EnvBuildOut,
             responses={404: {"model": Refusal}, 409: {"model": Refusal}})
def cancel_env_build(build_id: str):
    """Cancel an env build this server runs; nothing is recorded.

    Sets the build's stop event: a running ``docker build`` is ended as
    Ctrl-C ends it (the interrupt to the client's own process group, then
    its tree), and the answer comes once the build ended (up to 25 s; past
    that ``state`` is still ``running`` and ``message`` says the stop was
    asked and how to follow it). A build that already ended
    answers ``noop: true``. A build another process runs is a 409
    ``build_not_here``; an unknown id a 404.
    """
    project_root = _server_project_root()
    try:
        view, noop = env_builds.cancel_env_build(project_root, build_id)
    except env_builds.EnvBuildRefused as exc:
        raise _refused(exc) from exc
    if view is None:
        raise _unknown_build(build_id)
    return view.as_json(noop=noop)


def _build_log(view: env_builds.EnvBuildView) -> Path | None:
    """The build's log, as its job file names it."""
    return None if view.job is None or not view.job.log else Path(view.job.log)


def _build_state(view: env_builds.EnvBuildView) -> LogState:
    """The build's state as the log readers take a run's."""
    return LogState(view.state, view.job.message if view.job else None, None)


@router.get("/api/registry/envs/builds/{build_id}/logs", response_model=RunLogsTail,
            responses={404: {"model": Refusal}})
def env_build_logs_tail(build_id: str, tail: int = Query(200, ge=0)) -> RunLogsTail:
    """A build's state and the last ``tail`` lines of its log, read once.

    The run logs route's shape: the registration's log (its phase lines,
    the commands wfc ran and the build's output, each stamped) is
    ``stdout``; ``stderr`` is empty. ``status`` is the build's state and
    ``error_message`` its refusal or failure.
    """
    _project_root, view = _build_or_404(build_id)
    lines, cut = log_tail(_build_log(view), tail)
    return RunLogsTail(status=view.state, stdout=lines, stderr=[], truncated=cut,
                       error_message=view.job.message if view.job else None)


@router.get("/api/registry/envs/builds/{build_id}/stream-logs",
            responses={404: {"model": Refusal}})
async def stream_env_build_logs(build_id: str, full: int = Query(0, ge=0),
                                tail: int = Query(500, ge=0),
                                last_event_id: str | None = Header(default=None)):
    """Stream a build's log as SSE ``stdout`` events, ending with a ``terminal`` event.

    The run log stream's protocol over the registration's log: an ended
    build sends its log (``?full=1`` all of it, else the last ``tail``
    lines) and its ``terminal`` event (``status`` the build's state,
    ``error_message`` its refusal or failure). A running build sends a
    tail snapshot, then each line as it is logged, until the build ends.
    Each live line's ``id`` names the log's byte offset read through it; a
    reconnect sending it as ``Last-Event-ID`` resumes there with no line
    repeated. Every file and job-file read runs in a worker thread.
    """
    project_root, view = await asyncio.to_thread(_build_or_404, build_id)
    log = _build_log(view)
    resume = log_resume_offsets(last_event_id)

    async def stream():
        nonlocal log
        if view.state != jobs.RUNNING and view.state != env_builds.STARTING \
                and resume is None:
            frames = await asyncio.to_thread(
                ended_run_frames, log, None, full, tail, _build_state(view))
            for frame in frames:
                yield frame
            return
        if resume is not None:
            offset = resume[0]
            yield f"id: {log_event_id(offset, 0)}\n\n"
        else:
            frames, offset, _ = await asyncio.to_thread(snapshot_frames, log, None, tail)
            for frame in frames:
                yield frame
        while True:
            current = await asyncio.to_thread(env_builds.build_view, project_root,
                                              build_id)
            if current is not None:
                log = _build_log(current) or log  # a starting build has none yet
            frames, offset, _ = await asyncio.to_thread(
                new_line_frames, log, None, offset, 0)
            for frame in frames:
                yield frame
            if current is None or current.state not in (jobs.RUNNING,
                                                        env_builds.STARTING):
                yield terminal_frame(None if current is None else _build_state(current))
                return
            await asyncio.sleep(_BUILD_LOG_POLL_SECONDS)

    return StreamingResponse(stream(), media_type="text/event-stream")


#: How often a build's log stream reads the log for new lines.
_BUILD_LOG_POLL_SECONDS = 0.2
