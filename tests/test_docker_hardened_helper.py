"""The hardened Docker helper: one flag set and a run call.

The tests drive canned ``docker`` results through the subprocess fake and
read the argv the helper built; no daemon is reached.
"""

from __future__ import annotations

import subprocess

import pytest

from tests.fixtures.fakes import fake_subprocess_run, refusing_process
from wfc.environments import docker as docker_runner

_IMAGE = "docker.io/library/alpine@sha256:" + "a" * 64

#: Every hardened container carries these, whatever the call.
_ALWAYS = ["--read-only", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges"]


def _recording(results: dict[str, subprocess.CompletedProcess] | None = None):
    """Return a handler that records each docker argv and answers per verb.

    Args:
        results: A canned result per docker verb (``"run"``, ``"rm"``); a
            verb not named exits 0 with no output.

    Returns:
        ``(calls, handler)``: the list the argv lands in, and the handler
        for :func:`fake_subprocess_run`.
    """
    calls: list[list[str]] = []

    def handler(cmd, *args, **kwargs):
        calls.append(list(cmd))
        canned = (results or {}).get(cmd[1])
        if canned is not None:
            return subprocess.CompletedProcess(cmd, canned.returncode,
                                               canned.stdout, canned.stderr)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return calls, handler


def _flags_of(argv: list[str], image: str) -> list[str]:
    """Return the options between the verb and the image in *argv*."""
    return argv[2:argv.index(image)]


@pytest.mark.parametrize("network", [False, True], ids=["network-off", "network-on"])
def test_run_hardened_argv_carries_the_flag_set_and_opt_in_network(
        monkeypatch, network):
    """``docker run --rm`` carries the hardened flags, mounts nothing, and
    has ``--network none`` unless the caller asks for the network."""
    calls, handler = _recording({"run": subprocess.CompletedProcess(
        [], 0, "pkg 1.0\n", "")})
    fake_subprocess_run(monkeypatch, handler, only="docker")

    out = docker_runner.run_hardened(_IMAGE, ["pip", "list"], network=network)

    assert out == "pkg 1.0\n"
    [argv] = calls
    assert argv[:3] == ["docker", "run", "--rm"]
    assert argv[-3:] == [_IMAGE, "pip", "list"]
    flags = _flags_of(argv, _IMAGE)
    for flag in _ALWAYS:
        assert flag in flags
    assert ("--network" in flags) is not network
    if not network:
        assert flags[flags.index("--network") + 1] == "none"
    assert not {"-v", "--volume", "--mount"} & set(flags)


def test_a_bare_image_id_is_a_pinned_ref(monkeypatch):
    """A locally built image's ID, ``sha256:<64 hex>``, is content-addressed
    and is what both image stores resolve; run_hardened hands it to Docker
    as is."""
    image_id = "sha256:" + "b" * 64
    calls, handler = _recording()
    fake_subprocess_run(monkeypatch, handler, only="docker")

    docker_runner.run_hardened(image_id, ["true"])

    [argv] = calls
    assert argv[1] == "run"
    assert argv[-2:] == [image_id, "true"]


@pytest.mark.parametrize("image", [
    "docker.io/library/alpine:3.20",
    "docker.io/library/alpine",
    "docker.io/library/alpine@sha256:abc",
    "sha256:abc",
])
def test_a_ref_without_a_digest_is_refused_before_docker(monkeypatch, image):
    """A tag-only (or malformed digest) ref is refused naming the ref, and
    Docker is never called."""
    fake_subprocess_run(monkeypatch, refusing_process("docker must not run"),
                        only="docker")

    with pytest.raises(ValueError, match="digest-pinned"):
        docker_runner.run_hardened(image, ["true"])
