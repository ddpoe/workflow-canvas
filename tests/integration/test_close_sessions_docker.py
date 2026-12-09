"""``wfc close-sessions`` against the real daemon and the real process table.

Two real containers carry this (temporary) project's session labels: one
whose owner names a pid no process has (its wfc command has ended), and one
owned by this test process, started as a session is, by a foreground
``docker run`` this test waits on. ``--disconnected --yes`` closes the first
only; the second's id then closes it, and its foreground ``docker run``
returns. Every container here is the test's own; it stops only those.
Nothing is faked. The containers run with no window of their own.
"""

from __future__ import annotations

import os
import subprocess
import time

import psutil
import pytest
from axiom_annotations import Step, workflow

from tests.conftest import requires_docker
from wfc.cli import cli_main
from wfc.environments import PROJECT_LABEL, project_label, session_labels
from wfc.environments.containers import SESSION_OWNER_LABEL, creator_label

pytestmark = [pytest.mark.integration, requires_docker]

_IMAGE = "alpine:3.20"


def _docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)


def _flags(labels: dict[str, str]) -> list[str]:
    return [f for k, v in labels.items() for f in ("--label", f"{k}={v}")]


def _running(container_id: str) -> bool:
    run = _docker("inspect", "--format", "{{.State.Running}}", container_id)
    return run.returncode == 0 and run.stdout.strip() == "true"


def _gone_pid() -> int:
    """A pid no process has."""
    pid = 4_000_000
    while psutil.pid_exists(pid):
        pid += 4
    return pid


def _owned_by(project, owner: str) -> list[str]:
    run = _docker("ps", "--quiet", "--no-trunc",
                  "--filter", f"label={PROJECT_LABEL}={project_label(project)}",
                  "--filter", f"label={SESSION_OWNER_LABEL}={owner}")
    return run.stdout.split()


@workflow(purpose="X4 for real: --disconnected --yes closes the real session "
                  "container whose owner is gone and leaves the one this process "
                  "owns; that one's id then closes it, and its foreground docker "
                  "run returns")
def test_close_sessions_closes_the_disconnected_one_then_the_named_one(tmp_project):
    me = psutil.Process(os.getpid())
    mine = creator_label(me.pid, me.create_time())
    gone = creator_label(_gone_pid(), time.time() - 600)

    口 = Step(step_num=1, name="Two real sessions",
             purpose="A disconnected one (detached) and a connected one (a "
                     "foreground docker run this test owns)")
    run = _docker("run", "-d", "--rm",
                  *_flags(session_labels(tmp_project, verb="shell", owner=gone,
                                         env="probe-env")),
                  _IMAGE, "sleep", "300")
    assert run.returncode == 0, run.stderr
    disconnected = run.stdout.strip()
    foreground = subprocess.Popen(
        ["docker", "run", "--rm",
         *_flags(session_labels(tmp_project, verb="shell", owner=mine, env="probe-env")),
         _IMAGE, "sleep", "300"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    connected = ""
    try:
        deadline = time.monotonic() + 60
        while not connected and time.monotonic() < deadline:
            connected = next(iter(_owned_by(tmp_project, mine)), "")
            time.sleep(0.5)
        assert connected, "the connected session never started"

        口 = Step(step_num=2, name="--disconnected --yes",
                 purpose="Closes the disconnected session only")
        assert cli_main(["close-sessions", "--disconnected", "--yes"]) == 0
        assert not _running(disconnected) and _running(connected)

        口 = Step(step_num=3, name="The connected one's id",
                 purpose="Closes it; its foreground docker run returns")
        assert cli_main(["close-sessions", connected[:8], "--yes"]) == 0
        assert foreground.wait(timeout=60) != 0
        assert not _running(connected)
    finally:
        _docker("kill", *[c for c in (disconnected, connected) if c])
        if foreground.poll() is None:
            foreground.kill()
