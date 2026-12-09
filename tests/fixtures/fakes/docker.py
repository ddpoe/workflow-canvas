"""Docker boundary: the registry calls of register-env and the dev loop's launch.

``wfc.environments.docker`` has nine entry points a registration or a push
reaches -- ``image_inspect``, ``image_content``, ``image_labels``,
``repo_digest``, ``pull``, ``build``, ``tag``, ``push``, ``read_manifest``
-- and the tests replace them with a digest, a content dict, a recorder, a
raiser or a refuser. One entry per entry point, each taking the replacement
the site wrote; ``refuse_docker`` arms all nine at once for a test that
proves docker is never reached. ``build_labelled`` is not an entry point of
its own: it calls ``tag`` and ``build``, and the tests see those.
"""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import patch

from ._entry import fake


def _as_callable(replacement):
    """Turn a fixed value, an exception or a callable into a callable."""
    if isinstance(replacement, BaseException):
        def raiser(*args, **kwargs):
            raise replacement
        return raiser
    if callable(replacement):
        return replacement
    return lambda *args, **kwargs: replacement


@fake(
    boundary="wfc.environments.docker.image_inspect -- docker image inspect, "
             "the digest probe of a byo registration and of a fresh build, "
             "and ensure_runnable's presence probe of a local/ image, where "
             "a missing image is an ImageNotFoundError",
    preserves="the caller's own sequencing (a registration's probe, pull on "
              "a miss, probe again, compare with a supplied digest; "
              "ensure_runnable's probe, then pull and check or refuse)",
    not_proven="that the daemon holds the image or reports that digest",
    backed_by="pm_mvp::tests.integration.test_pixi_dockerfile_builds::"
              "test_generated_pixi_dockerfile_builds_and_records_live_interpreter",
)
def stub_docker_image_inspect(monkeypatch, replacement) -> None:
    """Replace ``image_inspect``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: A digest string (``"sha256:..."``) returned for every
            ref; an exception raised for every ref; or a callable
            ``(ref) -> str`` that decides per call (a miss then a hit).
    """
    from wfc.environments import docker as docker_runner

    monkeypatch.setattr(docker_runner, "image_inspect",
                        _as_callable(replacement))


@fake(
    boundary="wfc.environments.docker.image_content -- docker image inspect "
             "of an image's layers, Env, User and WorkingDir, the content a "
             "registration's record step renders the env_fingerprint from, "
             "and the run-time rule checks a pulled image's content against",
    preserves="the record step's own sequencing (inspect the ref Docker "
              "starts the env from, render the blob, store it, record its "
              "md5); the ref asked for, seen by a callable replacement",
    not_proven="that the daemon reports that content for the image, or that "
               "a second name for the same image reports the same content",
    backed_by="pm_mvp::tests.integration.test_env_content_fingerprint::"
              "test_content_fingerprint_follows_image_content_not_its_name",
)
def stub_docker_image_content(monkeypatch, replacement=None) -> None:
    """Replace ``image_content``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``None`` for :data:`FAKE_IMAGE_CONTENT`; a content dict
            (``layers``, ``env``, ``user``, ``workdir``) returned for every
            ref; an exception raised for every ref; or a callable
            ``(ref) -> dict`` that decides per call.
    """
    from wfc.environments import docker as docker_runner

    if replacement is None:
        replacement = FAKE_IMAGE_CONTENT
    monkeypatch.setattr(docker_runner, "image_content",
                        _as_callable(replacement))


@fake(
    boundary="wfc.environments.docker.image_labels -- docker image inspect "
             "of an image's Config.Labels, which push_image reads to tell "
             "whether the image already carries the repository's source label",
    preserves="the push's own sequencing (read the labels of the image's "
              "daemon ref, copy it with the label when it lacks it, check "
              "the copy's content); the ref asked for, seen by a callable "
              "replacement",
    not_proven="that the daemon reports those labels for the image, or that "
               "a labelled build carries the label it was given",
    backed_by="pm_mvp::tests.integration.test_ghcr_package_link::"
              "test_a_labelled_ghcr_push_keeps_its_label_and_gh_finds_the_package",
)
def stub_docker_image_labels(monkeypatch, replacement=None) -> None:
    """Replace ``image_labels``. A true external edge: the Docker daemon.

    Considered: ``stub_docker_image_content``, which reports the content an
    env fingerprint is rendered from and carries no labels; no existing
    entry stands at this boundary.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``None`` for no labels on any image; a labels dict
            returned for every ref; an exception raised for every ref; or a
            callable ``(ref) -> dict`` that decides per call.
    """
    from wfc.environments import docker as docker_runner

    if replacement is None:
        replacement = {}
    monkeypatch.setattr(docker_runner, "image_labels",
                        _as_callable(replacement))


