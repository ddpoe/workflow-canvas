"""Container-runtime argv builders.

This module is the single boundary where ``--user`` + bind-mount + GPU-flag
discipline is encoded for both local Docker (a fresh container per
``wfc run-step``) and cluster-side Apptainer. Cluster Apptainer dispatch
is not supported, so no caller invokes the Apptainer builder; it carries
full unit-test coverage.

Both functions are **pure**: they return ``list[str]`` argv arrays and
never call ``subprocess.run``, ``os.getuid()``, or touch the filesystem.
UID/GID for the Docker helper are explicit kwargs so the caller (typically
``wfc.execution.dispatch``) handles the platform gate (``os.getuid()`` does not
exist on Windows; Docker Desktop ignores ``--user`` on Windows/macOS).

Bind-mount layout is fixed and the same for Docker and Apptainer:

  - ``<project_root>:/work`` -- the wfc project tree, including ``.wfc/``:
    the method's registered snapshot under
    ``.wfc/registry/methods/<module>/<name>/`` and the run directory under
    ``.wfc/runs/``, so both are reachable inside the container.
  - ``<dvc_cache_dir>:/dvc-cache`` -- the DVC content-addressed cache, so
    input paths that point into the cache resolve inside the container.

A step's container gets nothing else. A dev-loop session may add its own
folders (a method folder, a notebook folder) as extra rows of the same
mount table, never as a bind of its own. The container sees a minimal,
well-defined view of the host filesystem.

GPU plumbing:

  - Docker: ``--gpus all`` (requires nvidia-container-runtime on the host;
    wfc does no pre-flight check -- Docker's own error message propagates
    verbatim).
  - Apptainer: ``--nv`` (the equivalent NVIDIA passthrough flag).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from axiom_annotations import task

from .. import layout


def strip_docker_scheme(ref: str) -> str:
    """Return *ref* without its ``docker://`` scheme.

    The byo registration strips a user-supplied reference through here
    before probing or pulling it. :func:`build_apptainer_command` re-adds
    the scheme, which Apptainer needs. A ``docker run`` caller takes
    :func:`daemon_ref` instead, which also names a local env by its image
    ID. A ref without the scheme comes back unchanged.

    Args:
        ref: An image reference, with or without ``docker://``.

    Returns:
        The reference without the scheme.
    """
    return ref.removeprefix("docker://")


#: Repository prefix of every env image wfc builds locally (pixi, conda)
#: and of the demo's locally built byo image.
_LOCAL_REPOSITORY_PREFIX = "local/"


def daemon_ref(record_container: str) -> str:
    """Return the image reference to hand Docker for a recorded env.

    A record's container is ``docker://<host>/<path>@sha256:<hex>``. For a
    registry image that ``@sha256:`` is the registry digest, and the bare
    ``<host>/<path>@sha256:<hex>`` runs on every image store. A locally
    built env is recorded as ``docker://local/<name>@sha256:<hex>`` with
    its image ID in the digest slot; only the containerd store resolves
    that, and the classic store pulls ``local/<name>`` instead. So a
    ``local/`` record is handed over as its bare image ID,
    ``sha256:<hex>``, which both stores run and neither pulls.

    The run-time rule (:mod:`wfc.environments.runnable`) hands Docker what
    this returns when the daemon holds the image, and a pulled image's
    registry ref otherwise; no caller parses ``local/`` itself.

    Args:
        record_container: The record's container ref, with or without the
            ``docker://`` scheme.

    Returns:
        ``sha256:<hex>`` for a ``local/`` image, otherwise the reference
        without its scheme.
    """
    bare = strip_docker_scheme(record_container)
    if bare.startswith(_LOCAL_REPOSITORY_PREFIX) and "@" in bare:
        return bare.rsplit("@", 1)[1]
    return bare


#: Whether each backend's argv builder may bind a mount read-only. A
#: backend that declares False gets the run's code copy bound read-write,
#: and dispatch re-checks the copy after the run instead.
READ_ONLY_BINDS: dict[str, bool] = {"docker": True, "apptainer": True}


def accepts_read_only_binds(backend: str) -> bool:
    """Return whether *backend*'s argv builder binds a read-only row as such.

    Args:
        backend: ``"docker"`` or ``"apptainer"``.

    Returns:
        The backend's declaration; ``False`` for a backend with none.
    """
    return READ_ONLY_BINDS.get(backend, False)


def _rendered_mounts(backend: str, project_root: str | Path,
                     dvc_cache_dir: str | Path,
                     code_copy: str | Path | None,
                     extra_mounts: Sequence[layout.Mount] = ()
                     ) -> tuple[layout.Mount, ...]:
    """Layout's mount table as *backend* binds it.

    A backend that accepts read-only binds renders the table as it is; one
    that does not binds every row read-write.

    Args:
        backend: The backend whose declaration applies.
        project_root: The project root.
        dvc_cache_dir: The DVC cache directory.
        code_copy: The run's extracted code copy, or ``None``.
        extra_mounts: A session's extra rows (Layout's ``extra``), bound
            after the table's own; empty for a step.

    Returns:
        The rows to render, in bind order.
    """
    table = layout.mount_table(project_root, dvc_cache_dir, code_copy=code_copy,
                               extra=extra_mounts)
    if accepts_read_only_binds(backend):
        return table
    return tuple(replace(m, read_only=False) for m in table)


def docker_bind_flags(mounts: Sequence[layout.Mount]) -> list[str]:
    """Render mount-table rows as ``docker run``'s bind flags.

    One ``-v <host>:<container>[:ro]`` per row, in table order, with
    ``-w /work`` right after the project row. :func:`build_docker_command`
    and the launch's bind check (:mod:`wfc.environments.bind_check`) both
    render their binds here, so the check binds exactly what a step does.

    Args:
        mounts: The rows to bind, as :func:`_rendered_mounts` returns them.

    Returns:
        The flags, in a fresh list.
    """
    flags: list[str] = []
    for mount in mounts:
        flags.extend(["-v", layout.bind_spec(mount)])
        if mount.container == layout.CONTAINER_WORKDIR:
            flags.extend(["-w", layout.CONTAINER_WORKDIR])
    return flags


#: The flag :func:`build_docker_command` names each container label with.
_LABEL_FLAG = "--label"


@task(purpose="Assemble the docker run argv — --pull never, image ref, project + "
              "DVC-cache bind mounts, the run's code copy bound read-only when "
              "Docker declares read-only binds, a session's extra rows of the "
              "same mount table, the labels given (whose the container is), "
              "--user uid:gid, optional --gpus")
def build_docker_command(
    image_ref: str,
    project_root: str | Path,
    dvc_cache_dir: str | Path,
    inner_argv: Sequence[str],
    *,
    uid: int,
    gid: int,
    gpus: bool = False,
    code_copy: str | Path | None = None,
    labels: Mapping[str, str] | None = None,
    extra_mounts: Sequence[layout.Mount] = (),
) -> list[str]:
    """Assemble the ``docker run --rm --user <uid>:<gid> ...`` argv.

    The argv shape is verbatim::

        docker run --rm --pull never [--label <name>=<value> ...]
                   --user <uid>:<gid>
                   -v <project_root>:/work -w /work
                   -v <dvc_cache_dir>:/dvc-cache
                   [--gpus all]
                   <image_ref>
                   <inner_argv...>

    Args:
        image_ref: The ref the run-time rule returned
            (:func:`wfc.environments.runnable.ensure_version_runnable`, or
            :func:`~wfc.environments.runnable.version_run_ref` at dispatch):
            ``sha256:<hex>`` for a local env the daemon holds, or a
            registry image's ``ghcr.io/dante/image-io@sha256:<hex>``. No
            scheme prefix. ``--pull never`` keeps Docker from fetching it.
        project_root: Absolute host path to the wfc project. Mounted at
            ``/work`` inside the container; ``-w /work`` makes the project
            root the container's cwd.
        dvc_cache_dir: Absolute host path to the project's DVC cache
            (typically ``<project_root>/.dvc/cache``). Mounted at
            ``/dvc-cache`` so input paths that point into the cache resolve
            inside the container.
        inner_argv: The command line that runs *inside* the container.
            For a method run it is ``[<env interpreter>, <script path>]``:
            the script runs directly under the env's own interpreter, with
            no wfc inside the image. The dev-loop commands (shell, exec,
            jupyter) pass their own command. Appended verbatim after the
            image ref.
        uid: Host UID to run the container process as. Caller passes
            ``os.getuid()`` on Linux; on Windows/macOS the value is
            ignored by Docker Desktop but must still be supplied (caller
            uses ``getattr(os, 'getuid', lambda: 0)()``).
        gid: Host GID, supplied the same way as ``uid``.
        gpus: When true, inject ``--gpus all`` before the image ref so
            CUDA/PyTorch methods get host GPU access. No pre-flight check
            -- if the host lacks ``nvidia-container-runtime``, Docker's
            own error propagates verbatim.
        code_copy: The run's extracted code copy under the project root;
            bound last, at its own ``/work`` path, read-only when Docker
            declares read-only binds (:data:`READ_ONLY_BINDS`). ``None``
            binds no copy.
        labels: The container's labels (``{name: value}``, from
            :func:`wfc.environments.containers.container_labels`), one
            ``--label name=value`` each, in the order given; ``None`` gives
            none. They say whose the container is, so a stop finds it.
        extra_mounts: A dev-loop session's extra rows (its method folder,
            its notebook folder), rows of Layout's mount table bound after
            the others, one ``-v`` each; empty for a step, whose argv is then
            exactly the shape above.

    Returns:
        argv list ready to pass to :func:`wfc.execution.dispatch._run_method_subprocess`.
    """
    # Binds render from Layout's mount table — the same rows translation
    # uses — with the workdir set on the project mount.
    # --pull never: Docker runs only an image the daemon already holds, so
    # nothing reaches a run without the pre-flight's fingerprint check.
    cmd: list[str] = ["docker", "run", "--rm", "--pull", "never"]
    for name, value in (labels or {}).items():
        cmd.extend([_LABEL_FLAG, f"{name}={value}"])
    cmd.extend(["--user", f"{uid}:{gid}"])
    cmd.extend(docker_bind_flags(
        _rendered_mounts("docker", project_root, dvc_cache_dir, code_copy,
                         extra_mounts)))
    if gpus:
        cmd.extend(["--gpus", "all"])
    cmd.append(image_ref)
    cmd.extend(list(inner_argv))
    return cmd


def without_labels(argv: Sequence[str]) -> list[str]:
    """Return a ``docker run`` argv with its ``--label <name>=<value>`` pairs removed.

    :func:`build_docker_command` adds a container's labels to the argv
    dispatch launches, but labels reach neither the invocation record nor
    a bundle's ``command.sh``: they say whose a container is, not what the
    step ran. So the launched argv, labels removed, is the argv rendered
    back from the record. Only the label pairs go; every other flag stays,
    in order.

    Args:
        argv: A ``docker run`` argv, as :func:`build_docker_command` built it.

    Returns:
        The argv without its label flags, in a fresh list.
    """
    stripped: list[str] = []
    rest = iter(argv)
    for item in rest:
        if item == _LABEL_FLAG:
            next(rest, None)
            continue
        stripped.append(item)
    return stripped


@task(purpose="Assemble the apptainer exec argv for the cluster path — docker:// "
              "image, binds, env")
def build_apptainer_command(
    image_ref: str,
    project_root: str | Path,
    dvc_cache_dir: str | Path,
    inner_argv: Sequence[str],
    *,
    gpus: bool = False,
    code_copy: str | Path | None = None,
    extra_mounts: Sequence[layout.Mount] = (),
) -> list[str]:
    """Assemble the ``apptainer exec --bind ... docker://<ref> ...`` argv.

    Argv builder for cluster dispatch, covered by unit tests. No caller
    invokes this function: ``wfc.execution.dispatch`` rejects
    ``executor=slurm`` with an explicit "cluster Apptainer dispatch
    (executor=slurm) is not supported" error.

    Note the absence of ``--user``: Apptainer relies on user-namespaces
    to run as the invoking user automatically, so the docker-style UID/GID
    flag has no equivalent. GPU passthrough uses ``--nv`` rather than
    Docker's ``--gpus all``.

    Args:
        image_ref: Digest-pinned image reference. The helper prefixes
            with ``docker://`` automatically because Apptainer pulls from
            OCI registries via that URI scheme; the caller supplies the
            bare ref as stored in the manifest.
        project_root: Absolute host path; bound at ``/work``.
        dvc_cache_dir: Absolute host path; bound at ``/dvc-cache``.
        inner_argv: Inner command line, appended verbatim after the
            image URI.
        gpus: When true, inject ``--nv`` (Apptainer's NVIDIA passthrough).
        code_copy: The run's extracted code copy, bound last at its own
            ``/work`` path, read-only when Apptainer declares read-only
            binds; ``None`` binds no copy.
        extra_mounts: Extra rows of Layout's mount table, bound after the
            others, one ``--bind`` each; empty by default.

    Returns:
        argv list. **Not invoked by any caller.**
    """
    cmd: list[str] = ["apptainer", "exec"]
    for mount in _rendered_mounts("apptainer", project_root, dvc_cache_dir, code_copy,
                                  extra_mounts):
        cmd.extend(["--bind", layout.bind_spec(mount)])
    cmd.extend(["--pwd", layout.CONTAINER_WORKDIR])
    if gpus:
        cmd.append("--nv")
    cmd.append(f"docker://{image_ref}")
    cmd.extend(list(inner_argv))
    return cmd
