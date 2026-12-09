"""Interactive dev-loop commands for container envs.

Three convenience verbs (``wfc jupyter``, ``wfc shell``, ``wfc exec``) launch
an ephemeral container of the env's digest-pinned image with the same
bind-mount layout ``wfc run-step`` uses. This gives method developers
production-parity at dev time without forcing them to hand-type the full
``docker run`` invocation.

Every entry point is one ``docker run`` invocation that exits with the
container's exit code. No session bookkeeping, no pip-freeze diff, no
wrapper script. The ephemeral discipline -- "the container is spawned
fresh per invocation; in-session changes (including pip install) do not
persist into pipeline runs" -- is communicated through CLI ``--help``
text, not enforced at runtime. Before it launches, ``wfc jupyter`` writes
the session's starter notebook into the notebook folder, or refreshes the
one the same combination made (``starter_notebook``).

``wfc shell`` and ``wfc exec`` hand the container the terminal. ``wfc
jupyter`` does not: it gives JupyterLab a token it makes per launch,
publishes the port on this computer only (``127.0.0.1``), keeps
JupyterLab's output (shown only with ``verbose``), waits until JupyterLab
answers on the host port, then opens the browser on its one link and
prints the banner. Ctrl+C stops the session; the container is stopped by
its session labels if it does not end by itself.

Every session container carries the session labels
(:func:`wfc.environments.containers.session_labels`): the verb, this wfc
process as its owner (pid and creation time, :func:`_session_owner`), the
env and, for ``jupyter``, the notebook's file name. They are how
:mod:`wfc.environments.sessions` lists the project's sessions and tells a
connected one from a disconnected one.

Engine selection: project-level ``[executor] type`` in
``.wfc/wf-canvas.toml`` (default ``local``). ``slurm`` triggers a clean
"cluster Apptainer dispatch (executor=slurm) is not supported" error: the
dev loop does not run under cluster Apptainer.
"""

from __future__ import annotations

import collections
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Mapping, Sequence
from pathlib import Path

from .. import layout
from ..contracts import WFC_READER_TOKEN
from .starter_notebook import StarterNotebook, StarterNotebookError, write_starter_notebook

#: The variable JupyterLab reads its token from (jupyter_server 1 and 2 alike).
JUPYTER_TOKEN_VARIABLE = "JUPYTER_TOKEN"

#: Container variables passed as a bare ``-e NAME``, their value set in the
#: Docker client's environment, so it is in no argv (the process list shows
#: argvs): the session read service's token.
CLIENT_ENVIRONMENT_VARIABLES = frozenset({WFC_READER_TOKEN})

#: The port JupyterLab listens on inside the container.
JUPYTER_CONTAINER_PORT = 8888

#: The address JupyterLab answers, once up, only to a request with its token.
JUPYTER_ANSWER_PATH = "/api/status"

#: Seconds between two asks while JupyterLab does not answer.
JUPYTER_POLL_SECONDS = 0.25

#: Seconds one ask may take, connecting included.
JUPYTER_ASK_SECONDS = 1.0

#: After this many seconds without an answer, one line says wfc is still waiting.
JUPYTER_SLOW_SECONDS = 60

#: How many of JupyterLab's last lines are kept (shown when it stops before it answers).
JUPYTER_LAST_LINES = 20

#: Seconds JupyterLab has to end by itself after Ctrl+C before its container is stopped.
JUPYTER_STOP_GRACE_SECONDS = 10

#: The asks go straight to JupyterLab on this computer, never through a proxy.
_JUPYTER_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# Port that uniFLOW (a Konica Minolta print server) squats on Dante's local
# Windows machine -- it 302-redirects to :8443 and breaks anything that
# auto-picks 8000 as a free port. Hard-skip even if the bind probe says it
# is free, so a different process briefly holding 8000 during ``wfc jupyter``
# can never cause the redirect to land in a notebook URL.
_PORT_HARD_SKIP = {8000}


class _DevLoopError(Exception):
    """Internal error carrying an exit code and a stderr-formatted message.

    Each public entry point catches this and prints the message to stderr,
    then returns ``exit_code``. The CLI dispatch layer surfaces that as
    the process exit code.
    """

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


# ============================================================================
# Internal: env / runtime resolution
# ============================================================================