#: The content :func:`stub_docker_image_content` reports by default: one
#: layer and the config a typical image carries.
FAKE_IMAGE_CONTENT = {
    "layers": ["sha256:" + "1" * 64],
    "env": ["PATH=/usr/local/bin:/usr/bin:/bin"],
    "user": "",
    "workdir": "/",
}


@fake(
    boundary="wfc.environments.docker.repo_digest -- docker image inspect "
             "of RepoDigests, the registry digest a byo registration records "
             "for an image outside local/",
    preserves="the registration's own sequencing (probe, pull on a miss, "
              "read the registry digest, compare with a supplied digest)",
    not_proven="that the daemon lists that RepoDigest for the repository, or "
               "that Docker Hub names match in their familiar form",
    backed_by="pm_mvp::tests.integration.test_multilang_methods::"
              "test_python_to_r_pipeline_hands_off_across_languages",
)
def stub_docker_repo_digest(monkeypatch, replacement) -> None:
    """Replace ``repo_digest``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: A digest string (``"sha256:..."``) returned for every
            ref; an exception raised for every ref; or a callable
            ``(ref, repository) -> str`` that decides per call.
    """
    from wfc.environments import docker as docker_runner

    monkeypatch.setattr(docker_runner, "repo_digest",
                        _as_callable(replacement))


@fake(
    boundary="wfc.environments.docker.pull -- docker pull of a byo image",
    preserves="the ref asked for, recorded by a recording replacement",
    not_proven="that the image is pulled or that the registry answers",
    backed_by="pm_mvp::tests.integration.test_pixi_dockerfile_builds::"
              "test_pinned_base_digests_exist_in_registries",
)
def stub_docker_pull(monkeypatch, replacement=None) -> None:
    """Replace ``pull``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``None`` for a no-op; an exception to raise; or a
            callable ``(ref)`` (a recorder).
    """
    from wfc.environments import docker as docker_runner

    monkeypatch.setattr(docker_runner, "pull", _as_callable(replacement))


@fake(
    boundary="wfc.environments.docker.build -- docker build of a generated "
             "Dockerfile",
    preserves="the Dockerfile directory and tag asked for, recorded by a "
              "recording replacement; the staging that produced them",
    not_proven="that the Dockerfile builds",
    backed_by="pm_mvp::tests.integration.test_pixi_dockerfile_builds::"
              "test_generated_pixi_dockerfile_builds_and_records_live_interpreter",
)
def stub_docker_build(monkeypatch, replacement=None) -> None:
    """Replace ``build``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``None`` for a no-op; an exception to raise; or a
            callable ``(dockerfile_dir, tag)`` (a recorder).
    """
    from wfc.environments import docker as docker_runner

    monkeypatch.setattr(docker_runner, "build", _as_callable(replacement))


@fake(
    boundary="wfc.environments.docker.tag -- docker tag, the registry name "
             "a local image is given before it is pushed",
    preserves="the source and target asked for, recorded by a recording "
              "replacement; the caller's sequencing (tag, then push)",
    not_proven="that the daemon holds the source image or accepts the name",
    backed_by="pm_mvp::tests.integration.test_env_image_registry_round_trip::"
              "test_a_pushed_env_image_is_pulled_by_digest_and_runs",
)
def stub_docker_tag(monkeypatch, replacement=None) -> None:
    """Replace ``tag``. A true external edge: the Docker daemon.

    Considered: ``stub_docker_build``'s recorder pattern; no existing entry
    stands at this boundary.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``None`` for a no-op; an exception to raise; or a
            callable ``(source, target)`` (a recorder).
    """
    from wfc.environments import docker as docker_runner

    monkeypatch.setattr(docker_runner, "tag", _as_callable(replacement))


