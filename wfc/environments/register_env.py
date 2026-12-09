"""Registering an env, as a core every surface calls: a plan, then the build.

``wfc register-env`` (:func:`wfc.environments.verbs.register_env`, a printer
over this core), the canvas and an agent's ``register_env`` all register an
env through :func:`run_register_env`, which returns a
:class:`RegisterEnvResult` (the image, the methods to register again, the
log, or the refusal) and prints nothing but the registration's own phase
lines on the stream it is given.

:func:`plan_register_env` is the dry run the canvas shows before a build:
the checks alone (the arguments, the name, an existing env, a name no
registry accepts, a running build, Docker), each the one the build makes,
and a token over the arguments and the env's current record; it writes
nothing. A build that carries the token (``check_token=True``) is
refused when the token is missing or no longer matches
(``docs/sops/architecture::confirm-before-writing``).

Every build holds a job file (:mod:`wfc.environments.jobs`) from its claim to
its end, so a second build of a name is refused, naming the running one,
whichever surface starts it.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Final

from axiom_annotations import Step, workflow

from . import jobs, progress
from .register_steps import (
    RegisterRefused,
    check_register_args,
    expand_uv_spec,
    refuse_recorded_name,
    register_record,
    stage_source,
)

#: The refusal kinds a result carries (``None`` for a registration).
REFUSED: Final = "refused"
STOPPED: Final = "stopped"
BUILD_RUNNING: Final = "build-running"
TOKEN_MISSING: Final = "token-missing"
TOKEN_STALE: Final = "token-stale"

#: The exit status of a registration stopped by Ctrl-C or a stop event.
INTERRUPTED_EXIT: Final = 130


@dataclass(frozen=True)
class RegisterEnvRequest:
    """What to register: ``wfc register-env``'s arguments, past ``--dry-run``.

    Attributes:
        name: The env name.
        spec: A typed spec (``conda:<env>``, ``pixi:...``, ``uv:<folder>``).
        backend: ``--backend``.
        from_path: ``--from``.
        image: ``--image`` (byo).
        base_image: ``--base-image``.
        force: ``--force``: replace an existing record.
        interpreter_path: ``--interpreter``.
        python_path: ``--python``.
        groups: ``--group`` (uv).
        extras: ``--extra`` (uv).
        no_push: ``--no-push``: keep the image on this machine.
    """

    name: str
    spec: str | None = None
    backend: str | None = None
    from_path: str | None = None
    image: str | None = None
    base_image: str | None = None
    force: bool = False
    interpreter_path: str | None = None
    python_path: str | None = None
    groups: tuple[str, ...] = ()
    extras: tuple[str, ...] = ()
    no_push: bool = False

    def describe_source(self) -> str:
        """Say what the build builds from, as a refusal names it."""
        if self.spec:
            return self.spec
        if self.from_path:
            return f"--from {self.from_path} --backend {self.backend}"
        if self.image:
            return f"--image {self.image}"
        return f"--backend {self.backend}"


@dataclass(frozen=True)
class RegisterEnvResult:
    """What a registration did.

    Attributes:
        name: The env name.
        container: The image reference recorded, or ``None``.
        dependants: ``module/method`` for each method to register again.
        log_path: The registration's log, or ``None`` (refused before one
            was opened, or it could not be created).
        refusal: ``None`` for a registration, else :data:`REFUSED`,
            :data:`STOPPED`, :data:`BUILD_RUNNING`, :data:`TOKEN_MISSING` or
            :data:`TOKEN_STALE`.
        message: The refusal's text as the verb prints it (without the log).
        build_id: The build's id, once it was claimed.
        warnings: The warning lines printed on the way.
        running: The running build, for :data:`BUILD_RUNNING`.
    """

    name: str
    container: str | None = None
    dependants: tuple[str, ...] = ()
    log_path: Path | None = None
    refusal: str | None = None
    message: str | None = None
    build_id: str | None = None
    warnings: tuple[str, ...] = ()
    running: jobs.EnvBuildJob | None = None

    @property
    def exit_code(self) -> int:
        """0 registered, 130 stopped, 1 any other refusal."""
        if self.refusal is None:
            return 0
        return INTERRUPTED_EXIT if self.refusal == STOPPED else 1


@dataclass(frozen=True)
class PlanCheck:
    """One check of a plan: what was checked, whether it passed, and why not."""

    name: str
    ok: bool
    message: str | None = None


@dataclass(frozen=True)
class RegisterEnvPlan:
    """The checks before a build, and the token the build carries.

    Attributes:
        request: The request planned.
        checks: Each check, in order; the first failing one stops the rest.
        token: The token over the request and the env's current record.
        refusal: ``None`` when every check passed, else the kind.
        message: The first failing check's message.
        running: The running build, for :data:`BUILD_RUNNING`.
    """

    request: RegisterEnvRequest
    checks: tuple[PlanCheck, ...] = field(default_factory=tuple)
    token: str = ""
    refusal: str | None = None
    message: str | None = None
    running: jobs.EnvBuildJob | None = None


def plan_token(request: RegisterEnvRequest, project_dir: Path) -> str:
    """Return the token over *request* and the env's current record.

    The record is read as the registration reads it; an unreadable manifest
    makes its own token, so a later readable one is a change.

    Args:
        request: The request.
        project_dir: The project root.

    Returns:
        A hex sha256.
    """
    from .manifest import load_manifest_for_register

    try:
        record = load_manifest_for_register(project_dir).get("envs", {}).get(
            request.name)
    except (OSError, ValueError) as exc:
        record = {"unreadable": str(exc)}
    blob = json.dumps({"request": asdict(request), "record": record},
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _checked_arguments(request: RegisterEnvRequest):
    """Expand ``uv:`` and run the argument checks.

    Returns:
        ``(spec, from_path, backend, live, interpreter)``.

    Raises:
        RegisterRefused: The arguments are refused.
    """
    spec, backend, from_path = expand_uv_spec(request.spec, request.backend,
                                              request.from_path)
    resolved, live, interpreter = check_register_args(
        spec=spec, backend=backend, from_path=from_path, dry_run=False,
        interpreter_path=request.interpreter_path,
        python_path=request.python_path, groups=request.groups,
        extras=request.extras)
    return spec, from_path, resolved, live, interpreter


def _push_name_refusal(request: RegisterEnvRequest, backend: str,
                       project_dir: Path) -> str | None:
    """Return the refusal of a name no registry accepts, before the claim.

    :func:`wfc.environments.register` makes the same check as its own guard;
    answering it before the build is claimed means the refusal writes no job
    file. A name the existing-name refusal answers (recorded, no
    ``--force``) and a manifest or registry table that cannot be read are
    left to the build's own checks, which refuse them as before.

    Args:
        request: The request.
        backend: The resolved backend.
        project_dir: The project root.

    Returns:
        The reason, or ``None``.
    """
    from .build import _registry_base, push_name_refusal
    from .manifest import load_manifest_for_register

    try:
        registered = request.name in load_manifest_for_register(
            project_dir).get("envs", {})
        if registered and not request.force:
            return None
        return push_name_refusal(
            request.name, base=_registry_base(project_dir), backend=backend,
            image=request.image, push=not request.no_push, registered=registered)
    except (OSError, ValueError):
        return None


def plan_register_env(request: RegisterEnvRequest, *, project_dir: Path,
                      docker_gate: Callable[[], str | None]) -> RegisterEnvPlan:
    """Check a registration before it builds; write nothing.

    Args:
        request: The request.
        project_dir: The project root.
        docker_gate: The Docker readiness probe (its message, or ``None``).

    Returns:
        The plan: the checks, the token, and the first refusal.
    """
    from ..contracts import validate_env_name

    checks: list[PlanCheck] = []
    token = plan_token(request, project_dir)

    def refused(check: str, message: str, kind: str = REFUSED,
                running: jobs.EnvBuildJob | None = None) -> RegisterEnvPlan:
        checks.append(PlanCheck(check, False, message))
        return RegisterEnvPlan(request, tuple(checks), token, kind, message,
                               running)

    try:
        validate_env_name(request.name)
    except ValueError as exc:
        return refused("name", f"ERROR: {exc}")
    checks.append(PlanCheck("name", True))
    try:
        _spec, _from, backend, _live, _interpreter = _checked_arguments(request)
    except RegisterRefused as exc:
        return refused("arguments", f"ERROR: {exc}")
    checks.append(PlanCheck("arguments", True))
    try:
        refuse_recorded_name(name=request.name, force=request.force,
                              project_dir=project_dir)
    except RegisterRefused as exc:
        return refused("existing env", f"ERROR: {exc}")
    checks.append(PlanCheck("existing env", True))
    name_problem = _push_name_refusal(request, backend, project_dir)
    if name_problem is not None:
        return refused("registry name", f"ERROR: {name_problem}")
    checks.append(PlanCheck("registry name", True))
    running = jobs.running_build_for(project_dir, request.name)
    if running is not None:
        return refused("running build", f"ERROR: {jobs.BuildRunning(running)}",
                       BUILD_RUNNING, running)
    checks.append(PlanCheck("running build", True))
    docker_message = docker_gate()
    if docker_message is not None:
        return refused("docker", docker_message)
    checks.append(PlanCheck("docker", True))
    return RegisterEnvPlan(request, tuple(checks), token)


@workflow(purpose="Register an env for any surface: check the arguments and the "
                  "plan's token, claim the build (one per env name), refuse an "
                  "existing name, ask Docker, stage the source, build and record "
                  "it, and end the job file; return the result, printing only "
                  "the phase lines")
def run_register_env(
    request: RegisterEnvRequest,
    *,
    project_dir: Path,
    docker_gate: Callable[[], str | None],
    dependants: Sequence[str] = (),
    recording_versions: Sequence[tuple[str, str]] = (),
    recording_read_error: str | None = None,
    token: str | None = None,
    check_token: bool = False,
    stop: threading.Event | None = None,
    spinner: bool = True,
    verbose: bool = False,
    stream: IO[str] | None = None,
    build_id: str | None = None,
    started_by: str = "wfc register-env",
    on_start: Callable[[jobs.EnvBuildJob, progress.Reporter], None] | None = None,
) -> RegisterEnvResult:
    """Register an env and return what happened.

    The checks run cheapest first, as ``wfc register-env`` has always run
    them: the arguments, then (with ``check_token``) the plan's token, then,
    with the log open, the build's claim, the existing name, Docker (after a
    uv project's host-only staging), the staging and the build.

    Args:
        request: What to register.
        project_dir: The project root.
        docker_gate: The Docker readiness probe.
        dependants: The methods whose newest version records the env, read
            by the caller from Registration; returned on success.
        recording_versions: The versions recording the env, with the image
            each recorded.
        recording_read_error: The caller's error reading those lists.
        token: The plan's token, for ``check_token``.
        check_token: Refuse a missing token (:data:`TOKEN_MISSING`) or one
            that no longer matches the request and record
            (:data:`TOKEN_STALE`) before anything is written.
        stop: Set to stop the build (the canvas's cancel).
        spinner: Whether the build may show its spinner (``False`` under
            the server).
        verbose: Print the build's whole output as it arrives.
        stream: Where the phase lines go; stderr when ``None``.
        build_id: A caller-chosen build id, or ``None`` for a new one.
        started_by: Who starts the build, as a refusal names it.
        on_start: Called with the job and the reporter once the build is
            claimed, for a caller that follows the build's stream.

    Returns:
        The :class:`RegisterEnvResult`.
    """
    from .docker import BuildInterruptedError

    name = request.name
    口 = Step(step_num=1, name="Check the arguments",
             purpose="Expand uv:<folder>, then the argument checks; a refusal "
                     "opens no log")
    try:
        spec, from_path, backend, live, interpreter = _checked_arguments(request)
    except RegisterRefused as exc:
        return RegisterEnvResult(name, refusal=REFUSED, message=f"ERROR: {exc}")

    口 = Step(step_num=2, name="Check the plan's token",
             purpose="A build from a plan carries its token; a missing one "
                     "or one the request or record no longer matches is "
                     "refused before anything is written")
    if check_token:
        if not token:
            return RegisterEnvResult(
                name, refusal=TOKEN_MISSING,
                message="ERROR: this build carries no plan; ask for the plan "
                        "first and build with its token.")
        if token != plan_token(request, project_dir):
            return RegisterEnvResult(
                name, refusal=TOKEN_STALE,
                message=f"ERROR: the plan for env {name!r} no longer matches "
                        f"the request or the env's record; ask for the plan "
                        f"again.")

    with progress.registration_log(project_dir, name, stream=stream, stop=stop,
                                   spinner=spinner, verbose=verbose) as reporter:
        log_path = reporter.log_path

        def ended(refusal: str | None, message: str | None, *,
                  container: str | None = None,
                  job: jobs.EnvBuildJob | None = None,
                  running: jobs.EnvBuildJob | None = None) -> RegisterEnvResult:
            if message is not None:
                reporter.log(message)
            if job is not None:
                state = (jobs.DONE if refusal is None else
                         jobs.CANCELLED if refusal == STOPPED else jobs.FAILED)
                jobs.finish_build(project_dir, job, state, container=container,
                                  message=message)
            return RegisterEnvResult(
                name, container=container,
                dependants=tuple(dependants) if refusal is None else (),
                log_path=log_path, refusal=refusal, message=message,
                build_id=None if job is None else job.id,
                warnings=tuple(reporter.warnings), running=running)

        def stopped(what: str, job: jobs.EnvBuildJob) -> RegisterEnvResult:
            return ended(STOPPED, f"Stopped: {what} was stopped and nothing was "
                                  f"recorded.", job=job)

        口 = Step(step_num=3, name="Claim the build",
                 purpose="Refuse a name no registry accepts first, writing "
                         "nothing; then write the job file, refusing a second "
                         "build of the name while one runs, naming it")
        name_problem = _push_name_refusal(request, backend, project_dir)
        if name_problem is not None:
            return ended(REFUSED, f"ERROR: {name_problem}")
        try:
            job = jobs.claim_build(project_dir, name=name,
                                   source=request.describe_source(),
                                   started_by=started_by, build_id=build_id,
                                   log=log_path)
        except jobs.BuildRunning as exc:
            return ended(BUILD_RUNNING, f"ERROR: {exc}", running=exc.job)
        except (jobs.ClaimLockError, ValueError) as exc:
            return ended(REFUSED, f"ERROR: {exc}")
        if on_start is not None:
            on_start(job, reporter)

        口 = Step(step_num=4, name="Refuse an existing name, then ask Docker",
                 purpose="Both before any staging but a uv project's, whose "
                         "host-only staging comes before Docker is asked")
        try:
            refuse_recorded_name(name=name, force=request.force,
                                  project_dir=project_dir)
        except RegisterRefused as exc:
            return ended(REFUSED, f"ERROR: {exc}", job=job)
        from .uv import UV_BACKEND

        docker_first = backend != UV_BACKEND
        if docker_first and (docker_message := docker_gate()) is not None:
            return ended(REFUSED, docker_message, job=job)

        口 = Step(step_num=5, name="Stage the source",
                 purpose="Capture a live env, read a --from file or export a "
                         "uv project into the source payload")
        if stop is not None and stop.is_set():
            return stopped("the registration", job)
        try:
            with progress.phase("capture"):
                source = stage_source(
                    live=live, spec=spec, backend=backend, from_path=from_path,
                    image=request.image, project_dir=project_dir,
                    groups=request.groups, extras=request.extras)
        except RegisterRefused as exc:
            return ended(REFUSED, f"ERROR: {exc}", job=job)
        except KeyboardInterrupt:
            # Ctrl-C during the capture: its command got the same Ctrl-C;
            # the capture writes nothing.
            return stopped("the capture", job)
        if not docker_first and (docker_message := docker_gate()) is not None:
            return ended(REFUSED, docker_message, job=job)

        口 = Step(step_num=6, name="Build and record the env",
                 purpose="wfc.environments.register: build, resolve, record, "
                         "push and commit; a stop or Ctrl-C during a build "
                         "records nothing")
        if stop is not None and stop.is_set():
            return stopped("the registration", job)
        try:
            record = register_record(
                name=name, backend=backend, source=source,
                base_image=request.base_image, force=request.force,
                project_dir=project_dir, python_override=interpreter,
                recording_versions=recording_versions,
                recording_read_error=recording_read_error,
                push=not request.no_push)
        except RegisterRefused as exc:
            return ended(REFUSED, f"ERROR: {exc}", job=job)
        except BuildInterruptedError:
            # docker.build ended the build before raising; the record step
            # comes after the builds, so nothing is recorded or captured.
            return stopped("the image build", job)
        return ended(None, None, container=record.container, job=job)