def _read_project_executor(project_dir: Path) -> str:
    """Read the project-level executor from ``.wfc/wf-canvas.toml``.

    Dev-loop commands have no method context, so executor is read at the
    project level rather than from ``method.yaml``. Only ``"local"`` and
    ``"slurm"`` are meaningful, and ``"slurm"`` triggers the carve-out
    error. Anything else is treated as ``"local"``.

    Returns:
        The executor type string. Defaults to ``"local"`` when the
        config file is missing, the ``[executor]`` section is missing,
        or ``type`` is unset.
    """
    config_path = layout.marker_path(project_dir)
    if not config_path.exists():
        return "local"
    try:
        with open(config_path, "rb") as f:
            parsed = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return "local"
    executor_section = parsed.get("executor", {}) or {}
    return executor_section.get("type", "local") or "local"


def _resolve_env_and_runtime(env_name: str) -> tuple[str, Path, Path]:
    """Resolve the container image ref, project root, and DVC cache dir.

    Centralises the boilerplate every dev-loop entry point shares:
    project-root walk, executor guard, env-manifest lookup, container-ref
    validation, DVC cache resolution.

    Args:
        env_name: Name of the env (key in ``.wfc/envs.json::envs``).

    Returns:
        ``(image_ref, project_root, dvc_cache_dir)`` -- image_ref is the
        ref :func:`~wfc.environments.runnable.ensure_runnable` returns, the
        form ``build_docker_command`` hands Docker; a missing image has been
        pulled by its recorded digest and checked first. Nothing is built.

    Raises:
        _DevLoopError: When the project root is missing, the executor is
            ``slurm``, the env is not registered, the env is not a
            container env (empty ``container`` field), or its missing
            image cannot be pulled and checked.
    """
    # The canonical resolver (imported here so dev-loop stays light at
    # import time): WFC_PROJECT_ROOT validated against the marker, else the
    # upward walk, else its error — converted to this module's exit shape.
    from ..persistence import project_root as _resolve_project_root
    try:
        project_root = _resolve_project_root()
    except RuntimeError as exc:
        raise _DevLoopError(f"ERROR: No wfc project found: {exc}") from exc

    executor = _read_project_executor(project_root)
    if executor == "slurm":
        raise _DevLoopError(
            "ERROR: cluster Apptainer dispatch (executor=slurm) is not "
            "supported, so dev-loop commands (wfc jupyter/shell/exec) "
            "cannot run under it."
        )

    # Lazy import keeps the dev loop cheap to import.
    from . import manifest as envs_mod

    try:
        record = envs_mod.get(env_name, project_root)
    except ValueError as exc:
        raise _DevLoopError(f"ERROR: {exc}") from exc

    if record is None:
        raise _DevLoopError(
            f"ERROR: env {env_name!r} not found in .wfc/envs.json. "
            f"Run `wfc list-envs` to see registered envs."
        )

    container_ref = getattr(record, "container", "") or ""
    if not container_ref:
        raise _DevLoopError(
            f"ERROR: env {env_name!r} has no container image registered. "
            f"Dev-loop commands require a container env."
        )

    # What Docker is handed: the record's image on this machine, else the
    # registry ref it was pulled by once its content checked; otherwise
    # refused naming the commands that recreate it. Nothing is built.
    from .runnable import ensure_runnable
    try:
        container_ref = ensure_runnable(env_name, record, project_root)
    except RuntimeError as exc:  # a refusal
        raise _DevLoopError(f"ERROR: {exc}") from exc

    dvc_cache_dir = layout.dvc_cache_dir(project_root)
    return container_ref, project_root, dvc_cache_dir


# ============================================================================
# Port autopick (jupyter only)
# ============================================================================

def _autopick_port(start_port: int = 8888, max_port: int = 8999) -> int:
    """Return the first free TCP port in ``[start_port, max_port]``.

    Walks upward through the range, attempting a ``bind`` on
    ``127.0.0.1:<port>``. Returns the first port that binds cleanly.
    **Hard-skips port 8000 unconditionally** even when ``bind`` reports
    it as free -- on Dante's machine uniFLOW (momsmartclnt.exe) owns 8000
    and 302-redirects to :8443, which would corrupt any Jupyter URL the
    user opened.

    Args:
        start_port: Inclusive lower bound (default 8888).
        max_port: Inclusive upper bound (default 8999).

    Returns:
        A port number in ``[start_port, max_port]`` that is currently
        free and not on the hard-skip list.

    Raises:
        _DevLoopError: When every port in the range is occupied (or on
            the skip list).
    """
    for port in range(start_port, max_port + 1):
        if port in _PORT_HARD_SKIP:
            continue
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            continue
        finally:
            sock.close()
        return port
    raise _DevLoopError(
        f"ERROR: no free port in range {start_port}-{max_port} "
        f"for Jupyter Lab (port 8000 is always skipped). "
        f"Pass --port to override."
    )


