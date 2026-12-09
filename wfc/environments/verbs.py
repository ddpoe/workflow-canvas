"""The env verbs: ``wfc list-envs``, ``show-env``, ``delete-env`` and ``register-env``.

Each body takes plain values, prints what the verb prints and returns its
exit code; ``wfc/cli.py`` parses the arguments and calls it.

``register-env`` prints what the core
(:func:`wfc.environments.register_env.run_register_env`) returns; its
``--dry-run`` runs the core's argument checks and staging reads
(:mod:`wfc.environments.register_steps`) and renders the Dockerfile.  Like
``delete-env``'s references, the Docker probe arrives as a value (a callable),
so this package never imports Execution.

``delete-env`` takes the method versions that record the env (or the error
reading them) as a value, and ``register-env`` the methods whose newest
version uses it (its dependants). The caller reads them from Registration,
so this package never imports Registration. ``delete-env``'s question
arrives as a callable too: the CLI asks it through :mod:`wfc.confirm`.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from axiom_annotations import task

from .. import layout
from ..persistence import project_root as get_project_root
from .register_steps import (
    RegisterRefused,
    check_register_args,
    expand_uv_spec,
    stage_from_path,
    stage_uv_project,
)

if TYPE_CHECKING:
    from .leftovers import LeftoverCounts
    from .manifest import EnvRecord
    from .registry import RegistryChip

logger = logging.getLogger(__name__)


# =============================================================================
# list-envs, show-env, delete-env
# =============================================================================


#: Reads the method versions recording an env: ``[(module/method vN,
#: env_fingerprint)]``, as Registration's ``version_fingerprints_recording_env``
#: does. ``ValueError`` for an unreadable version list.
VersionsOf = Callable[[str], Sequence[tuple[str, str | None]]]


def _registry_chip(name: str, record: EnvRecord, project_dir: Path,
                   versions_of: VersionsOf | None) -> RegistryChip:
    """The env's :func:`wfc.environments.registry_chip`, as the canvas row reads it.

    The versions are read through *versions_of*; an unreadable version list
    counts no older image, as the canvas does.
    """
    from .registry import registry_chip

    versions: Sequence[tuple[str, str | None]] = []
    if versions_of is not None:
        try:
            versions = versions_of(name)
        except (ValueError, RuntimeError):
            versions = []
    return registry_chip(name, project_dir, container=record.container,
                         fingerprint=record.env_fingerprint, versions=versions)


def _registry_lines(name: str, record: EnvRecord, project_dir: Path,
                    versions_of: VersionsOf | None) -> list[tuple[str, str]]:
    """show-env's registry lines: the chip's word, the base, the refs, the fixes.

    The pushed ref and digest come from the image's ``pushed.json``, at the
    base it was pushed to, which after a base switch may not be the
    project's (the chip then says ``not pushed``); a byo
    image's own registry ref and a name's reason come from the chip; the
    notes are the canvas tooltip's lines (:func:`wfc.environments.chip_notes`).
    """
    from .captures import CaptureError, pushed_record
    from .registry import CHIP_PUSHED, chip_label, chip_notes, registry_ref

    chip = _registry_chip(name, record, project_dir, versions_of)
    lines = [("registry_status", chip_label(chip)),
             ("registry_base", chip.base or "")]
    if chip.state == CHIP_PUSHED and chip.own_registry:
        lines.append(("own_registry", chip.own_registry))
    else:  # a push record, at this base or one the project moved from
        try:
            pushed = pushed_record(name, record.env_fingerprint, project_dir)
        except CaptureError:
            pushed = None
        if pushed is not None:
            at = pushed.pushed_to(chip.base)
            if at:
                lines.append(("pushed_ref", registry_ref(at, name, pushed.digest)))
            lines.append(("pushed_digest", pushed.digest))
    lines.extend(("registry_note", note) for note in chip_notes(name, chip))
    return lines


@dataclass(frozen=True)
class EnvListing:
    """One row of ``wfc list-envs``.

    Attributes:
        name: The env's name (its manifest key).
        backend: Its backend.
        container: Its container image reference.
        built_at: When it was built, or ``""``.
        registry: Where its image is, in the canvas Registry chip's words.
    """

    name: str
    backend: str
    container: str
    built_at: str
    registry: str


@task(purpose="List every env in the manifest with where its image is, in the "
              "canvas Registry chip's words",
      inputs="project dir, a reader of the method versions recording an env",
      outputs="list[EnvListing], by name",
      critical="reads the captures folders and the local daemon, never the "
               "registry; an unreadable manifest is a ValueError")
def env_listing(project_dir: Path, *,
                versions_of: VersionsOf | None = None) -> list[EnvListing]:
    """Every env in ``.wfc/envs.json``, with its registry state.

    The registry state is :func:`wfc.environments.chip_label` of the same
    :func:`wfc.environments.registry_chip` the canvas row reads; Docker not
    answering is ``unknown``.

    Args:
        project_dir: The project root.
        versions_of: Reads the method versions recording an env (the caller
            reads Registration); ``None`` counts no older images.

    Returns:
        One :class:`EnvListing` per env, sorted by name.

    Raises:
        ValueError: The manifest is unreadable.
    """
    from .. import environments as envs_mod
    from .registry import chip_label

    return [EnvListing(name=name, backend=r.backend, container=r.container,
                       built_at=r.built_at or "",
                       registry=chip_label(_registry_chip(name, r, project_dir,
                                                          versions_of)))
            for name, r in envs_mod.list_envs(project_dir)]


def _leftovers_footer(project_dir: Path,
                      leftovers: Callable[[Path], LeftoverCounts] | None) -> None:
    """Print list-envs' footer when an earlier run or crash left something running.

    The counts come from *leftovers*: only what there is to stop (the caller
    passes Execution's liveness in it). Nothing to stop, Docker not
    answering, or a count that fails prints nothing: the table above stands
    as it is. A count that fails is logged at debug.
    """
    if leftovers is None:
        return
    try:
        counts = leftovers(project_dir)
    except Exception:  # noqa: BLE001 - the footer never fails the listing
        logger.debug("list-envs: the leftovers footer could not be counted", exc_info=True)
        return
    if counts.containers is None or not counts.to_clear:
        return
    print(f"\n{counts.headline()} Run `wfc prune-envs` to see them and {counts.action()}.")


def _sessions_pointer(project_dir: Path) -> None:
    """Print list-envs' one line about sessions while one is disconnected.

    Nothing when none is disconnected or the sessions could not be listed
    (logged at debug): the table above stands as it is.
    """
    from .sessions import disconnected_pointer, list_sessions

    try:
        sessions = list_sessions(project_dir)
    except Exception:  # noqa: BLE001 - the pointer never fails the listing
        logger.debug("list-envs: the sessions could not be listed", exc_info=True)
        return
    line = disconnected_pointer(sessions)
    if line is not None:
        print(f"\n{line}")


def list_envs(*, versions_of: VersionsOf | None = None,
              leftovers: Callable[[Path], LeftoverCounts] | None = None) -> int:
    """``wfc list-envs``: print every env in ``.wfc/envs.json`` as a table.

    The rows are :func:`env_listing`'s; the REGISTRY column says where each
    env's image is, in the canvas Registry chip's words. When an earlier
    run or crash left run containers or env builds running, a footer gives
    the counts and names ``wfc prune-envs``; with Docker not answering
    there is no footer. While a session is disconnected, one more line
    points to ``wfc sessions`` (:func:`wfc.environments.disconnected_pointer`);
    sessions that cannot be listed print nothing.

    Args:
        versions_of: Reads the method versions recording an env (the caller
            reads Registration); ``None`` counts no older images.
        leftovers: Returns the project's
            :class:`wfc.environments.LeftoverCounts` (the caller passes
            Execution's liveness in it); ``None`` prints no footer.

    Returns:
        0 on success; 1 when no project is found or the manifest is unreadable.
    """
    try:
        project_dir = get_project_root()
    except RuntimeError as exc:
        print(f"ERROR: No wfc project found: {exc}", file=sys.stderr)
        return 1

    try:
        listing = env_listing(project_dir, versions_of=versions_of)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not listing:
        print("No container envs registered. "
              "Use `wfc register-env` to add one.")
        _leftovers_footer(project_dir, leftovers)
        _sessions_pointer(project_dir)
        return 0

    # Fixed-width table: name | backend | container | built_at | registry
    headers = ("NAME", "BACKEND", "CONTAINER", "BUILT AT", "REGISTRY")
    rows = [(e.name, e.backend, e.container, e.built_at, e.registry)
            for e in listing]
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in rows))
        for i in range(len(headers))
    ]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*row))
    _leftovers_footer(project_dir, leftovers)
    _sessions_pointer(project_dir)
    return 0


def show_env(name: str, *, versions_of: VersionsOf | None = None) -> int:
    """``wfc show-env <name>``: print the full record as key/value lines.

    Then the registry lines, from the same chip as ``wfc list-envs``'s
    REGISTRY column: ``registry_status`` (the chip's word and older counts),
    ``registry_base``, ``pushed_ref`` and ``pushed_digest`` for an image
    wfc pushed or ``own_registry`` for a byo registry image, and one
    ``registry_note`` per canvas-tooltip line, naming the fixing command.

    Args:
        name: The env to show.
        versions_of: Reads the method versions recording an env (the caller
            reads Registration); ``None`` counts no older images.

    Returns:
        0 on success; 1 when no project is found, the manifest is unreadable
        or no env has that name.
    """
    from .. import environments as envs_mod

    try:
        project_dir = get_project_root()
    except RuntimeError as exc:
        print(f"ERROR: No wfc project found: {exc}", file=sys.stderr)
        return 1

    try:
        record = envs_mod.get(name, project_dir)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if record is None:
        print(f"ERROR: env {name!r} not found in .wfc/envs.json", file=sys.stderr)
        return 1

    # The name is the manifest dict KEY, not a record field; print it
    # separately so users still see it on `wfc show-env <name>`.
    data = record.to_dict()
    keys = (
        "name", "backend", "source", "container", "python",
        "env_fingerprint", "source_fingerprint",
        "built_from_lock", "built_at",
    )
    registry = _registry_lines(name, record, project_dir, versions_of)
    width = max(len(k) for k in (*keys, *(key for key, _ in registry)))
    for key in keys:
        value: object
        if key == "name":
            value = name
        else:
            value = data.get(key)
        print(f"{key:<{width}} : {value if value is not None else ''}")
    for key, text in registry:
        print(f"{key:<{width}} : {text}")
    return 0


def delete_env(name: str, *, references: list[str], read_error: str | None = None,
               ask: Callable[[str], bool] | None = None) -> int:
    """``wfc delete-env <name>``: remove an env no method version records.

    While any version of any method records the env, the verb refuses and
    names every such version, ``--yes`` or not: removing the env would
    strand them. It refuses too when the caller could not read a version
    list, since an unreadable record is no permission. Otherwise it asks
    *ask*, then removes the env's record and its captures folder
    ``.wfc/captures/<env>/``, and commits both in one commit (no commit
    outside a git repository). Registry images are never touched.

    Args:
        name: The env to remove.
        references: ``module/method vN`` for every version that records
            *name*, read by the caller from the committed version lists.
        read_error: The caller's error when a version list could not be
            read (it names the file), or ``None``.
        ask: Asks the question and returns True to delete. The CLI's asks
            through :mod:`wfc.confirm` and prints why it did not go ahead
            (a no, or no terminal and no ``--yes``). ``None`` asks nothing.

    Returns:
        0 when the env was deleted; 1 when no project is found, the manifest
        is unreadable, no env has that name, a version records it, a version
        list is unreadable, *ask* answers no, or git refuses the commit.
    """
    from .. import environments as envs_mod

    try:
        project_dir = get_project_root()
    except RuntimeError as exc:
        print(f"ERROR: No wfc project found: {exc}", file=sys.stderr)
        return 1

    try:
        record = envs_mod.get(name, project_dir)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if record is None:
        print(f"ERROR: env {name!r} not found in .wfc/envs.json", file=sys.stderr)
        return 1

    if read_error is not None:
        print(f"ERROR: env {name!r} was not deleted: the method versions that "
              f"record it cannot be read.\n{read_error}", file=sys.stderr)
        return 1
    if references:
        lines = "\n".join(f"  - {ref}" for ref in references)
        print(f"ERROR: env {name!r} was not deleted: {len(references)} method "
              f"version(s) record it and would no longer run:\n{lines}\n"
              f"Re-register those methods with another env, or keep it.",
              file=sys.stderr)
        return 1

    if ask is not None and not ask(f"Delete env {name!r}?"):
        return 1

    try:
        sha = _remove_env(name, project_dir)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    captures = f"{layout.STATE_DIR_NAME}/{layout.CAPTURES_DIR_NAME}/{name}/"
    print(f"Deleted env {name!r} from {layout.STATE_DIR_NAME}/"
          f"{layout.ENV_MANIFEST_FILENAME} and {captures}. "
          f"Registry images were NOT removed.")
    if sha is not None:
        print(f"  git: committed as {sha[:12]}")
    return 0


@task(purpose="Remove an env's record and its captures folder and commit both "
              "in one commit; a failed manifest write (the record deletion) "
              "or a refused commit puts both back",
      inputs="an env name, the project root",
      outputs="the commit's SHA, or None outside a git repository")
def _remove_env(name: str, project_dir: Path) -> str | None:
    """Remove *name*'s record and ``.wfc/captures/<name>/``, then commit both.

    The folder is moved aside first and the manifest's bytes kept, so when
    the record deletion fails to write the manifest or git refuses the
    commit (a hook, a timeout) both are put back and the tree is as it was.
    Outside a git repository nothing is committed.

    Args:
        name: The env to remove (its record exists).
        project_dir: The project root.

    Returns:
        The commit's SHA, or ``None`` when nothing was committed.

    Raises:
        RuntimeError: The manifest write failed or git refused the commit;
            envs.json and the captures folder are restored, nothing removed.
    """
    import shutil
    import tempfile

    from .. import environments as envs_mod
    from ..version import commit_paths

    manifest_path = layout.env_manifest_path(project_dir)
    prior_manifest = manifest_path.read_bytes()
    captures = layout.env_captures_dir(project_dir, name)
    aside: Path | None = None
    if captures.exists():
        # Aside in a sibling of the folder: a rename on the same drive, never
        # staged (the commit names only the record and the folder).
        aside = Path(tempfile.mkdtemp(prefix=".delete-env-",
                                      dir=captures.parent)) / name
        shutil.move(str(captures), str(aside))
    try:
        envs_mod.delete(name, project_dir)
        sha = commit_paths(project_dir, [manifest_path, captures],
                           f"Delete env {name}", require_repo=False)
    except (RuntimeError, OSError, ValueError) as exc:
        manifest_path.write_bytes(prior_manifest)
        if aside is not None:
            shutil.move(str(aside), str(captures))
            shutil.rmtree(aside.parent, ignore_errors=True)
        raise RuntimeError(
            f"{exc}\nEnv {name!r} was not deleted: {layout.STATE_DIR_NAME}/"
            f"{layout.ENV_MANIFEST_FILENAME} and its captures are as they were."
        ) from exc
    if aside is not None:
        shutil.rmtree(aside.parent, ignore_errors=True)
    return sha


# =============================================================================
# register-env
# =============================================================================


def register_env(
    name: str,
    *,
    spec: str | None = None,
    backend: str | None = None,
    from_path: str | None = None,
    image: str | None = None,
    base_image: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    interpreter_path: str | None = None,
    python_path: str | None = None,
    docker_gate: Callable[[], str | None],
    dependants: Sequence[str] = (),
    groups: Sequence[str] = (),
    extras: Sequence[str] = (),
    recording_versions: Sequence[tuple[str, str]] = (),
    recording_read_error: str | None = None,
    no_push: bool = False,
    verbose: bool = False,
) -> int:
    """Build a container image for an env and register it in ``.wfc/envs.json``.

    Implements ``wfc register-env <name> [<spec>] [--backend X] [--from PATH]``.

    Three input modes are accepted:

    1. **Positional typed-spec** (``wfc register-env my conda:cell_pose`` /
       ``wfc register-env my pixi:wcia:hello``). The spec re-uses the
       vocabulary already parsed by ``method.yaml``'s ``env:`` field.
       The verb resolves the live env (a pixi env's interpreter via
       :func:`wfc.environments.host.resolve_python_for_env`, a conda env's
       prefix via :func:`wfc.environments.host.resolve_conda_env_dir`),
       captures the package list (conda explicit-list / full pixi.lock +
       pip freeze), and stages it into the build context.
       :func:`wfc.environments.register` then stores a content-addressed md5
       of the staged source blob as :attr:`EnvRecord.source_fingerprint` so
       a reviewer can inspect exactly what went into the image.

    2. **File mode** (``--from <path> --backend X``). Copies the file
       into the build context under the generator's expected filename
       (``explicit-list.txt`` for conda, ``pixi.lock`` for pixi). For
       pixi, an adjacent ``pixi.toml`` next to the lock file is also
       copied when present. ``--backend`` is required in this mode (no
       extension sniffing — keeps the contract simple). The file may be an
       env's own ``packages.lock``: its pip section is staged as the pip
       freeze, so the image installs the pip set too; a plain list or lock
       stages an empty pip freeze.
       :attr:`EnvRecord.source_fingerprint` is recorded here too (from the
       staged lock / explicit-list and the pip freeze), so the package
       contents are inspectable via ``GET .../packages``.
       For ``--backend uv``, ``--from`` names a uv project directory or its
       ``uv.lock``: :func:`wfc.environments.uv.capture_project` checks the
       project and exports its requirements, with ``--group``/``--extra``
       passed through.

    3. **BYO image mode** (``--backend byo --image docker://...``). No
       Dockerfile is generated; the upstream image is digest-resolved and
       recorded as-is.

    For pixi/conda, a typed spec or ``--from`` is required, and for uv
    ``--from``; ``--backend pixi|conda|uv`` alone is refused. The spec
    ``uv:<project folder>`` means ``--from <folder> --backend uv``.

    Past the argument checks and ``--dry-run`` this is a printer over
    :func:`wfc.environments.register_env.run_register_env`, the core the
    canvas calls too: the core returns a result and this prints it, as
    the verb always printed. A second build of the same env name while
    one runs (from any surface) is refused, naming the running build.

    Capturing from a live env records the env's current state, including
    any ad-hoc ``pip install`` mutations on top of the conda/pixi env.
    Inspect the captured package list (md5 = ``source_fingerprint``) in
    ``.wfc/captures/<name>/<env_fingerprint>/packages.lock`` before relying
    on the image for downstream runs.

    Args:
        name: The env name to register.
        spec: The positional typed spec (``conda:<env>``,
            ``pixi:<proj>:<env>``, ``pixi:<name>``), or ``None``.
        backend: ``--backend``: ``pixi``, ``conda`` or ``byo``.
        from_path: ``--from``: the lock or explicit-list file for file mode.
        image: ``--image``: the upstream image for byo mode.
        base_image: ``--base-image``: overrides the generator's base image.
        force: ``--force``: replace an existing record.
        dry_run: ``--dry-run``: render the Dockerfile and stop.
        interpreter_path: ``--interpreter``: the recorded interpreter.
        python_path: ``--python``: the legacy spelling of ``--interpreter``.
        docker_gate: The Docker readiness probe, passed in by the caller
            (this package never imports Execution). It returns the message to
            print when Docker cannot build, or ``None`` when it can.
        dependants: ``module/method`` for every method whose newest version
            records this env, read by the caller from the registry (this
            package never imports Registration). After a successful build
            they are listed with the instruction to register them again:
            a method version records the env's image as it was when the
            version was registered, so rebuilding the env changes no
            version and no method runs the new image until it is
            registered again. An empty sequence prints nothing.
        groups: ``--group``: a uv project's dependency groups (uv only).
        extras: ``--extra``: a uv project's extras (uv only).
        recording_versions: ``(module/method vN, env_fingerprint)`` for
            every method version that records the env, read by the caller
            from the committed version lists. When the built image's
            captures folder is already there with another interpreter, a
            version recording that image refuses the registration (exit 1,
            naming the versions and the new-env-name route); with none,
            only ``image.json``'s interpreter is rewritten.
        recording_read_error: The caller's error when a version list could
            not be read; such an interpreter change is then refused.
        verbose: ``--verbose``: print the build's whole output as it
            arrives (the spinner is off); the still-running lines name
            the build's current step either way.
        no_push: ``--no-push``: keep the image on this machine even when
            the project has a registry base. Without it, and with a base
            set, the image is pushed before the register commit and a
            failed push records nothing (exit 1, naming the registry and
            ``--no-push``). The output says where the image went.

    The checks run cheapest first, so each refusal the user can fix on the
    command line is reported even on a host with no Docker: the argument
    checks, then (after ``--dry-run``'s early return, which never touches
    Docker) the existing-name refusal, then ``docker_gate``, then staging
    and the build. A uv project is staged before ``docker_gate``: its
    staging runs only on the host (the lock checks and ``uv export``), so
    its refusals come before any Docker work.

    Past ``--dry-run``'s return (which opens no log) the registration is
    reported by :func:`wfc.environments.progress.registration_log`: each
    phase (the capture and each host call it makes, the staging, the build,
    off linux-64 the solve build before it, the resolve, the record,
    the push, the commit) prints a start and an end line with its time on
    stderr, a heartbeat names a long phase off a terminal, and the lines,
    the commands wfc ran and the build's full output go to
    ``.wfc/logs/register-env/<name>-<UTC time>.log``. The log's path is
    printed at the end and added to every error. Ctrl-C during the capture
    (whose command gets the same Ctrl-C) or during a build (the solve build
    or the image build, which :func:`wfc.environments.docker.build` ends)
    ends the verb with one plain line naming the log, exit 130, nothing
    recorded and no captures written. Ctrl-C anywhere else ends as any
    interrupt does.

    Returns:
        0 on success (the image reference is printed); 1 on any refusal;
        130 when Ctrl-C stopped the capture or a build.
    """
    try:
        project_dir = get_project_root()
    except RuntimeError as exc:
        print(f"ERROR: No wfc project found: {exc}", file=sys.stderr)
        return 1

    if dry_run:
        return _register_env_dry_run_verb(
            name, spec=spec, backend=backend, from_path=from_path, image=image,
            base_image=base_image, interpreter_path=interpreter_path,
            python_path=python_path, groups=groups, extras=extras,
            project_dir=project_dir)

    from .register_env import RegisterEnvRequest, run_register_env

    result = run_register_env(
        RegisterEnvRequest(
            name=name, spec=spec, backend=backend, from_path=from_path,
            image=image, base_image=base_image, force=force,
            interpreter_path=interpreter_path, python_path=python_path,
            groups=tuple(groups), extras=tuple(extras), no_push=no_push),
        project_dir=project_dir,
        docker_gate=docker_gate,
        dependants=dependants,
        recording_versions=recording_versions,
        recording_read_error=recording_read_error,
        verbose=verbose,
    )
    return print_register_env_result(result)


def print_register_env_result(result) -> int:
    """Print a registration's result as ``wfc register-env`` prints it.

    A refusal is its message on stderr, then the log's path on a line of its
    own; a stop is one line naming the log; a registration prints its image
    reference on stdout, the methods to register again, then the log's path.

    Args:
        result: The :class:`wfc.environments.register_env.RegisterEnvResult`.

    Returns:
        The verb's exit code: 0, 1, or 130 for a stopped build.
    """
    from .register_env import STOPPED

    if result.refusal == STOPPED:
        print(f"{result.message}{_log_suffix(result.log_path, inline=True)}",
              file=sys.stderr)
    elif result.refusal is not None:
        print(f"{result.message}{_log_suffix(result.log_path)}", file=sys.stderr)
    else:
        print(result.container)
        if result.dependants:
            _print_dependants(result.name, result.dependants)
        if result.log_path is not None:
            print(f"Log: {result.log_path}", file=sys.stderr)
    return result.exit_code


def _register_env_dry_run_verb(name: str, *, spec, backend, from_path, image,
                               base_image, interpreter_path, python_path,
                               groups, extras, project_dir: Path) -> int:
    """``--dry-run``: the argument checks, then the Dockerfile only.

    Nothing is staged and Docker is not asked; the ``--from`` file is read
    as the registration reads it, so the recipe rendered is the one the
    registration would build.

    Returns:
        The verb's exit code.
    """
    try:
        spec, backend, from_path = expand_uv_spec(spec, backend, from_path)
        resolved_backend, _live, _interpreter = check_register_args(
            spec=spec, backend=backend, from_path=from_path, dry_run=True,
            interpreter_path=interpreter_path, python_path=python_path,
            groups=groups, extras=extras)
    except RegisterRefused as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    from .uv import UV_BACKEND as _UV_BACKEND

    dry_source: dict = {}
    try:
        if resolved_backend == _UV_BACKEND:
            # The uv recipe's base is the project's Python minor, which
            # the host-only checks and export read; nothing is staged.
            if from_path is None:  # check_register_args requires it
                raise RegisterRefused("--backend uv requires --from <project dir>")
            dry_source = stage_uv_project(Path(from_path).resolve(),
                                          groups, extras)
        elif (from_path is not None
              and resolved_backend in ("conda", "pixi")
              and Path(from_path).resolve().is_file()):
            # An env's own packages.lock carries a pip set after the
            # pip-freeze delimiter: split as the registration splits it,
            # so the recipe's pip layer shows. A path that is not a file
            # renders with no pip layer, as before; the registration
            # itself refuses it.
            dry_source = stage_from_path(
                backend=resolved_backend,
                from_path=Path(from_path).resolve(),
            )
    except (RegisterRefused, ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return _register_env_dry_run(
        name=name,
        backend=resolved_backend,
        base_image=base_image,
        image=image,
        project_dir=project_dir,
        source=dry_source,
    )


def _print_dependants(name: str, dependants: Sequence[str]) -> None:
    """Print the methods whose newest version uses a rebuilt env.

    Args:
        name: The env that was built.
        dependants: ``module/method`` references, in the order to print.
    """
    print(f"{len(dependants)} method(s) run env {name!r} in their newest "
          f"version, which records the env's image from before this build:")
    for ref in dependants:
        print(f"  - {ref}")
    print("  They keep running that image until registered again. Register "
          "them again with `wfc register-method` to run the rebuilt env.")


def _log_suffix(log_path: Path | None, *, inline: bool = False) -> str:
    """Render where a registration's log is, to end an error with.

    Args:
        log_path: The log, or ``None`` when it could not be created.
        inline: Put it on the same line (the Ctrl-C line) rather than its own.

    Returns:
        ``"Log: <path>"`` on a line of its own (or `` (log: <path>)``
        inline), or ``""``.
    """
    if log_path is None:
        return ""
    return f" (log: {log_path})" if inline else f"\nLog: {log_path}"


def _register_env_dry_run(
    *,
    name: str,
    backend: str,
    base_image: str | None,
    image: str | None,
    project_dir: Path,
    source: dict | None = None,
) -> int:
    """``wfc register-env <name> --from <path> --backend X --dry-run``.

    Render the Dockerfile and exit before any docker subprocess fires.
    Manifest is NOT mutated, and nothing is staged — the generators are
    pure string functions; the list or lock is copied nowhere, since only
    docker reads it, at build time. The pip layer follows the source's pip freeze, as the
    registration's does: an env's own ``packages.lock`` renders one for its
    pip set, a plain list or lock none.

    Args:
        name: The env name.
        backend: A backend the table names.
        base_image: The base-image override, or ``None``.
        image: The upstream image, for byo.
        project_dir: The wfc project root.
        source: The source payload, read but not staged: the pip freeze
            (a pixi or conda ``--from`` file split by
            :func:`stage_from_path`) and the backend row's generator
            arguments (a uv project's Python minor); empty for byo.

    Returns:
        0 when the Dockerfile was written (its path is printed) or byo has
        none; 1 when the generator refuses.
    """
    from . import dockerfiles as df_pkg

    gen_kwargs: dict = {"env_name": name}
    if base_image is not None:
        gen_kwargs["base_image"] = base_image

    from .backends import BACKENDS, STAGED_PIP_FREEZE

    row = BACKENDS.get(backend)
    if row is not None and row.builds_image:
        # The pip set the registration would stage: an env's own
        # packages.lock carries one; a plain list or lock, none.
        gen_kwargs["pip_freeze_content"] = (source or {}).get(
            STAGED_PIP_FREEZE.source_key, "")
        if row.generator_args is not None:
            gen_kwargs.update(row.generator_args(source or {}))
    elif row is not None:
        gen_kwargs["image"] = image

    try:
        dockerfile = df_pkg.generate_for_backend(backend, **gen_kwargs)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if dockerfile is None:
        # BYO: no Dockerfile to write. Notice + exit 0 under --dry-run.
        print(
            f"No Dockerfile for BYO env {name!r} — the upstream "
            f"image is used as-is; digest resolution runs without "
            f"--dry-run."
        )
        return 0

    build_dir = layout.env_build_dir(project_dir, name)
    build_dir.mkdir(parents=True, exist_ok=True)
    dockerfile_path = build_dir / "Dockerfile"
    dockerfile_path.write_text(dockerfile, encoding="utf-8")
    print(str(dockerfile_path.resolve()))
    return 0