@fake(
    boundary="wfc.environments.docker.push -- docker push of an env image "
             "to the project's registry, returning the digest the registry "
             "reported",
    preserves="the ref asked for, seen by a callable replacement; the "
              "caller's sequencing (push before the record and the commit; a "
              "push failure as RuntimeError carrying docker's text)",
    not_proven="that the registry accepts the push, that docker is logged "
               "in, or that the digest returned is the one the registry serves",
    backed_by="pm_mvp::tests.integration.test_env_image_registry_round_trip::"
              "test_a_pushed_env_image_is_pulled_by_digest_and_runs",
)
def stub_docker_push(monkeypatch, replacement=None) -> None:
    """Replace ``push``. A true external edge: Docker and the registry.

    Considered: ``stub_docker_pull`` (the opposite direction, returns
    nothing); no existing entry stands at this boundary.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``None`` for :data:`FAKE_PUSHED_DIGEST` returned for
            every ref; a digest string; an exception to raise; or a callable
            ``(ref) -> str | None`` (a recorder).
    """
    from wfc.environments import docker as docker_runner

    if replacement is None:
        replacement = FAKE_PUSHED_DIGEST
    monkeypatch.setattr(docker_runner, "push", _as_callable(replacement))


#: The digest :func:`stub_docker_push` reports by default.
FAKE_PUSHED_DIGEST = "sha256:" + "d" * 64


@fake(
    boundary="wfc.environments.docker.read_manifest -- docker manifest "
             "inspect, the one registry read that tells found, missing, "
             "unauthorized and unreachable apart through Docker's own "
             "credentials",
    preserves="the ref asked for, seen by a callable replacement; the "
              "RegistryRead shape the caller classifies on",
    not_proven="that a registry gives that answer, or that docker's wording "
               "for it is the one classify_manifest_answer reads",
    backed_by="pm_mvp::tests.integration.test_env_image_registry_round_trip::"
              "test_a_pushed_env_image_is_pulled_by_digest_and_runs",
)
def stub_docker_read_manifest(monkeypatch, replacement) -> None:
    """Replace ``read_manifest``. A true external edge: the registry.

    Considered: ``stub_readiness_probes`` (a whole readiness row, not a
    registry read); no existing entry stands at this boundary.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: A state string (``"found"``, ``"missing"``,
            ``"unauthorized"``, ``"unreachable"``, ``"error"``) answered for
            every ref with a canned detail; a ``RegistryRead``; an exception;
            or a callable ``(ref) -> RegistryRead``.
    """
    from wfc.environments import docker as docker_runner

    if isinstance(replacement, str):
        state = replacement

        def answer(ref):
            return docker_runner.RegistryRead(ref, state, _CANNED_DETAIL[state])

        replacement = answer
    monkeypatch.setattr(docker_runner, "read_manifest", _as_callable(replacement))


#: Docker's wording for each registry answer, as the fake reports it.
_CANNED_DETAIL = {
    "found": '{"schemaVersion": 2}',
    "missing": "manifest unknown: manifest unknown",
    "unauthorized": "unauthorized: authentication required",
    "unreachable": "dial tcp 127.0.0.1:1: connect: connection refused",
    "error": "docker failed",
}


@fake(
    boundary="wfc.environments.docker.build / pull / image_inspect / "
             "image_content / image_labels / repo_digest / tag / push / "
             "read_manifest together",
    preserves="everything before the first docker call -- name validation, "
              "lock validation, the manifest check",
    not_proven="anything past the refusal; the entry proves docker was NOT "
               "reached",
    backed_by="pm_mvp::tests.integration.test_pixi_dockerfile_builds::"
              "test_generated_pixi_dockerfile_builds_and_records_live_interpreter",
)
def refuse_docker(monkeypatch, reason: str = "docker must not be reached"
                  ) -> None:
    """Arm every docker entry point to fail the test.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        reason: The assertion message.
    """
    from wfc.environments import docker as docker_runner

    def never(*args, **kwargs):
        raise AssertionError(reason)

    for entry_point in ("build", "pull", "image_inspect", "image_content",
                        "image_labels", "repo_digest", "tag", "push",
                        "read_manifest"):
        monkeypatch.setattr(docker_runner, entry_point, never)