# ============================================================================
# Docker argv splicing
# ============================================================================

def _splice_run_flags(argv: list[str], extra_flags: Sequence[str]) -> list[str]:
    """Inject ``extra_flags`` into a ``docker run ...`` argv after ``--rm``.

    ``build_docker_command`` returns argv shaped::

        ["docker", "run", "--rm", "--user", "...", ...mounts..., <image>, ...inner]

    Dev-loop commands need to add per-subcommand flags (``-it``, ``-i``,
    ``-p host:container``) *between* ``--rm`` and the image ref so they
    apply to the container and not to the inner command. We splice right
    after ``--rm`` (index 3) to keep this position stable regardless of
    future mount additions.

    Args:
        argv: Output of ``build_docker_command``.
        extra_flags: Flags to inject (e.g. ``["-it"]`` or
            ``["-it", "-p", "9999:8888"]``).

    Returns:
        New argv list with ``extra_flags`` spliced in.
    """
    if len(argv) < 3 or argv[:3] != ["docker", "run", "--rm"]:
        # Defensive: if the helper's output shape ever changes, fail
        # loudly rather than silently misplacing the flags.
        raise _DevLoopError(
            "ERROR: unexpected docker argv shape from "
            "wfc.environments.argv.build_docker_command; "
            "expected ['docker', 'run', '--rm', ...]"
        )
    return argv[:3] + list(extra_flags) + argv[3:]


def _session_owner() -> str:
    """This wfc process as a session's owner label names it.

    The process id and its creation time, read the way
    :mod:`wfc.environments.build_clients` reads a process (psutil's
    ``create_time``), in the creator label's form.

    Returns:
        ``<pid>:<creation time>``, or ``""`` when the creation time cannot
        be read (a session whose owner cannot be read counts as connected).
    """
    import psutil

    from .containers import creator_label

    pid = os.getpid()
    try:
        created = psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        return ""
    return creator_label(pid, created)


def _session_labels(project_root: Path, verb: str, env_name: str,
                    notebook: str | None = None) -> dict[str, str]:
    """The labels a session's container carries, this process as its owner.

    Args:
        project_root: The project root.
        verb: ``jupyter``, ``shell`` or ``exec``.
        env_name: The env's name.
        notebook: The notebook file's name (``jupyter``), or ``None``.

    Returns:
        :func:`wfc.environments.containers.session_labels`' set.
    """
    from .containers import session_labels

    return session_labels(project_root, verb=verb, owner=_session_owner(),
                          env=env_name, notebook=notebook)


def _build_docker_argv(
    image_ref: str,
    project_root: Path,
    dvc_cache_dir: Path,
    inner_argv: Sequence[str],
    extra_flags: Sequence[str],
    variables: Mapping[str, str] | None = None,
    extra_mounts: Sequence[layout.Mount] = (),
    *,
    labels: Mapping[str, str],
) -> list[str]:
    """Compose the full ``docker run ...`` argv for a dev-loop command.

    Reuses :func:`wfc.environments.argv.build_docker_command` for the base
    shape (so ``--user``, bind-mounts, and ``-w /work`` stay in sync with
    ``wfc run-step``), then splices ``extra_flags`` and one ``-e NAME=VALUE``
    per container variable into the per-subcommand position; a name in
    :data:`CLIENT_ENVIRONMENT_VARIABLES` gets a bare ``-e NAME`` instead, its
    value going in the client's environment (:func:`_client_environment`).
    A session's
    extra rows are bound by the builder, after the base rows; the dev loop
    adds no ``-v`` of its own. UID/GID use
    the same ``getattr(os, 'getuid', lambda: 0)()`` pattern as
    :mod:`wfc.execution.dispatch` so Windows/macOS callers don't crash.
    The container carries *labels*: the project label and the session
    labels (:func:`_session_labels`), no pipeline or run label, so no stop
    by a run or a pipeline reaches it.
    """
    from .argv import build_docker_command

    uid = getattr(os, "getuid", lambda: 0)()
    gid = getattr(os, "getgid", lambda: 0)()
    base = build_docker_command(
        image_ref,
        project_root,
        dvc_cache_dir,
        list(inner_argv),
        uid=uid,
        gid=gid,
        labels=dict(labels),
        extra_mounts=extra_mounts,
    )
    flags = list(extra_flags)
    for name, value in (variables or {}).items():
        flags.extend(["-e", name if name in CLIENT_ENVIRONMENT_VARIABLES
                      else f"{name}={value}"])
    return _splice_run_flags(base, flags)


