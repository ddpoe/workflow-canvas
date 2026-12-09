"""A cancel through the env-build route ends the real ``docker build``.

The canvas starts a real conda env build through its routes: the plan, then
the build with the plan's token. The build's explicit list names one package
on an address no network routes (``192.0.2.1``, TEST-NET-1), so the image's
``micromamba install`` step waits on the download long enough to be
cancelled while it runs. The cancel route sets the build's stop event, which
ends the client as a Ctrl-C does: the interrupt goes to the client's own
process group (``CTRL_BREAK_EVENT`` on Windows, ``SIGINT`` elsewhere), and
only a client that ignores it for :data:`BUILD_INTERRUPT_WAIT_S` has its
process tree terminated.

Afterwards no process of the build is left (no ``docker`` client or
``docker-buildx`` plugin whose command line names the build's context), the
build's ``docker buildx history`` entry leaves ``Running``, the job file says
cancelled and nothing is recorded. Nothing is faked.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

import psutil
import pytest
from axiom_annotations import Step, workflow

from tests.conftest import requires_docker
from tests.fixtures.routes import canvas_client
from tests.integration.test_docker_build_interrupt_docker import (
    _history,
    _running_entry_for,
)
from wfc import layout
from wfc.environments import jobs
from wfc.environments.docker import BUILD_INTERRUPT_WAIT_S

pytestmark = [pytest.mark.integration, requires_docker]

ENV = "cancel-probe"

#: How long the build may take to reach its install step (a cold base pull).
_REACHES_INSTALL_S = 300.0

#: micromamba's line as its downloads begin. Its first connect to the
#: unreachable address then waits about 20 s, and it retries three times.
_TRANSACTION = "Transaction starting"

#: How long the build's history entry may take to leave ``Running`` once the
#: cancel answered (Docker's history reads lag under load).
_ENDS_WITHIN_S = 30.0


def _same_path(text: str, path: Path) -> bool:
    """Say whether a command-line argument names *path* (case-folded on Windows)."""
    try:
        return Path(text).resolve() == path.resolve()
    except (OSError, ValueError):
        return False


def _build_processes(build_dir: Path) -> list[psutil.Process]:
    """The live processes whose command line names the build's context.

    The ``docker build`` client and its ``docker-buildx`` plugin both carry
    the context folder as an argument.
    """
    found = []
    for proc in psutil.process_iter(["cmdline"]):
        cmdline = proc.info.get("cmdline") or ()
        if any(_same_path(part, build_dir) for part in cmdline):
            try:
                if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                    found.append(proc)
            except psutil.Error:
                continue
    return found


def _status(client, build_id: str) -> dict:
    return client.get(f"/api/registry/envs/builds/{build_id}").json()


def _log_tail(client, build_id: str) -> str:
    tail = client.get(f"/api/registry/envs/builds/{build_id}/logs?tail=40").json()
    return "\n".join(tail.get("stdout", []))


def _recorded(project: Path) -> bool:
    path = layout.env_manifest_path(project)
    return path.exists() and ENV in json.loads(
        path.read_text(encoding="utf-8")).get("envs", {})


@workflow(purpose="A real conda env build the canvas started, cancelled through "
                  "the route while its install step runs: the client ends on the "
                  "interrupt passed on to its own process group (CTRL_BREAK on "
                  "Windows) within the wait, no process of the build is left, "
                  "the build's history entry leaves Running, the job file says "
                  "cancelled and nothing is recorded")
def test_cancel_through_the_route_ends_the_real_build(tmp_project, monkeypatch,
                                                      tmp_path):
    """The cancel route leaves no Docker build running."""
    nonce = uuid.uuid4().hex[:12]
    listing = tmp_path / "explicit-list.txt"
    listing.write_text(
        "# platform: linux-64\n@EXPLICIT\n"
        f"https://192.0.2.1/conda-forge/noarch/wfc-cancel-{nonce}-1.0-0.tar.bz2\n",
        newline="\n")
    body = {"name": ENV, "backend": "conda", "from_path": str(listing),
            "no_push": True}
    client = canvas_client(tmp_project, monkeypatch)
    build_dir = layout.env_build_dir(tmp_project, ENV)

    口 = Step(step_num=1, name="Plan and build",
             purpose="The plan's checks pass against the real Docker; the build "
                     "with its token is claimed and runs on the server")
    plan = client.post("/api/registry/envs/plan", json=body).json()
    assert plan["ok"] is True, plan
    started = client.post("/api/registry/envs/build",
                          json={**body, "token": plan["token"]})
    assert started.status_code == 200, started.text
    build_id = started.json()["buildId"]

    口 = Step(step_num=2, name="Wait for the install's download",
             purpose="The build's log tail shows micromamba starting its "
                     "transaction, which waits on the unreachable package; the "
                     "build's client is a live process naming its context")
    deadline = time.monotonic() + _REACHES_INSTALL_S
    status = _status(client, build_id)
    while time.monotonic() < deadline:
        status = _status(client, build_id)
        if (status["state"] != "running"
                or _TRANSACTION in _log_tail(client, build_id)):
            break
        time.sleep(0.5)
    assert status["state"] == "running", (status, _log_tail(client, build_id))
    assert _TRANSACTION in _log_tail(client, build_id), _log_tail(client, build_id)
    time.sleep(2)  # the download is now waiting on its connect
    assert _status(client, build_id)["state"] == "running", _log_tail(client, build_id)
    assert _build_processes(build_dir), (
        f"no live process names the build context {build_dir}: the check "
        "below could not see a leftover build")
    history_ref = None
    if _history() is not None:
        entry = _running_entry_for(build_dir)
        assert entry is not None, (
            f"docker buildx history has no running entry for {build_dir}")
        history_ref = entry["ref"]

    口 = Step(step_num=3, name="Cancel through the route",
             purpose="Answered once the build ended, within the client's "
                     "interrupt wait: the client ended on the interrupt, not "
                     "on the tree's termination")
    began = time.monotonic()
    cancelled = client.post(f"/api/registry/envs/builds/{build_id}/cancel")
    took = time.monotonic() - began
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled", cancelled.json()
    assert cancelled.json()["noop"] is False
    assert took < BUILD_INTERRUPT_WAIT_S, (
        f"the cancel took {took:.1f} s: the client ignored the interrupt and "
        "its tree was terminated")

    口 = Step(step_num=4, name="Nothing of the build is left",
             purpose="No process names the context, the history entry left "
                     "Running, the job file says cancelled, no record")
    assert _build_processes(build_dir) == []
    assert jobs.read_build(tmp_project, build_id).state == jobs.CANCELLED
    assert not _recorded(tmp_project)
    if history_ref is not None:
        short = history_ref.rsplit("/", 1)[-1]
        deadline = time.monotonic() + _ENDS_WITHIN_S
        state = "Running"
        while time.monotonic() < deadline:
            rows = {row["ref"].rsplit("/", 1)[-1]: row for row in _history() or []}
            state = rows[short]["status"] if short in rows else "<no record>"
            if state != "Running":
                break
            time.sleep(1)
        assert state != "Running", (
            f"the build's history entry is still Running {_ENDS_WITHIN_S:.0f} s "
            "after the cancel: the build was orphaned")