@fake(
    boundary="wfc.environments.bind_check._run_probe -- the docker run of the "
             "launch's bind check: one short container from the launch's "
             "image with a step's binds, printing what it sees",
    preserves="the argv the check built (recorded by a callable replacement); "
              "the check's own verdict over the probe's output, and every "
              "caller's handling of it",
    not_proven="that a container started from the image would print that "
               "output, or that Docker shares those host paths",
    backed_by="pm_mvp::tests.integration.test_launch_bind_check_docker::"
              "test_a_real_project_is_visible_in_one_container_start_and_nothing_is_written",
)
def stub_bind_probe(monkeypatch, replacement, *, empty: tuple[str, ...] = (),
                    record: list | None = None) -> None:
    """Replace the bind check's container run. A true external edge: the Docker CLI.

    Armed suite-wide by default: ``tests/conftest.py``'s autouse fixture
    ``_bind_probe_sees_the_project`` answers "visible" in every test not
    marked ``integration``, since every ``run_pipeline`` and ``wfc try``
    launch reaches this call. A test that wants another answer calls this
    entry itself; the later patch wins.

    Considered: ``ready_preflight`` (opt-in, and at another boundary: the
    readiness probes), whose opt-in pattern would mean arming this fake in
    the thirty or so files that drive ``run_pipeline``, and every new
    pipeline test remembering to; ``fake_subprocess_run`` (every subprocess
    at once, so the env preflight's and the engine's fakes would need a
    handler too) and ``stub_dev_loop_launch`` (another caller's launch);
    none stands at this boundary.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``"visible"`` (the probe saw what the host has),
            ``"empty"`` (the container sees no config file, an empty cache
            and empty extra binds), an exception raised
            (``DockerTimeoutError``, ``OSError``), a ``CompletedProcess``, or
            a callable ``(argv, timeout=...)``.
        empty: With ``"visible"``, the container paths of a session's extra
            binds that come up empty all the same.
        record: A list each probe's argv is appended to, when given.
    """
    import subprocess

    from wfc.environments import bind_check

    if replacement in ("visible", "empty"):
        seen = replacement

        def answer(argv, *, timeout):
            extras, config, cache = argv[-3].split(), argv[-2], argv[-1]
            lines = []
            for path in extras:
                shown = seen == "visible" and path not in empty
                lines.append(f"bind {path} {_host_entry_count(argv, path) if shown else 0}")
            if config:
                size = (_host_config_size(argv, config) if seen == "visible" else None)
                lines.append(f"config {size}" if size is not None else "config none")
            if cache:
                lines.append(f"cache {_host_cache_count(argv) if seen == 'visible' else 0}")
            return subprocess.CompletedProcess(argv, 0, stdout="\n".join(lines) + "\n",
                                               stderr="")

        replacement = answer
    elif isinstance(replacement, subprocess.CompletedProcess):
        replacement = _as_callable(replacement)
    run = _as_callable(replacement)
    if record is not None:
        def recorded(argv, *, timeout):
            record.append(list(argv))
            return run(argv, timeout=timeout)
        monkeypatch.setattr(bind_check, "_run_probe", recorded)
        return
    monkeypatch.setattr(bind_check, "_run_probe", run)


def _bound_host(argv, container: str) -> str | None:
    """The host side of the ``-v`` row bound at *container* in a docker argv."""
    for flag, value in zip(argv, argv[1:]):
        if flag == "-v":
            host, _, rest = value.rpartition(":" + container)
            if host and rest in ("", ":ro"):
                return host
    return None


def _host_config_size(argv, config: str) -> int | None:
    """The host size of the config file the probe was asked about."""
    from pathlib import Path

    host = _bound_host(argv, "/work")
    if host is None:
        return None
    target = Path(host) / config.removeprefix("/work/")
    return target.stat().st_size if target.is_file() else None


def _host_cache_count(argv) -> int:
    """The host cache's top-level entry count, read through its ``-v`` row."""
    return _host_entry_count(argv, "/dvc-cache")


def _host_entry_count(argv, container: str) -> int:
    """A bound host folder's top-level entry count, read through its ``-v`` row."""
    import os

    host = _bound_host(argv, container)
    return len(os.listdir(host)) if host else 0