def _client_environment(variables: Mapping[str, str] | None) -> dict[str, str]:
    """The variables the Docker client's environment carries for the container.

    Args:
        variables: The container's variables.

    Returns:
        Those of *variables* named in :data:`CLIENT_ENVIRONMENT_VARIABLES`
        (their argv flag is a bare ``-e NAME``); empty when there are none.
    """
    return {name: value for name, value in (variables or {}).items()
            if name in CLIENT_ENVIRONMENT_VARIABLES}


def _check_session_binds(image_ref: str, project_root: Path, dvc_cache_dir: Path,
                         extra_mounts: Sequence[layout.Mount]) -> None:
    """Run the bind check over a session's table when it has extra rows.

    As a launch treats the verdicts: a bind that comes up empty refuses the
    session, naming the bind and its host path; a check that cannot run
    prints one note and the session starts. A session with no extra row is
    not checked, so its argv and its start are as before.

    Args:
        image_ref: The image the session runs.
        project_root: The project root.
        dvc_cache_dir: The DVC cache directory.
        extra_mounts: The session's extra rows.

    Raises:
        _DevLoopError: A bind came up empty inside the container.
    """
    if not extra_mounts:
        return
    from .bind_check import BIND_EMPTY, BIND_NOT_RUN, check_binds, host_bind_expectations

    expected = host_bind_expectations(project_root, dvc_cache_dir, extra_mounts)
    verdict = check_binds(image_ref, project_root, dvc_cache_dir, expected,
                          extra_mounts=extra_mounts)
    if verdict.outcome == BIND_NOT_RUN:
        print(f"Note: could not check that the session's container sees its "
              f"folders ({verdict.detail}); the session starts.", file=sys.stderr)
    elif verdict.outcome == BIND_EMPTY:
        raise _DevLoopError(
            f"ERROR: The session's container would see an empty folder: the "
            f"bind of {verdict.host} at {verdict.container} came up empty "
            f"({verdict.detail}). Nothing was started. Run `wfc doctor` to see "
            f"why the project's folders may not be shared with Docker.")


