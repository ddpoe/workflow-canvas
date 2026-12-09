"""A stop event set from another thread ends a real ``docker build``.

The canvas runs an env build on a thread and cancels it by setting the
build's stop event. This drives a real sleeping build on a worker thread,
sets the event once the build's history entry is running, and checks the
build raised ``BuildInterruptedError`` with the client ended on the
interrupt, and that the history entry leaves ``Running``: no Docker build is
left behind. Nothing is faked.
"""

from __future__ import annotations

import threading
import time
import uuid

import pytest
from axiom_annotations import workflow

from tests.conftest import requires_docker
from tests.integration.test_docker_build_interrupt_docker import (
    _ENDS_WITHIN_S,
    _history,
    _running_entry_for,
)
from wfc.environments import docker as docker_runner
from wfc.environments.docker import BuildInterruptedError

pytestmark = [pytest.mark.integration, requires_docker]


@workflow(purpose="A stop event set while a real build sleeps ends it: the build "
                  "raises BuildInterruptedError with the client ended, and its "
                  "history entry leaves Running, so no Docker build is left")
def test_a_stop_event_cancels_a_real_build(tmp_path):
    if _history() is None:
        pytest.skip("docker buildx history is not available on this daemon")
    nonce = uuid.uuid4().hex[:12]
    context = tmp_path / f"wfc-stop-{nonce}"
    context.mkdir()
    (context / "Dockerfile").write_text(
        f"FROM alpine:3.20\nRUN echo {nonce} && sleep 150\n", newline="\n")

    stop = threading.Event()
    outcome: dict = {}

    def run() -> None:
        try:
            docker_runner.build(context, f"local/wfc-stop-{nonce}:_wfc-build",
                                stop=stop, spinner=False)
            outcome["finished"] = True
        except BuildInterruptedError as exc:
            outcome["interrupted"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    found = None
    deadline = time.monotonic() + 120
    while found is None and time.monotonic() < deadline and worker.is_alive():
        found = _running_entry_for(context)
        time.sleep(0.5)
    assert found is not None, "the build never showed as running"
    time.sleep(3)  # let the RUN step start sleeping
    stop.set()
    worker.join(timeout=60)

    assert not worker.is_alive(), "the build did not end on the stop event"
    caught = outcome.get("interrupted")
    assert caught is not None, f"the build did not raise on the stop: {outcome}"
    assert caught.client_ended is True
    short = found["ref"].rsplit("/", 1)[-1]
    status = "Running"
    deadline = time.monotonic() + _ENDS_WITHIN_S
    while time.monotonic() < deadline:
        rows = {row["ref"].rsplit("/", 1)[-1]: row for row in _history() or []}
        status = rows[short]["status"] if short in rows else "<no record>"
        if status != "Running":
            break
        time.sleep(1)
    assert status != "Running", "the build is still running after the stop"