@fake(
    boundary="wfc.environments.docker.bridge_gateway -- docker network inspect "
             "bridge, the gateway a Linux session's read service listens on",
    preserves="the host-reach rule over Docker's answer, the session's start "
              "of its read service there, and the no-address note",
    not_proven="that Docker names that gateway, or that a Linux container "
               "reaches a service listening on it",
    backed_by="pm_mvp::tests.integration.test_session_reader_unfaked::"
              "test_docker_names_a_private_bridge_gateway",
)
def stub_docker_bridge_gateway(monkeypatch, replacement) -> None:
    """Replace ``bridge_gateway``. A true external edge: the Docker CLI.

    Armed suite-wide by ``tests/conftest.py``'s autouse fixture
    ``_bridge_gateway_is_loopback`` with ``"127.0.0.1"`` in every test not
    marked ``integration``, so a session on a Linux host listens where it
    does on Docker Desktop and no unit test asks Docker. A test that wants
    another answer calls this entry itself; the later patch wins.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: The address Docker answers (a string, or ``None`` for
            none), or a callable ``() -> str | None``.
    """
    from wfc.environments import docker as docker_runner

    if replacement is None or isinstance(replacement, str):
        answer = replacement
        replacement = lambda: answer  # noqa: E731 - a fixed answer
    monkeypatch.setattr(docker_runner, "bridge_gateway", replacement)


@fake(
    boundary="wfc.environments.host_reach.sys.platform -- the host platform "
             "the host-reach rule reads",
    preserves="the rule's row for that platform, Docker's answer through its "
              "own seam, and the session's start of its read service",
    not_proven="that a host of that platform behaves as its row says",
    backed_by="undrivable: the suite runs on one platform per machine; the "
              "rule's other rows are its decision table",
)
def stub_host_platform(monkeypatch, platform: str) -> None:
    """Make the host-reach rule see *platform* as this host's ``sys.platform``.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        platform: The platform name (``"linux"``, ``"win32"``, ``"darwin"``).
    """
    import types

    from wfc.environments import host_reach

    monkeypatch.setattr(host_reach, "sys", types.SimpleNamespace(platform=platform))


@fake(
    boundary="wfc.environments.argv.build_docker_command -- the docker run "
             "argv builder the dev loop shares with dispatch",
    preserves="the inner argv the dev loop hands the builder, recorded",
    not_proven="the argv the builder would have produced",
    backed_by="pm_mvp::tests.test_run_step_container_dispatch::"
              "test_dispatch_and_dev_loop_argv_agree_on_user_binds_and_workdir",
)
def stub_docker_command_builder(replacement: Callable):
    """Return a patch replacing the docker argv builder.

    Args:
        replacement: ``(env_name, inner_argv, ...) -> list[str]``, in the
            builder's own signature.

    Returns:
        The patch context.
    """
    return patch("wfc.environments.argv.build_docker_command",
                 side_effect=replacement)


class _EndedLaunch:
    """A ``wfc jupyter`` launch that has already ended with *code*, printing nothing."""

    def __init__(self, code: int) -> None:
        self.returncode = code
        self.stdout = None

    def poll(self) -> int:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def kill(self) -> None:
        return None


@fake(
    boundary="wfc.environments.dev_loop._run_subprocess -- the dev loop's "
             "docker run launch; for wfc jupyter, _start_jupyter (the launch "
             "without the terminal) and _jupyter_answers (JupyterLab's answer "
             "on the host port)",
    preserves="the argv the dev loop built, and the variables it set in the "
              "Docker client's environment, recorded; wfc jupyter's wait, "
              "banner, browser opener (the suite's stub_browser_open) and "
              "exit line run for real, over a JupyterLab that answers at once "
              "and has ended with the replacement's code",
    not_proven="that the container starts, or that JupyterLab answers",
    backed_by="pm_mvp::tests.integration.test_dev_loop_launch_unfaked::"
              "test_the_dev_loop_starts_a_container_from_the_registered_env",
)
def stub_dev_loop_launch(monkeypatch, replacement: Callable) -> list[dict[str, str]]:
    """Replace the dev loop's subprocess launch.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        replacement: ``(argv) -> int``.

    Returns:
        The variables each launch set in the Docker client's environment
        (a bare ``-e NAME`` in the argv takes its value there), appended
        before *replacement* runs; :func:`container_variables` joins one with
        its argv.
    """
    from wfc.environments import dev_loop

    client_envs: list[dict[str, str]] = []

    def run(argv, env=None):
        client_envs.append(dict(env or {}))
        return replacement(argv)

    def start(argv, env):
        client_envs.append(dict(env))
        return _EndedLaunch(replacement(argv))

    monkeypatch.setattr(dev_loop, "_run_subprocess", run)
    monkeypatch.setattr(dev_loop, "_start_jupyter", start)
    monkeypatch.setattr(dev_loop, "_jupyter_answers", lambda url, token: True)
    return client_envs