def _notebook_container_path(project_root: Path, dvc_cache_dir: Path,
                             extra_mounts: Sequence[layout.Mount],
                             notebook_dir: Path) -> str:
    """Create the notebook folder and return its container path.

    The project's ``notebooks/`` gets the file that makes it ignore itself,
    so a project whose ``.gitignore`` predates the line stays clean.

    Args:
        project_root: The project root.
        dvc_cache_dir: The DVC cache directory.
        extra_mounts: The session's extra rows.
        notebook_dir: The host folder JupyterLab opens in.

    Returns:
        The folder's container path over the session's table.

    Raises:
        _DevLoopError: The folder cannot be created, or no bind covers it.
    """
    folder = Path(notebook_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if folder.resolve() == layout.notebooks_dir(project_root).resolve():
            ignore = layout.notebooks_ignore_path(project_root)
            if not ignore.exists():
                ignore.write_text(layout.SELF_IGNORE_CONTENT, encoding="utf-8",
                                  newline="\n")
    except OSError as exc:
        raise _DevLoopError(f"ERROR: the notebook folder {folder} cannot be "
                            f"created: {exc}") from exc
    table = layout.mount_table(project_root, dvc_cache_dir, extra=tuple(extra_mounts))
    container = layout.translate_host_path(str(folder), table)
    if container == str(folder):
        raise _DevLoopError(f"ERROR: the notebook folder {folder} is under none "
                            f"of the session's binds.")
    return container


def _write_starter(starter: StarterNotebook) -> None:
    """Write or refresh the session's starter notebook, saying which.

    Raises:
        _DevLoopError: The notebook cannot be read or written (named).
    """
    try:
        done = write_starter_notebook(starter)
    except StarterNotebookError as exc:
        raise _DevLoopError(f"ERROR: the starter notebook: {exc} Nothing was "
                            f"started.") from exc
    print(f"Starter notebook {done}: {starter.path}", file=sys.stderr)


# ============================================================================
# Public entry points
# ============================================================================

def shell(env_name: str, variables: Mapping[str, str] | None = None,
          extra_mounts: Sequence[layout.Mount] = (),
          run_flags: Sequence[str] = ()) -> int:
    """Drop into an interactive shell inside an ephemeral container.

    Uses ``sh -c 'exec bash 2>/dev/null || exec sh'`` so slim images
    without bash still get a usable shell (the inner ``sh`` from the
    fallback). Container is bind-mounted the same way ``wfc run-step``
    does it, plus the session's extra rows.

    Args:
        env_name: Name of the env to launch.
        variables: The container's variables, as the CLI built them with
            Execution's builder (``PYTHONUNBUFFERED`` and the env's ``bin``
            first on ``PATH``); each is passed as ``-e NAME=VALUE``, the read
            service's token as a bare ``-e NAME`` with its value in the
            Docker client's environment. ``None`` passes none.
        extra_mounts: The session's extra rows (a wired session's method
            folder); bound after the base rows and bind-checked first.
        run_flags: ``docker run`` flags the session adds (how its container
            reaches the host, :mod:`wfc.environments.host_reach`).

    Returns:
        The container's exit code, or 1 on a resolution / docker error or
        a bind that comes up empty.
    """
    try:
        image_ref, project_root, dvc_cache_dir = _resolve_env_and_runtime(env_name)
        _check_session_binds(image_ref, project_root, dvc_cache_dir, extra_mounts)
        inner = ["sh", "-c", "exec bash 2>/dev/null || exec sh"]
        argv = _build_docker_argv(
            image_ref, project_root, dvc_cache_dir, inner, ["-it", *run_flags],
            variables, extra_mounts,
            labels=_session_labels(project_root, "shell", env_name),
        )
    except _DevLoopError as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code

    return _run_subprocess(argv, _client_environment(variables))


def exec_(env_name: str, cmd_argv: Sequence[str],
          variables: Mapping[str, str] | None = None,
          extra_mounts: Sequence[layout.Mount] = (),
          run_flags: Sequence[str] = ()) -> int:
    """Run an arbitrary command inside an ephemeral container.

    Uses ``-i`` (no ``-t``) so the command works correctly when
    redirected (e.g. ``wfc exec foo cat > out.txt``). The command is
    passed verbatim as the container's argv.

    Args:
        env_name: Name of the env to launch.
        cmd_argv: The command to run inside the container, as a sequence
            of arguments. Empty list is treated as a usage error.
        variables: The container's variables, as the CLI built them with
            Execution's builder (``PYTHONUNBUFFERED`` and the env's ``bin``
            first on ``PATH``); each is passed as ``-e NAME=VALUE``, the read
            service's token as a bare ``-e NAME`` with its value in the
            Docker client's environment. ``None`` passes none.
        extra_mounts: The session's extra rows; bound after the base rows
            and bind-checked first. Empty leaves the argv as before.
        run_flags: ``docker run`` flags the session adds (how its container
            reaches the host).

    Returns:
        The container's exit code, or 1 on a resolution / docker error or
        a bind that comes up empty.
    """
    if not cmd_argv:
        print(
            "ERROR: wfc exec requires a command. "
            "Usage: wfc exec <env> <cmd> [args...]",
            file=sys.stderr,
        )
        return 1

    try:
        image_ref, project_root, dvc_cache_dir = _resolve_env_and_runtime(env_name)
        _check_session_binds(image_ref, project_root, dvc_cache_dir, extra_mounts)
        argv = _build_docker_argv(
            image_ref, project_root, dvc_cache_dir, list(cmd_argv), ["-i", *run_flags],
            variables, extra_mounts,
            labels=_session_labels(project_root, "exec", env_name),
        )
    except _DevLoopError as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code

    return _run_subprocess(argv, _client_environment(variables))


def _jupyter_argv(notebook_container: str | None) -> list[str]:
    """JupyterLab's argv inside the container.

    With a notebook folder the file browser is rooted at ``/`` (so ``/work``
    and the session's other binds stay reachable) and opens in the folder's
    container path. ``ServerApp.preferred_dir`` takes an absolute path on
    jupyter_server 1 and is forwarded to the contents manager on 2.

    Args:
        notebook_container: The notebook folder's container path, or
            ``None`` for JupyterLab's own default (the working directory).

    Returns:
        The argv.
    """
    inner = [
        "jupyter", "lab",
        "--ip", "0.0.0.0",
        "--no-browser",
        "--allow-root",
        "--port", str(JUPYTER_CONTAINER_PORT),
    ]
    if notebook_container is not None:
        inner += ["--ServerApp.root_dir=/",
                  f"--ServerApp.preferred_dir={notebook_container}"]
    return inner


def jupyter(env_name: str, port: int | None = None,
            variables: Mapping[str, str] | None = None,
            extra_mounts: Sequence[layout.Mount] = (),
            notebook_dir: str | Path | None = None,
            starter: StarterNotebook | None = None,
            run_flags: Sequence[str] = (), *,
            verbose: bool = False, open_browser: bool = True) -> int:
    """Launch Jupyter Lab inside an ephemeral container of the env's image.

    The Jupyter server inside the container always binds 8888 (the inner
    port) on all of the container's addresses; the host port is either an
    explicit ``--port`` value or the autopick result (8888 if free,
    otherwise the next free port in the bounded range, with 8000
    hard-skipped), published on ``127.0.0.1`` only. wfc makes the token
    (random, per launch) and hands it to JupyterLab as the
    ``JUPYTER_TOKEN`` variable taken from the Docker client's environment,
    so it is in no argv, file or relaunch command. The container gets no
    terminal: its output is kept (the last lines) and shown only with
    *verbose*. Once JupyterLab answers on the host port the browser is
    opened on the link (unless *open_browser* is false) and the banner
    printed; the exit line prints when JupyterLab ends or Ctrl+C stops it.

    Args:
        env_name: Name of the env to launch.
        port: Optional explicit host port. When ``None``, autopick walks
            8888-8999. Explicit overrides are NOT autopicked (the user
            asked for that port; we respect it).
        variables: The container's variables, as the CLI built them with
            Execution's builder (``PYTHONUNBUFFERED`` and the env's ``bin``
            first on ``PATH``); each is passed as ``-e NAME=VALUE``, the read
            service's token as a bare ``-e NAME`` with its value in the
            Docker client's environment, as JupyterLab's own token is.
            ``None`` passes none.
        extra_mounts: The session's extra rows (its method folder, a
            notebook folder outside the project); bound after the base rows
            and bind-checked first.
        notebook_dir: The host folder JupyterLab opens in; created when
            missing (the project's ``notebooks/`` with the file that makes
            it ignore itself). It must lie under one of the session's binds.
        starter: The session's starter notebook, written (or its top cell
            and saved setup refreshed) once the binds are checked; ``None``
            writes none.
        run_flags: ``docker run`` flags the session adds (how its container
            reaches the host).
        verbose: Show everything JupyterLab prints, as it comes (stderr).
        open_browser: Open the browser on the link once JupyterLab answers.

    Returns:
        JupyterLab's exit code when it ends by itself, 0 when Ctrl+C
        stopped it, non-zero when it stopped before it answered, or 1 on a
        resolution / docker error or a bind that comes up empty.
    """
    try:
        image_ref, project_root, dvc_cache_dir = _resolve_env_and_runtime(env_name)
        resolved_port = port if port is not None else _autopick_port()
        notebook_container = None
        if notebook_dir is not None:
            notebook_container = _notebook_container_path(
                project_root, dvc_cache_dir, extra_mounts, Path(notebook_dir))
        _check_session_binds(image_ref, project_root, dvc_cache_dir, extra_mounts)
        if starter is not None:
            _write_starter(starter)
        labels = _session_labels(project_root, "jupyter", env_name,
                                 starter.path.name if starter is not None else None)
        extra = ["-p", f"127.0.0.1:{resolved_port}:{JUPYTER_CONTAINER_PORT}",
                 "-e", JUPYTER_TOKEN_VARIABLE, *run_flags]
        argv = _build_docker_argv(
            image_ref, project_root, dvc_cache_dir, _jupyter_argv(notebook_container),
            extra, variables, extra_mounts, labels=labels,
        )
    except _DevLoopError as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code

    lab = _JupyterSession(
        env_name=env_name, port=resolved_port, token=secrets.token_hex(24),
        labels=labels,
        notebooks=Path(notebook_dir).resolve() if notebook_dir is not None else project_root,
        notebook=starter.path.name if starter is not None else None,
        verbose=verbose, open_browser=open_browser,
        client_environment=_client_environment(variables))
    return lab.run(argv)


# ============================================================================
# wfc jupyter: the wait, the banner, the browser and the stop
# ============================================================================

def jupyter_link(port: int, token: str) -> str:
    """The one link ``wfc jupyter`` prints and opens."""
    return f"http://127.0.0.1:{port}/lab?token={token}"


def jupyter_starting_line(env_name: str) -> str:
    """The line printed before JupyterLab answers."""
    return f"Starting JupyterLab in env {env_name} ..."


def jupyter_banner(link: str, *, opened: bool, notebooks: Path,
                   notebook: str | None) -> str:
    """The banner printed once JupyterLab answers.

    Args:
        link: The link the user opens.
        opened: Whether the browser was opened on it.
        notebooks: The folder the notebooks are saved in.
        notebook: This session's notebook file name, or ``None``.

    Returns:
        The banner's lines, without a trailing newline.
    """
    first = "It is open in your browser." if opened else "Open the link in your browser."
    which = f" (this session's notebook: {notebook})" if notebook else ""
    return ("JupyterLab is ready:\n\n"
            f"  {link}\n\n"
            f"{first} 127.0.0.1 means this computer: the link works only here.\n"
            f"Notebooks are saved in {notebooks}{which}.\n"
            "Keep this window open while you work. Press Ctrl+C here to stop the session.")


def jupyter_slow_line(*, verbose: bool) -> str:
    """The line printed once JupyterLab has not answered after the wait."""
    line = (f"JupyterLab has not answered after {JUPYTER_SLOW_SECONDS:g} seconds. "
            f"wfc is still waiting.")
    if not verbose:
        line += (" To see what JupyterLab prints, stop with Ctrl+C and run the "
                 "command again with --verbose.")
    return line


def jupyter_stopped_early_text(exit_code: int | None, last_lines: Sequence[str]) -> str:
    """What prints when JupyterLab stopped before it answered.

    Args:
        exit_code: The session's exit code.
        last_lines: Up to :data:`JUPYTER_LAST_LINES` of its last lines.

    Returns:
        The message, the observed exit code on its last line.
    """
    if last_lines:
        shown = "\n".join(f"  {line}" for line in last_lines)
        head = ("ERROR: JupyterLab stopped before it could be opened. The last lines "
                f"it printed:\n{shown}")
    else:
        head = "ERROR: JupyterLab stopped before it could be opened. It printed nothing."
    return f"{head}\nCause: the session ended with exit code {exit_code}."


def jupyter_stopped_line(notebooks: Path) -> str:
    """The line printed when the session ends (Ctrl+C or JupyterLab ending)."""
    return f"JupyterLab stopped. Your notebooks are in {notebooks}."


def _jupyter_answers(url: str, token: str) -> bool:
    """Whether wfc's JupyterLab answers at *url* (``http://127.0.0.1:<port>``).

    Asks :data:`JUPYTER_ANSWER_PATH` with *token*, which jupyter_server
    answers only to the token it was given: another JupyterLab on the port
    refuses it, so it never counts as ready. A connection Docker's port
    proxy accepts and closes with no answer counts as no answer.
    """
    request = urllib.request.Request(url + JUPYTER_ANSWER_PATH,
                                     headers={"Authorization": f"token {token}"})
    try:
        with _JUPYTER_OPENER.open(request, timeout=JUPYTER_ASK_SECONDS) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return False
    return isinstance(body, dict) and "started" in body


def _open_in_browser(link: str) -> bool:
    """Open *link* in the user's browser; False when none could be opened."""
    try:
        return bool(webbrowser.open(link))
    except webbrowser.Error:
        return False


class _KeptOutput:
    """JupyterLab's output, read beside the wait: the last lines kept, all shown when verbose.

    Args:
        stream: The container's combined output (text lines), or ``None``.
        verbose: Print each line on stderr as it comes.
    """

    def __init__(self, stream, verbose: bool) -> None:
        self.last: collections.deque[str] = collections.deque(maxlen=JUPYTER_LAST_LINES)
        self._stream = stream
        self._verbose = verbose
        self._thread = threading.Thread(target=self._read, name="wfc-jupyter-output",
                                        daemon=True)

    def start(self) -> None:
        """Start reading."""
        self._thread.start()

    def finish(self) -> list[str]:
        """Wait (briefly) for the output to end; return the last lines."""
        self._thread.join(timeout=5)
        return list(self.last)

    def _read(self) -> None:
        if self._stream is None:
            return
        try:
            for line in self._stream:
                line = line.rstrip("\r\n")
                self.last.append(line)
                if self._verbose:
                    print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            return


class _JupyterSession:
    """One ``wfc jupyter`` run: start, wait for the answer, announce, stop.

    Args:
        env_name: The env's name (the starting line).
        port: The host port.
        token: The token JupyterLab is given.
        labels: The session container's labels (the stop after Ctrl+C).
        notebooks: The folder the notebooks are saved in.
        notebook: This session's notebook file name, or ``None``.
        verbose: Show JupyterLab's output.
        open_browser: Open the browser once it answers.
        client_environment: The container's other variables the Docker
            client's environment carries (:func:`_client_environment`).
    """

    def __init__(self, *, env_name: str, port: int, token: str,
                 labels: Mapping[str, str], notebooks: Path, notebook: str | None,
                 verbose: bool, open_browser: bool,
                 client_environment: Mapping[str, str] | None = None) -> None:
        self.env_name = env_name
        self.port = port
        self.token = token
        self.client_environment = dict(client_environment or {})
        self.labels = dict(labels)
        self.notebooks = notebooks
        self.notebook = notebook
        self.verbose = verbose
        self.open_browser = open_browser
        self.link = jupyter_link(port, token)

    def run(self, argv: list[str]) -> int:
        """Run JupyterLab until it ends or Ctrl+C stops it; its exit code."""
        print(jupyter_starting_line(self.env_name), flush=True)
        try:
            process = _start_jupyter(argv, {**self.client_environment,
                                            JUPYTER_TOKEN_VARIABLE: self.token})
        except FileNotFoundError:
            print(_DOCKER_NOT_FOUND, file=sys.stderr)
            return 1
        output = _KeptOutput(process.stdout, self.verbose)
        output.start()
        try:
            if not self._wait_for_answer(process):
                code = process.returncode
                print(jupyter_stopped_early_text(code, output.finish()), file=sys.stderr)
                return code or 1
            opened = self.open_browser and _open_in_browser(self.link)
            print(jupyter_banner(self.link, opened=opened, notebooks=self.notebooks,
                                 notebook=self.notebook), flush=True)
            code = process.wait()
        except KeyboardInterrupt:
            code = 0
            if not self._stop(process):
                output.finish()
                print(f"Your notebooks are in {self.notebooks}.", flush=True)
                return 1
        output.finish()
        print(jupyter_stopped_line(self.notebooks), flush=True)
        return code

    def _wait_for_answer(self, process) -> bool:
        """Ask until JupyterLab answers (True) or the session ends first (False)."""
        url = f"http://127.0.0.1:{self.port}"
        started = time.monotonic()
        slow_said = False
        while True:
            if _jupyter_answers(url, self.token):
                return True
            if process.poll() is not None:
                return False
            if not slow_said and time.monotonic() - started >= JUPYTER_SLOW_SECONDS:
                print(jupyter_slow_line(verbose=self.verbose), flush=True)
                slow_said = True
            time.sleep(JUPYTER_POLL_SECONDS)

    def _stop(self, process) -> bool:
        """After Ctrl+C: let JupyterLab end, then make sure its container is gone.

        JupyterLab has no terminal, so it ends on the interrupt without
        asking. Its container is stopped by the session's labels whatever
        happened to the Docker client (a killed client leaves the container
        running); a container already gone is no stop at all.

        Returns:
            False when the container could not be stopped (said on stderr).
        """
        try:
            process.wait(timeout=JUPYTER_STOP_GRACE_SECONDS)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
        from .containers import stop_containers

        stop = stop_containers(self.labels)
        if stop.error is not None:
            print("The session's JupyterLab could not be stopped. Run `wfc "
                  "close-sessions --disconnected` to close it.\n"
                  f"Cause: {stop.error}", file=sys.stderr)
        try:
            process.wait(timeout=JUPYTER_STOP_GRACE_SECONDS)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            process.kill()
        return stop.error is None


# ============================================================================
# Subprocess shims (separate functions for ease of test patching)
# ============================================================================

_DOCKER_NOT_FOUND = ("ERROR: docker not found on PATH. "
                     "Install Docker Desktop (Windows/macOS) or docker-ce (Linux).")


def _run_subprocess(argv: list[str], env: Mapping[str, str] | None = None) -> int:
    """Invoke ``docker`` with the terminal and return its exit code.

    Split out so tests can patch a single seam without touching the
    higher-level argv-construction logic.

    Args:
        argv: The ``docker run`` argv.
        env: Variables added to the client's environment (a ``-e NAME`` in
            the argv takes its value from there); ``None`` or empty adds none.
    """
    try:
        if env:
            result = subprocess.run(argv, check=False, env={**os.environ, **env})
        else:
            result = subprocess.run(argv, check=False)
    except FileNotFoundError:
        print(_DOCKER_NOT_FOUND, file=sys.stderr)
        return 1
    return result.returncode


def _start_jupyter(argv: list[str], env: Mapping[str, str]) -> subprocess.Popen:
    """Start JupyterLab's ``docker run`` without the terminal.

    The Docker client runs with *env* over this process's environment (a
    ``-e NAME`` in the argv takes its value from there); its output and
    errors come back as one stream of text lines.

    Args:
        argv: The ``docker run`` argv.
        env: Variables added to the client's environment.

    Returns:
        The running client.

    Raises:
        FileNotFoundError: ``docker`` is not on PATH.
    """
    return subprocess.Popen(
        argv, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace")
