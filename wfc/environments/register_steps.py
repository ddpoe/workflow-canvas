"""The steps of registering an env, printing nothing: checks, staging, the record.

:func:`wfc.environments.register_env.run_register_env` (the core every surface
calls) and ``wfc register-env --dry-run`` (:mod:`wfc.environments.verbs`) both
run them: :func:`expand_uv_spec` and :func:`check_register_args` (the argument
checks, before any staging or Docker work), :func:`refuse_recorded_name`, the
staging by mode (:func:`stage_source`: :func:`stage_live_env_source`,
:func:`stage_uv_project`, :func:`stage_from_path`), and
:func:`register_record`, the call to :func:`wfc.environments.register`. A
refusal is a :class:`RegisterRefused`, whose text the caller shows after
``ERROR: ``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from axiom_annotations import task


class RegisterRefused(Exception):
    """A registration refusal: the caller shows ``ERROR: <message>``."""


def expand_uv_spec(spec: str | None, backend: str | None,
                   from_path: str | None) -> tuple[str | None, str | None, str | None]:
    """Turn the spec ``uv:<project folder>`` into ``--from <folder> --backend uv``.

    Args:
        spec: The positional spec, or ``None``.
        backend: ``--backend``, or ``None``.
        from_path: ``--from``, or ``None``.

    Returns:
        ``(spec, backend, from_path)``: unchanged for any other spec.

    Raises:
        RegisterRefused: ``uv:`` names no folder, or ``--from`` or ``--backend`` is
            given with it.
    """
    from .uv import UV_BACKEND

    prefix = f"{UV_BACKEND}:"
    if spec is None or not spec.startswith(prefix):
        return spec, backend, from_path
    folder = spec[len(prefix):]
    if not folder:
        raise RegisterRefused(f"{prefix}<project folder> names no folder.")
    if backend is not None or from_path is not None:
        raise RegisterRefused(
            f"positional '{spec}' means --from {folder} --backend "
            f"{UV_BACKEND}; do not also pass --from or --backend.")
    return None, UV_BACKEND, folder


def check_register_args(
    *,
    spec: str | None,
    backend: str | None,
    from_path: str | None,
    dry_run: bool,
    interpreter_path: str | None,
    python_path: str | None,
    groups: Sequence[str] = (),
    extras: Sequence[str] = (),
) -> tuple[str, bool, str | None]:
    """The argument checks of ``register-env``, run before any staging or Docker work.

    Args:
        spec: The positional spec, or ``None``.
        backend: ``--backend``, or ``None``.
        from_path: ``--from``, or ``None``.
        dry_run: Whether ``--dry-run`` was passed.
        interpreter_path: ``--interpreter``, or ``None``.
        python_path: ``--python``, or ``None``.
        groups: ``--group`` values (valid with ``--backend uv`` only).
        extras: ``--extra`` values (valid with ``--backend uv`` only).

    Returns:
        ``(backend, live, interpreter)``: the backend (from the typed spec or
        ``--backend``), whether the spec names a live env to capture, and the
        ``--interpreter``/``--python`` value.

    Raises:
        RegisterRefused: The arguments contradict each other or name no source.
    """
    # ---- Mutex enforcement: typed-spec ⨯ --backend ⨯ --from ----
    inferred_backend: str | None = (
        typed_spec_backend(spec) if spec else None
    )

    if inferred_backend is not None and backend is not None:
        raise RegisterRefused(
            f"positional typed-spec '{spec}' implies "
            f"backend '{inferred_backend}'; do not also pass --backend."
        )
    if inferred_backend is not None and from_path is not None:
        raise RegisterRefused(
            f"positional typed-spec '{spec}' captures "
            f"from a live env; --from is for file-mode only."
        )
    if from_path is not None and backend is None:
        raise RegisterRefused("--from <path> requires --backend pixi|conda|uv.")
    if (
        spec is not None
        and inferred_backend is None
        and backend is None
    ):
        raise RegisterRefused(
            f"positional '{spec}' is not a typed env "
            f"spec (use conda:<env>, pixi:<proj>:<env>, or pixi:<name>) "
            f"and no --backend was provided."
        )
    if (
        spec is None
        and from_path is None
        and backend is None
    ):
        raise RegisterRefused(
            "wfc register-env requires either a positional typed "
            "spec (conda:<env> / pixi:<...>), --from <path> --backend "
            "pixi|conda|uv, or --backend byo --image docker://..."
        )

    resolved_backend = inferred_backend or backend
    # The refusals above leave a typed spec or --backend to name it.
    assert resolved_backend is not None

    # --group / --extra choose what a uv project's export includes; no other
    # backend reads them.
    from .uv import UV_BACKEND

    if (groups or extras) and resolved_backend != UV_BACKEND:
        raise RegisterRefused(
            "--group and --extra choose a uv project's dependency groups "
            f"and extras; they are valid with --backend {UV_BACKEND} only.")
    if resolved_backend == UV_BACKEND and from_path is None:
        raise RegisterRefused(
            f"--backend {UV_BACKEND} requires --from <path>: a uv project "
            f"directory or its uv.lock.")
    if any(group.strip().lower().replace("_", "-") == "dev" for group in groups):
        raise RegisterRefused(
            "--group dev cannot be installed: the uv export runs with "
            "--no-dev, which drops the dev group even when it is named. Move "
            "what the image needs into another dependency group and name "
            "that with --group.")

    # pixi/conda registration must name its source explicitly (file mode
    # or live-spec capture).
    from .backends import BACKENDS

    row = BACKENDS.get(resolved_backend)
    if (
        row is not None
        and row.builds_image
        and inferred_backend is None
        and from_path is None
    ):
        raise RegisterRefused(
            f"--backend {resolved_backend} requires --from <path> "
            f"(file mode: a pixi.lock for pixi, an explicit-list for "
            f"conda) or a positional typed spec "
            f"(pixi:<proj>:<env> / conda:<env>) to capture from a live "
            f"env. Source files are never read implicitly from the "
            f"project root."
        )

    # ---- --interpreter / --python merge ----
    # Same recorded field (EnvRecord.python). Passing both is ambiguous —
    # reject up front, before any staging or docker work, so nothing is
    # recorded from a contradictory invocation.
    if interpreter_path is not None and python_path is not None:
        raise RegisterRefused(
            "pass only one of --interpreter/--python (same option; "
            "--interpreter is the documented name)."
        )

    if dry_run and inferred_backend is not None and spec is not None:
        raise RegisterRefused(_live_dry_run_advice(spec, inferred_backend))

    return resolved_backend, inferred_backend is not None, interpreter_path or python_path


def _live_dry_run_advice(spec: str, backend: str) -> str:
    """Say why ``--dry-run`` cannot render an installed env, and what to do.

    The advice is one the user can follow on their own host: a pixi env has
    a ``pixi.lock`` on every host; a conda env on linux-64 can write its
    explicit list; a conda env on Windows or macOS has no Linux package list
    until the registration's solve.

    Args:
        spec: The positional typed spec (``conda:<env>``, ``pixi:...``).
        backend: The backend the spec names.

    Returns:
        The refusal text.
    """
    from .host import IMAGE_CONDA_PLATFORM, host_conda_platform

    if backend != "conda":
        return (f"--dry-run cannot read an installed {backend} env. Name its "
                f"pixi.lock instead: --from <path to pixi.lock> --backend "
                f"{backend} --dry-run.")
    if host_conda_platform() != IMAGE_CONDA_PLATFORM:
        return ("--dry-run cannot show an installed conda env's recipe on "
                "this host: it is known only after the Linux solve. Register "
                "it without --dry-run and follow the phases; the log keeps "
                "every step.")
    env = spec.split(":", 1)[1]
    return (f"--dry-run cannot read an installed conda env. Save its explicit "
            f"list (conda list --explicit --md5 --name {env} > {env}.txt), "
            f"then pass --from {env}.txt --backend conda --dry-run.")


def stage_source(
    *,
    live: bool,
    spec: str | None,
    backend: str,
    from_path: str | None,
    image: str | None,
    project_dir: Path,
    groups: Sequence[str] = (),
    extras: Sequence[str] = (),
) -> dict:
    """The staging by mode: shape the *source* payload :func:`wfc.environments.register` takes.

    Args:
        live: Whether *spec* names a live env to capture (mode 1).
        spec: The typed spec, for mode 1.
        backend: The resolved backend.
        from_path: ``--from``, for mode 2.
        image: ``--image``, for mode 3 (byo).
        project_dir: The wfc project root.
        groups: ``--group``, for a uv project.
        extras: ``--extra``, for a uv project.

    Returns:
        The source payload.

    Raises:
        RegisterRefused: The capture or the file read failed, or byo has no image.
    """
    if live:
        # Mode 1: positional typed-spec → live-env capture.
        try:
            return stage_live_env_source(
                live_spec=spec,
                project_dir=project_dir,
            )
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            raise RegisterRefused(str(exc)) from exc
    from .uv import UV_BACKEND

    if from_path is not None and backend == UV_BACKEND:
        # Mode 2, a uv project: checked and exported on the host.
        return stage_uv_project(Path(from_path).resolve(), groups, extras)
    if from_path is not None:
        # Mode 2: --from <path>.
        try:
            return stage_from_path(
                backend=backend,
                from_path=Path(from_path).resolve(),
            )
        except (ValueError, FileNotFoundError) as exc:
            raise RegisterRefused(str(exc)) from exc
    # Mode 3: byo image mode (pixi/conda without a spec or --from were
    # rejected by check_register_args).
    if not image:
        raise RegisterRefused("--backend byo requires --image docker://...")
    return {"image": image}


def refuse_recorded_name(*, name: str, force: bool, project_dir: Path) -> None:
    """Refuse a name ``.wfc/envs.json`` already records, before Docker is asked.

    :func:`wfc.environments.register` makes the same check as its own guard;
    making it here too lets the refusal reach a user whose host has no Docker.

    Args:
        name: The env name.
        force: ``--force``: replace an existing record.
        project_dir: The wfc project root.

    Raises:
        RegisterRefused: *name* is recorded and ``force`` is ``False``, or the
            manifest cannot be read.
    """
    from .build import refuse_existing_name
    from .manifest import load_manifest_for_register

    try:
        refuse_existing_name(load_manifest_for_register(project_dir), name, force)
    except (FileExistsError, ValueError) as exc:
        raise RegisterRefused(str(exc)) from exc


def register_record(
    *,
    name: str,
    backend: str,
    source: dict,
    base_image: str | None,
    force: bool,
    project_dir: Path,
    python_override: str | None,
    recording_versions: Sequence[tuple[str, str]] = (),
    recording_read_error: str | None = None,
    push: bool = True,
):
    """The call to :func:`wfc.environments.register`.

    Args:
        name: The env name.
        backend: The resolved backend.
        source: The staged source payload.
        base_image: The base-image override, or ``None``.
        force: Replace an existing record.
        project_dir: The wfc project root.
        python_override: The recorded interpreter, or ``None``.
        recording_versions: The versions recording the env, with the image
            each recorded.
        recording_read_error: The caller's error reading the version
            lists, or ``None``.
        push: Push the image when the project has a registry base.

    Returns:
        The persisted :class:`wfc.environments.EnvRecord`.

    Raises:
        RegisterRefused: ``register`` refused the env, its Docker work failed, or
            the image's captures folder could not be read.
    """
    from .. import environments as envs_mod
    from .captures import CaptureError

    try:
        return envs_mod.register(
            name=name,
            backend=backend,
            source=source,
            base_image=base_image,
            force=force,
            project_dir=project_dir,
            python_override=python_override,
            recording_versions=recording_versions,
            recording_read_error=recording_read_error,
            push=push,
        )
    except (FileExistsError, FileNotFoundError, ValueError, RuntimeError,
            CaptureError) as exc:
        raise RegisterRefused(str(exc)) from exc


def typed_spec_backend(spec: str) -> str | None:
    """Infer backend from a typed env spec, or ``None`` if not typed.

    Recognized prefixes:

    * ``conda:<env>``     -> ``"conda"``
    * ``pixi:<name>``     -> ``"pixi"``
    * ``pixi:<proj>:<env>`` -> ``"pixi"``

    Bare names (``"image-io"``, ``"my_env"``, ``"conda"``, ``"pixi"``,
    ``"byo"``) all have NO colon and return ``None`` —
    those are positional env-name slots or backend names, not typed
    specs.
    """
    from .backends import BACKENDS

    if ":" not in spec:
        return None
    head = spec.split(":", 1)[0]
    row = BACKENDS.get(head)
    return head if row is not None and row.live_spec else None


@task(purpose="Capture a live conda or pixi env's lock, explicit list and pip "
              "freeze into the source payload register-env builds from; a "
              "conda env on a host that is not linux-64 is captured as a "
              "pinned spec to solve for linux-64, with the host's capture kept")
def stage_live_env_source(live_spec: str, project_dir: Path) -> dict:
    """Capture introspection blobs from the live env named by *live_spec*.

    Returns a *source* payload dict shaped for :func:`wfc.environments.register`
    so the resolved env's pixi.lock / pixi.toml / conda explicit-list /
    pip-freeze land in the build context.

    A conda env whose host is not linux-64 (Windows, macOS), or whose
    explicit list names another platform, cannot install its own list into
    the image. Its payload is instead the solve payload of
    :func:`wfc.environments.introspect.solve_capture_source`: each requested
    package pinned to its installed version, the ``pypi``-channel pip set,
    and the host's own capture for the captures folder's ``host/``. A cloned
    env on that path is refused
    (:func:`wfc.environments.introspect.clone_refusal`) once its requested
    packages are read, before the other conda calls and any build; where the
    env's own list is staged, a clone is captured as any env is.

    Raises:
        ValueError: If the env spec is unknown, the env cannot be
            resolved, the captured-content read fails, or the env is a
            clone that would have to be solved for linux-64.
        FileNotFoundError: If a required source file (pixi.lock,
            pixi.toml) is missing from the resolved env's project dir.
    """
    from datetime import UTC, datetime

    from ..persistence import read_config
    from .dockerfiles.conda import explicit_list_foreign_platforms
    from .host import (
        IMAGE_CONDA_PLATFORM,
        _find_python_in_env,
        host_conda_platform,
        resolve_conda_env_dir,
        resolve_python_for_env,
    )
    from .introspect import (
        PIP_MISSING_SENTINEL,
        clone_refusal,
        conda_env_export_from_history,
        conda_list_explicit,
        conda_list_json,
        conda_version,
        pip_freeze_best_effort,
        solve_capture_source,
    )

    config = read_config(project_dir)
    pixi_root = config.get("pixi_root") or None
    conda_root = config.get("conda_root") or None

    source: dict = {}
    head = live_spec.split(":", 1)[0]

    if head == "conda":
        # Resolve the env PREFIX directly (not via its python binary): a
        # python-free conda env (e.g. conda-forge r-base only) has no
        # interpreter to locate, but its explicit list still captures fine.
        env_name = live_spec.split(":", 1)[1]
        env_prefix = resolve_conda_env_dir(env_name, conda_root)
        explicit_list = conda_list_explicit(env_prefix)
        try:
            env_python = _find_python_in_env(env_prefix)
        except ValueError:
            # No python in the env — nothing pip could have installed.
            # Record the sentinel; the conda Dockerfile generator omits the
            # pip layers for it.
            pip_freeze = PIP_MISSING_SENTINEL
        else:
            pip_freeze = pip_freeze_best_effort(env_python)

        host_platform = host_conda_platform()
        if (host_platform == IMAGE_CONDA_PLATFORM
                and not explicit_list_foreign_platforms(explicit_list)):
            source["explicit_list_content"] = explicit_list
            source["pip_freeze_content"] = pip_freeze
            return source
        # The env's own packages cannot install into the linux-64 image:
        # solve for linux-64 from what the user asked for, pinned to the
        # versions installed here, and keep the host's capture for host/.
        from_history = conda_env_export_from_history(env_prefix)
        # A clone's history asks for another platform's exact builds, which
        # no linux-64 solve can satisfy: refuse it here, before any build.
        foreign = sorted(explicit_list_foreign_platforms(explicit_list))
        cloned = clone_refusal(
            env_name=env_name,
            env_path=env_prefix,
            from_history=from_history,
            platform=(host_platform if host_platform != IMAGE_CONDA_PLATFORM
                      or not foreign else foreign[0]),
        )
        if cloned is not None:
            raise ValueError(cloned)
        return solve_capture_source(
            explicit_list=explicit_list,
            from_history=from_history,
            installed=conda_list_json(env_prefix),
            pip_freeze=pip_freeze,
            host_platform=host_platform,
            conda_version=conda_version(),
            captured_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )

    env_python = resolve_python_for_env(
        live_spec,
        pixi_root=pixi_root,
        project_dir=project_dir,
    )

    if head == "pixi":
        # env_python is at <pixi-project>/envs/<env>/bin/python (posix)
        # or <pixi-project>/envs/<env>/python.exe (windows). Walk up to
        # the pixi-project directory and read pixi.lock + pixi.toml.
        env_dir = (
            env_python.parent.parent
            if env_python.name == "python"
            else env_python.parent
        )
        pixi_project_dir = env_dir.parent.parent
        lock = pixi_project_dir / "pixi.lock"
        toml = pixi_project_dir / "pixi.toml"
        if not lock.exists():
            raise FileNotFoundError(
                f"pixi.lock not found next to env at {pixi_project_dir} — "
                f"run `pixi install` to regenerate it."
            )
        source["pixi_lock_content"] = lock.read_text(encoding="utf-8")
        if toml.exists():
            source["pixi_toml_content"] = toml.read_text(encoding="utf-8")
    else:
        raise ValueError(
            f"Live-env capture not supported for spec {live_spec!r}."
        )

    source["pip_freeze_content"] = pip_freeze_best_effort(env_python)
    return source


def stage_uv_project(from_path: Path, groups: Sequence[str],
                      extras: Sequence[str]) -> dict:
    """Check a uv project and export its requirements; print its warnings.

    Args:
        from_path: ``--from``: the project directory or its ``uv.lock``.
        groups: ``--group`` values.
        extras: ``--extra`` values.

    Returns:
        The source payload (see :func:`wfc.environments.uv.capture_project`).

    Raises:
        RegisterRefused: The project cannot be built, or uv failed.
    """
    from . import progress
    from .uv import capture_project

    try:
        capture = capture_project(from_path, groups=groups, extras=extras)
    except (ValueError, OSError, RuntimeError) as exc:
        raise RegisterRefused(str(exc)) from exc
    for warning in capture.warnings:
        progress.warn(f"WARNING: {warning}")
    return capture.source


def stage_from_path(backend: str, from_path: Path) -> dict:
    """Read a user-supplied source file and shape it for ``wfc.environments.register``.

    The file is a conda explicit list, a ``pixi.lock``, or an env's own
    ``packages.lock`` from its captures folder. A ``packages.lock`` is split
    on :data:`~wfc.environments.packages.PIP_FREEZE_DELIMITER` as
    :func:`~wfc.environments.packages.parse_packages` splits it: the part
    before is the explicit list or the pixi lock, the part after is the pip
    set, staged as a live capture's pip freeze so the recipe's pip layer
    installs it. A file with no delimiter is the list or lock whole, with an
    empty pip freeze.

    For pixi, an adjacent ``pixi.toml`` next to the lock is also copied
    when present.

    Args:
        backend: ``--backend``: ``conda`` or ``pixi``.
        from_path: ``--from``: the resolved path of the file.

    Returns:
        The source payload: the list or lock, the optional ``pixi.toml`` and
        the pip freeze.

    Raises:
        FileNotFoundError: If *from_path* does not exist.
        ValueError: If *backend* is not pixi or conda.
    """
    from .packages import PIP_FREEZE_DELIMITER

    if not from_path.exists():
        raise FileNotFoundError(f"--from path does not exist: {from_path}")

    if backend not in ("conda", "pixi"):
        raise ValueError(
            f"--from is only valid for --backend pixi, conda or uv, not {backend!r}."
        )
    lock_part, _sep, pip_part = from_path.read_text(
        encoding="utf-8").partition(PIP_FREEZE_DELIMITER)

    source: dict = {}
    if backend == "conda":
        source["explicit_list_content"] = lock_part
    else:
        source["pixi_lock_content"] = lock_part
        sibling_toml = from_path.parent / "pixi.toml"
        if sibling_toml.exists():
            source["pixi_toml_content"] = sibling_toml.read_text(encoding="utf-8")
    # The pip set of an env's own packages.lock; empty for a plain list or lock.
    source["pip_freeze_content"] = pip_part
    return source