def container_variables(argv: list[str], client_env: dict[str, str]) -> dict[str, str]:
    """The variables a ``docker run`` *argv* gives its container, as Docker reads them.

    Args:
        argv: The argv.
        client_env: The Docker client's added environment (a bare ``-e NAME``
            takes its value from there; a name it lacks is left out, as
            Docker leaves out one unset in its environment).

    Returns:
        ``{name: value}`` over the argv's ``-e`` flags.
    """
    out: dict[str, str] = {}
    for i, flag in enumerate(argv[:-1]):
        if flag != "-e":
            continue
        name, sep, value = argv[i + 1].partition("=")
        if sep:
            out[name] = value
        elif name in client_env:
            out[name] = client_env[name]
    return out


class FakeJupyterLab:
    """What ``fake_jupyterlab`` saw: each launch's argv and the token it was given.

    Attributes:
        launches: ``(argv, env)`` per launch, as the dev loop started it.
        answers: How many times the fake answered the address that takes the token.
        refused: How many times it refused that address a token.
        interrupted: How many Ctrl+C the fake raised.
    """

    def __init__(self) -> None:
        self.launches: list[tuple[list[str], dict[str, str]]] = []
        self.answers = 0
        self.refused = 0
        self.interrupted = 0

    @property
    def tokens(self) -> list[str]:
        """The token each launch's client environment carried."""
        from wfc.environments.dev_loop import JUPYTER_TOKEN_VARIABLE

        return [env.get(JUPYTER_TOKEN_VARIABLE, "") for _argv, env in self.launches]


def _published_port(argv: list[str]) -> int:
    """The host port of the argv's ``-p 127.0.0.1:<port>:8888``."""
    return int(argv[argv.index("-p") + 1].split(":")[1])


