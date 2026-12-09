"""An env registration's host and a ``docker build`` held until the test releases it.

``live_conda`` puts a conda env named ``ENV`` on the host and answers its two
capture calls (``conda info --base``, ``conda list --explicit``) and the image
inspects through the subprocess fake; git runs for real. ``held_build`` is a
``docker build`` that streams two lines, then waits until the test releases
it or the build's stop event is set, raising ``BuildInterruptedError`` as the
real client does. ``set_registry_base`` sets and commits a registry base. The
register-env tests, the env-build route tests, the push-name tests and the
wfc-mcp register tools share them.

Pins: the conda and docker command lines (faked at their subprocess
boundary) and the build (faked at ``wfc.environments.docker.build`` through
``stub_docker_build``). Does not prove: anything about a real conda or Docker.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from tests.fixtures.fakes import (
    canned_process,
    fake_subprocess_run,
    real_subprocess_run,
    stub_host_conda_platform,
)
from wfc import layout
from wfc.environments.docker import BuildInterruptedError

ENV = "tools"
CONDA_LIST = ("@EXPLICIT\n"
              "https://conda.anaconda.org/conda-forge/linux-64/"
              "python-3.11.0-h.conda#0a\n")
# What the faked daemon answers `docker image inspect --format <f>` with.
INSPECT = {"{{.Id}}": "sha256:" + "c" * 64 + "\n",
           "{{json .}}": json.dumps({"RootFS": {"Layers": ["sha256:" + "1" * 64]},
                                     "Config": {"Env": ["PATH=/usr/bin"],
                                                "User": "", "WorkingDir": "/"}})}
#: The lines ``held_build`` streams: two before it holds, the third once released.
HELD_BUILD_LINES = ["#5 [2/3] RUN micromamba install --file explicit-list.txt",
                    "#5 1.2 Downloading numpy",
                    "#6 exporting to image"]


def live_conda(monkeypatch, tmp_path: Path) -> Path:
    """A conda env ``ENV`` on the host, its two capture calls answered by a fake.

    Args:
        monkeypatch: The test's monkeypatch, for the registered fakes.
        tmp_path: A folder to hold the fake conda root.

    Returns:
        The conda root.
    """
    conda_root = tmp_path / "conda"
    (conda_root / "envs" / ENV / "conda-meta").mkdir(parents=True)

    def host(cmd, *args, **kwargs):
        if cmd[:3] == ["conda", "info", "--base"]:
            return canned_process(stdout=f"{conda_root}\n")(cmd)
        if cmd[:3] == ["conda", "list", "--explicit"]:
            return canned_process(stdout=CONDA_LIST)(cmd)
        if cmd[:3] == ["docker", "image", "inspect"]:
            return canned_process(stdout=INSPECT[cmd[cmd.index("--format") + 1]])(cmd)
        if cmd[0] in ("conda", "docker"):
            raise AssertionError(f"unexpected call {cmd}")
        return real_subprocess_run(cmd, *args, **kwargs)

    fake_subprocess_run(monkeypatch, host)
    stub_host_conda_platform(monkeypatch, "linux-64")
    return conda_root


def held_build(release: threading.Event):
    """A ``docker build`` that streams two lines, then waits for *release* or its stop.

    Args:
        release: Set by the test to let the build finish.

    Returns:
        The build function to install with ``stub_docker_build``.
    """
    def build(build_dir, tag, labels=None, *, sink=None, stop=None, **_controls):
        sink(HELD_BUILD_LINES[0])
        sink(HELD_BUILD_LINES[1])
        while not release.is_set():
            if stop is not None and stop.is_set():
                raise BuildInterruptedError(client_ended=True)
            time.sleep(0.02)
        sink(HELD_BUILD_LINES[2])
    return build


#: The registry base ``set_registry_base`` sets by default.
REGISTRY_BASE = "ghcr.io/lab/tools"


def set_registry_base(project: Path, base: str = REGISTRY_BASE) -> None:
    """Set the project's registry base through production code and commit it.

    Args:
        project: A ``wfc init`` project (a git repository).
        base: The registry base.
    """
    from wfc.persistence import set_registry_url

    config = set_registry_url(project, base)
    for args in (("add", "--", config.relative_to(project).as_posix()),
                 ("commit", "-q", "-m", "set the registry base")):
        subprocess.run(["git", *args], cwd=project, check=True,
                       capture_output=True, text=True)


def env_recorded(root: Path) -> bool:
    """Whether the project's env manifest records ``ENV``."""
    path = layout.env_manifest_path(root)
    return path.exists() and ENV in json.loads(
        path.read_text(encoding="utf-8")).get("envs", {})


def registrations_opened(root: Path) -> int:
    """How many registrations of ``ENV`` opened a log (each writes its header)."""
    log_dir = layout.register_env_log_dir(root)
    header = f"wfc register-env {ENV}, started"
    return sum(line.count(header)
               for log in log_dir.glob("*.log")
               for line in log.read_text(encoding="utf-8").splitlines())
