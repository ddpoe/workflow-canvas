"""Subsystem test: docker_runner.build sets DOCKER_BUILDKIT=1 and preserves env.

This file and ``tests/test_docker_build_interrupt.py`` (the process group,
the passed-on Ctrl-C and the output sink) fake the build's spawn itself
(``subprocess.Popen``, streaming). All other tests mock the
``wfc.environments.docker`` functions instead.
"""

from __future__ import annotations

import io
import subprocess

import pytest

from tests.fixtures.fakes import fake_docker_build_process

from axiom_annotations import workflow


class _FakePopen:
    """Minimal Popen stand-in: canned output stream + exit code."""

    def __init__(self, returncode: int, output: str = ""):
        self.returncode = returncode
        self.stdout = io.StringIO(output)

    def poll(self):
        return self.returncode


@workflow(
    purpose="docker_runner.build invokes subprocess.Popen with "
            "DOCKER_BUILDKIT=1 merged INTO a copy of os.environ — "
            "caller env vars (PATH, HOME, etc.) survive the merge so the "
            "docker spawn finds binaries and respects HTTP_PROXY/DOCKER_HOST"
)
def test_docker_build_sets_buildkit_env(monkeypatch, tmp_path):
    """Mock subprocess.Popen; assert env kwarg has BuildKit set AND
    preserves a sentinel env var the caller has in os.environ.
    """
    from wfc.environments import docker as docker_runner

    # Plant a sentinel in os.environ so we can verify it survived the merge.
    monkeypatch.setenv("WFC_TEST_SENTINEL", "preserved")

    captured = {}
    fake_docker_build_process(monkeypatch, returncode=0, captured=captured)

    docker_runner.build(tmp_path, "myimage:tag")

    cmd = captured["cmd"]
    assert cmd[:2] == ["docker", "build"]
    assert cmd[cmd.index("-t") + 1] == "myimage:tag"
    assert cmd[-1] == str(tmp_path)

    env = captured["env"]
    assert env is not None, "env kwarg must be passed, not None"
    assert env.get("DOCKER_BUILDKIT") == "1", \
        "DOCKER_BUILDKIT=1 must be set so the dockerfile:1.4 syntax works"
    assert env.get("WFC_TEST_SENTINEL") == "preserved", \
        "caller's env vars must survive the merge (env={...} alone would strip them)"


def test_docker_build_drops_the_provenance_attestation(monkeypatch, tmp_path):
    """The build passes --provenance=false, so BuildKit writes a single image
    manifest with no provenance attestation (and no manifest list around it)."""
    from wfc.environments import docker as docker_runner

    captured = {}
    fake_docker_build_process(monkeypatch, returncode=0, captured=captured)

    docker_runner.build(tmp_path, "myimage:tag")

    cmd = captured["cmd"]
    assert "--provenance=false" in cmd
    assert cmd.index("--provenance=false") < cmd.index(str(tmp_path))


def test_both_builds_ask_for_plain_progress_whatever_the_user_set(
        monkeypatch, tmp_path):
    """The image build and the build to a folder run with
    BUILDKIT_PROGRESS=plain, so the step lines wfc reads keep their shape
    for a user whose own environment sets another progress mode."""
    from wfc.environments import docker as docker_runner

    monkeypatch.setenv("BUILDKIT_PROGRESS", "rawjson")
    image, to_folder = {}, {}
    fake_docker_build_process(monkeypatch, returncode=0, captured=image)
    docker_runner.build(tmp_path, "myimage:tag")
    fake_docker_build_process(monkeypatch, returncode=0, captured=to_folder)
    docker_runner.build(tmp_path, None, target="explicit-list",
                        output_dir=tmp_path / "list")

    assert image["env"]["BUILDKIT_PROGRESS"] == "plain"
    assert to_folder["env"]["BUILDKIT_PROGRESS"] == "plain"
    # No flag of the user's is overridden in the argv: only the environment.
    assert not [arg for arg in image["cmd"] + to_folder["cmd"]
                if arg.startswith("--progress")]


def test_a_build_to_a_folder_whose_path_holds_a_comma_quotes_the_destination(
        monkeypatch, tmp_path):
    """Docker reads --output as comma-separated fields, so a folder such as
    ``C:\\Users\\Doe, Jane\\...`` is passed as one quoted field; a path with
    no comma is passed as it always was."""
    import csv

    from wfc.environments import docker as docker_runner

    def output_arg(folder) -> str:
        captured: dict = {}
        fake_docker_build_process(monkeypatch, returncode=0, captured=captured)
        docker_runner.build(tmp_path, None, target="explicit-list",
                            output_dir=folder)
        cmd = captured["cmd"]
        return cmd[cmd.index("--output") + 1]

    plain = tmp_path / "list"
    assert output_arg(plain) == f"type=local,dest={plain}"

    for folder in (tmp_path / "Doe, Jane" / "list", tmp_path / 'a "b", c'):
        arg = output_arg(folder)
        # Read back as Docker reads it: two fields, the folder whole.
        assert next(csv.reader([arg])) == ["type=local", f"dest={folder}"]


def test_docker_build_raises_runtimeerror_on_nonzero(monkeypatch, tmp_path):
    """Non-zero docker exit must raise RuntimeError with the build-output
    tail surfaced (the real error text, not a wrapped CalledProcessError).
    """
    from wfc.environments import docker as docker_runner

    output = "#4 [2/3] COPY app /app\nCOPY failed: file not found\n"
    fake_docker_build_process(monkeypatch, returncode=1, output=output)

    with pytest.raises(RuntimeError, match="COPY failed"):
        docker_runner.build(tmp_path, "myimage:tag")


@workflow(
    purpose="the spinner's step display parses BuildKit plain-progress "
            "markers — plain and named-stage forms — and ignores "
            "non-marker lines"
)
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("#7 [3/5] RUN pip install matplotlib", (3, 5)),
        ("#7 [stage-1 2/4] COPY . /src", (2, 4)),
        ("#7 0.512 Collecting matplotlib", None),
        ("#7 DONE 1.2s", None),
        ("random noise", None),
    ],
)
def test_parse_build_step(line, expected):
    from wfc.environments.docker import _parse_build_step

    assert _parse_build_step(line) == expected