class _FakeJupyterProcess:
    """One JupyterLab launch: its lines, its answer on the host port, its end."""

    def __init__(self, seen: FakeJupyterLab, argv: list[str], *, prints, answers: bool,
                 answer_after_s: float, exit_code: int, interrupt: str | None,
                 on_interrupt: str, daemon, token: str | None = None,
                 ends_after_s: float | None = None) -> None:
        import io
        import threading
        import time

        self._seen = seen
        self.bind_error: OSError | None = None
        self._server_thread: threading.Thread | None = None
        self._token = token
        self._ends_at = (time.monotonic() + ends_after_s) if ends_after_s is not None else None
        self.stdout = io.StringIO("".join(f"{line}\n" for line in prints))
        self.returncode: int | None = None
        self._answers = answers
        self._exit_code = exit_code
        self._interrupt = interrupt
        self._on_interrupt = on_interrupt
        self._daemon = daemon
        self._cid = None
        self._ended = threading.Event()
        if daemon is not None:
            from tests.fixtures.fakes.containers import argv_labels

            self._cid = daemon.start(argv_labels(argv))
        if answers:
            port = _published_port(argv)
            self._server_thread = threading.Thread(
                target=self._serve, args=(port, answer_after_s), daemon=True)
            self._server_thread.start()

    def _serve(self, port: int, after_s: float) -> None:
        """Answer on ``127.0.0.1:port`` as jupyter_server does, until the end.

        ``GET /api`` is answered without a token; ``GET /api/status`` only
        with ``Authorization: token <t>`` for the token this JupyterLab was
        given (none: it refuses every token, as another JupyterLab would).
        """
        import json
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        if self._ended.wait(after_s):
            return
        seen = self._seen
        token = self._token

        class Api(BaseHTTPRequestHandler):
            def _json(self, payload: dict) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802 -- http.server's name
                if self.path == "/api":
                    self._json({"version": "2.21.1"})
                    return
                if self.path != "/api/status":
                    self.send_error(404)
                    return
                if token is None or self.headers.get("Authorization") != f"token {token}":
                    seen.refused += 1
                    self.send_error(403)
                    return
                self._json({"started": "2026-12-04T00:00:00Z", "connections": 0,
                            "kernels": 0, "last_activity": "2026-12-04T00:00:00Z"})
                seen.answers += 1

            def log_message(self, format, *args):  # noqa: A002 -- http.server's name
                return

        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Api)
        except OSError as exc:
            # The port is taken: docker run cannot publish it either, and ends
            # at once with 125. Ending here lets the launch see it, rather
            # than wait forever for an answer no one will give.
            self.bind_error = exc
            self._end(PORT_TAKEN_EXIT)
            return
        server.timeout = 0.1
        try:
            while not self._ended.is_set():
                server.handle_request()
        finally:
            server.server_close()

    def _end(self, code: int) -> int:
        self.returncode = code
        self._ended.set()
        # As a stopped container frees its published port, the port is free
        # once this ends: a relaunch on it at once must be able to bind.
        import threading

        thread = self._server_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        if self._cid is not None and self._cid in self._daemon.running:
            self._daemon.running.pop(self._cid, None)
        return code

    def _killed_in_daemon(self) -> bool:
        return self._cid is not None and self._cid not in self._daemon.running

    def _ctrl_c(self) -> None:
        self._interrupt = None
        self._seen.interrupted += 1
        raise KeyboardInterrupt

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        if self._interrupt == "before-answer":
            self._ctrl_c()
        if not self._answers:
            return self._end(self._exit_code)
        if self._ends_at is not None:
            import time

            if time.monotonic() >= self._ends_at:
                return self._end(self._exit_code)
        if self._killed_in_daemon():
            return self._end(KILLED_CONTAINER_EXIT)
        return None

    def wait(self, timeout: float | None = None) -> int:
        import subprocess
        import time

        if self.returncode is not None:
            return self.returncode
        if self._interrupt == "after-answer":
            self._ctrl_c()
        if self._seen.interrupted:
            if self._on_interrupt == "ends":
                return self._end(0)
            if not self._killed_in_daemon():
                # It does not end by itself: the grace runs out at once.
                raise subprocess.TimeoutExpired("docker", timeout or 0)
            return self._end(KILLED_CONTAINER_EXIT)
        deadline = time.monotonic() + 30
        while not self._killed_in_daemon():
            if time.monotonic() > deadline:
                raise AssertionError("the JupyterLab launch was never ended")
            time.sleep(0.02)
        return self._end(KILLED_CONTAINER_EXIT)

    def kill(self) -> None:
        self._end(-9)


@fake(
    boundary="wfc.environments.dev_loop._start_jupyter -- wfc jupyter's docker "
             "run without the terminal, and the JupyterLab it starts",
    preserves="the argv and the client environment the dev loop started it "
              "with, recorded; what the container prints (one stream of lines); "
              "a real HTTP answer on 127.0.0.1 and the argv's published port "
              "at JupyterLab's status address (GET /api/status, answered only "
              "with Authorization: token and the launch's JUPYTER_TOKEN, after "
              "an optional delay; GET /api answered without a token) for the "
              "dev loop's real wait; an end before any answer "
              "with a chosen exit code; Ctrl+C (KeyboardInterrupt) raised "
              "where the dev loop waits, before or after the answer; with a "
              "daemon, the container runs in it with the argv's labels until "
              "it ends or is killed there",
    not_proven="that Docker starts the container, that JupyterLab takes the "
               "token, or that a real Ctrl+C reaches the container",
    backed_by="pm_mvp::tests.integration.test_dev_loop_jupyter_unfaked::"
              "test_a_real_jupyterlab_opens_the_notebook_folder_and_reaches_work",
)
def fake_jupyterlab(monkeypatch, *, prints=(), answers: bool = True,
                    answer_after_s: float = 0.0, exit_code: int = 1,
                    interrupt: str | None = None, on_interrupt: str = "ends",
                    daemon=None, slow_after_s: float | None = None,
                    takes_token: bool = True,
                    ends_after_s: float | None = None) -> FakeJupyterLab:
    """Replace wfc jupyter's launch with a JupyterLab that answers, ends or is interrupted.

    *takes_token* False models another JupyterLab on the port: it answers
    ``/api`` but refuses wfc's token. *ends_after_s* ends an answering
    launch by itself after that many seconds, with *exit_code*.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        prints: The lines the container prints.
        answers: Whether it answers on the host port; False: it ends before
            answering, with *exit_code*.
        answer_after_s: Seconds before it answers.
        exit_code: The exit code of an end before answering.
        interrupt: ``"after-answer"`` (Ctrl+C while the session runs),
            ``"before-answer"`` (while wfc waits for the answer) or None.
        on_interrupt: ``"ends"`` (it ends by itself on Ctrl+C, code 0) or
            ``"stays"`` (it ends only when its container is killed in
            *daemon*).
        daemon: The model daemon (``fake_leftover_daemon``'s) its container
            runs in, or None.
        slow_after_s: The wait before wfc says it is still waiting
            (``dev_loop.JUPYTER_SLOW_SECONDS``, 60 s), shortened; None
            leaves it.

    Returns:
        What the fake saw.
    """
    from wfc.environments import dev_loop

    if slow_after_s is not None:
        monkeypatch.setattr(dev_loop, "JUPYTER_SLOW_SECONDS", slow_after_s)
    if on_interrupt not in ("ends", "stays"):
        raise ValueError(f"on_interrupt must be 'ends' or 'stays', not {on_interrupt!r}")
    if on_interrupt == "stays" and daemon is None:
        raise ValueError("a JupyterLab that stays after Ctrl+C needs a daemon to be killed in")
    seen = FakeJupyterLab()

    def start(argv, env):
        seen.launches.append((list(argv), dict(env)))
        return _FakeJupyterProcess(seen, list(argv), prints=prints, answers=answers,
                                   answer_after_s=answer_after_s, exit_code=exit_code,
                                   interrupt=interrupt, on_interrupt=on_interrupt,
                                   daemon=daemon,
                                   token=(env.get(dev_loop.JUPYTER_TOKEN_VARIABLE)
                                          if takes_token else None),
                                   ends_after_s=ends_after_s)

    monkeypatch.setattr(dev_loop, "_start_jupyter", start)
    return seen


#: The exit code a foreground ``docker run`` returns when its container is killed.
KILLED_CONTAINER_EXIT = 137
#: docker run's exit when it cannot publish a port another process holds.
PORT_TAKEN_EXIT = 125


@fake(
    boundary="wfc.environments.dev_loop._run_subprocess -- the dev loop's "
             "foreground docker run, as a container another window stops",
    preserves="the argv the dev loop built, recorded; its container runs in "
              "the model daemon carrying the argv's labels, and the launch "
              "blocks until that container is killed there, then returns "
              "KILLED_CONTAINER_EXIT",
    not_proven="that a real foreground docker run returns when its container "
               "is killed from another process, or its exact exit code",
    backed_by="pm_mvp::tests.integration.test_close_sessions_docker::"
              "test_close_sessions_closes_the_disconnected_one_then_the_named_one",
)
def block_dev_loop_launch(monkeypatch, daemon, *, timeout_s: float = 30.0) -> list[list[str]]:
    """Make the dev loop's launch run its container in *daemon* until it is killed.

    Args:
        monkeypatch: An active ``pytest.MonkeyPatch``.
        daemon: The model daemon (``fake_leftover_daemon``'s) the container
            starts in.
        timeout_s: How long the launch waits for the kill before it fails
            the test.

    Returns:
        The argv of every launch, appended as each starts.
    """
    import time

    from tests.fixtures.fakes.containers import argv_labels
    from wfc.environments import dev_loop

    launched: list[list[str]] = []

    def _blocking(argv, env=None):
        cid = daemon.start(argv_labels(argv))
        launched.append(list(argv))
        deadline = time.monotonic() + timeout_s
        while cid in daemon.running:
            if time.monotonic() > deadline:
                raise AssertionError("the session's container was never closed")
            time.sleep(0.02)
        return KILLED_CONTAINER_EXIT

    monkeypatch.setattr(dev_loop, "_run_subprocess", _blocking)
    return launched
