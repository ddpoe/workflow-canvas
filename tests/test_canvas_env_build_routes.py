"""The env-build routes: plan, build with the token, read, cancel, the log.

Builds run the production core (``wfc.environments.register_env``) on a
thread of the canvas server, over a live conda env whose capture is faked at
its subprocess boundary (as ``tests/test_register_env_core.py`` does). The
``docker build`` is faked at ``wfc.environments.docker.build`` by a build
that streams lines, then waits until the test releases it or the build's
stop event is set (raising ``BuildInterruptedError`` as the real client
does); both fakes are ``tests/fixtures/env_builds.py``'s. Docker readiness
is stubbed ready. A build a restart cut off is a job file claimed by a process that has since exited.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

from axiom_annotations import Step, workflow

from tests.fixtures.env_builds import (
    ENV,
    HELD_BUILD_LINES,
    env_recorded,
    held_build,
    live_conda,
    registrations_opened,
)
from tests.fixtures.fakes import stub_docker_build, stub_readiness_probes
from tests.fixtures.routes import canvas_client
from wfc import layout
from wfc.canvas import state
from wfc.environments import jobs

BODY = {"name": ENV, "spec": f"conda:{ENV}"}


def _setup(tmp_project, monkeypatch, tmp_path_factory) -> tuple:
    live_conda(monkeypatch, tmp_path_factory.mktemp("host"))
    release = threading.Event()
    stub_docker_build(monkeypatch, held_build(release))
    stub_readiness_probes(monkeypatch, git=None, docker="ok")
    return canvas_client(tmp_project, monkeypatch), release


def _ended(client, build_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/registry/envs/builds/{build_id}").json()
        if body["state"] not in ("starting", "running"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"build {build_id} did not end: {body}")


def _events(text: str) -> list[dict]:
    return [json.loads(line[len("data: "):]) for line in text.splitlines()
            if line.startswith("data: ")]


@workflow(purpose="An env built from the canvas: the plan gives its checks and a "
                  "token, the build with the token runs on the server and says "
                  "its current step, the log tail and the live stream read the "
                  "registration's log, and the build ends done with its image "
                  "recorded")
def test_plan_build_follow_and_finish(tmp_project, monkeypatch, tmp_path_factory):
    client, release = _setup(tmp_project, monkeypatch, tmp_path_factory)

    口 = Step(step_num=1, name="Plan", purpose="Checks only, and a token")
    plan = client.post("/api/registry/envs/plan", json=BODY).json()
    assert plan["ok"] is True and len(plan["token"]) == 64
    assert [c["name"] for c in plan["checks"]] == [
        "name", "arguments", "existing env", "registry name", "running build",
        "docker"]
    assert not layout.env_builds_dir(tmp_project).exists()

    口 = Step(step_num=2, name="Build with the token",
             purpose="Answered once the build is claimed; it runs on a thread")
    started = client.post("/api/registry/envs/build",
                          json={**BODY, "token": plan["token"]})
    assert started.status_code == 200, started.text
    build = started.json()
    assert jobs.is_build_id(build["buildId"]) and build["state"] == "running"
    assert build["startedBy"] == "the canvas" and build["existing"] is False
    deadline = time.monotonic() + 10
    while client.get(f"/api/registry/envs/builds/{build['buildId']}"
                     ).json()["step"] is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert client.get(f"/api/registry/envs/builds/{build['buildId']}").json()[
        "step"] == "step 2/3: RUN micromamba install --file explicit-list.txt"

    口 = Step(step_num=3, name="Follow the log",
             purpose="The tail in the run logs route's shape; the stream until "
                     "the build ends, released while it streams")
    tail = client.get(f"/api/registry/envs/builds/{build['buildId']}/logs?tail=50").json()
    assert tail["status"] == "running" and tail["stderr"] == []
    assert any(line.endswith(f"| {HELD_BUILD_LINES[1]}") for line in tail["stdout"])
    threading.Timer(0.5, release.set).start()
    streamed = client.get(f"/api/registry/envs/builds/{build['buildId']}/stream-logs")
    events = _events(streamed.text)
    assert events[-1] == {"type": "terminal", "status": "done"}
    assert any(e.get("data", "").endswith(f"| {HELD_BUILD_LINES[2]}") for e in events)

    口 = Step(step_num=4, name="The build ended done",
             purpose="The image recorded; the job file says so")
    done = _ended(client, build["buildId"])
    assert done["state"] == "done" and done["container"].startswith("docker://local/")
    assert env_recorded(tmp_project)
    listed = client.get("/api/registry/envs/builds").json()["builds"]
    assert [b["buildId"] for b in listed] == [build["buildId"]]


@workflow(purpose="A build carries its plan's token and may name its own id: no "
                  "token and a stale token are refused, writing nothing; an id "
                  "in another form is refused; a repeated id returns the build "
                  "and starts nothing, also after the server forgot it")
def test_token_refusals_and_caller_chosen_ids(tmp_project, monkeypatch,
                                              tmp_path_factory):
    client, release = _setup(tmp_project, monkeypatch, tmp_path_factory)

    口 = Step(step_num=1, name="No token, a stale token, a foreign id",
             purpose="Refused before anything is written")
    missing = client.post("/api/registry/envs/build", json=BODY)
    assert missing.status_code == 400 and missing.json()["kind"] == "token_missing"
    stale = client.post("/api/registry/envs/build", json={**BODY, "token": "0" * 64})
    assert stale.status_code == 409 and stale.json()["kind"] == "token_stale"
    foreign = client.post("/api/registry/envs/build",
                          json={**BODY, "token": "x", "build_id": "not-a-build"})
    assert foreign.status_code == 400 and foreign.json()["kind"] == "invalid_build_id"
    assert not layout.env_builds_dir(tmp_project).exists()

    口 = Step(step_num=2, name="A repeated id",
             purpose="The first starts the build; a repeat, and a repeat after "
                     "the server's table is gone (a restart), return it")
    token = client.post("/api/registry/envs/plan", json=BODY).json()["token"]
    build_id = jobs.new_build_id()
    first = client.post("/api/registry/envs/build",
                        json={**BODY, "token": token, "build_id": build_id}).json()
    assert first["buildId"] == build_id and first["existing"] is False
    again = client.post("/api/registry/envs/build",
                        json={**BODY, "token": token, "build_id": build_id}).json()
    assert again["buildId"] == build_id and again["existing"] is True
    held = state._env_builds.get(build_id)
    state._env_builds.reset()
    after = client.post("/api/registry/envs/build",
                        json={**BODY, "token": token, "build_id": build_id}).json()
    assert after["existing"] is True and after["state"] == "running"
    assert after["thisServer"] is False
    assert len(jobs.list_builds(tmp_project)) == 1
    assert registrations_opened(tmp_project) == 1
    release.set()
    held.ended.wait(20)


@workflow(purpose="One build per env name: while a build runs, the plan and the "
                  "build of the same name are refused naming it; a cancel stops "
                  "it with nothing recorded, and a second cancel has nothing "
                  "to stop")
def test_one_build_per_name_and_cancel(tmp_project, monkeypatch, tmp_path_factory):
    client, _release = _setup(tmp_project, monkeypatch, tmp_path_factory)
    token = client.post("/api/registry/envs/plan", json=BODY).json()["token"]
    first = client.post("/api/registry/envs/build",
                        json={**BODY, "token": token}).json()

    口 = Step(step_num=1, name="A second build of the name",
             purpose="The plan says so; the build route refuses it")
    plan = client.post("/api/registry/envs/plan", json=BODY).json()
    assert plan["ok"] is False and plan["refusal"] == "build_running"
    assert plan["running"]["buildId"] == first["buildId"]
    second = client.post("/api/registry/envs/build",
                         json={**BODY, "token": plan["token"]})
    assert second.status_code == 409 and second.json()["kind"] == "build_running"
    assert second.json()["running"]["buildId"] == first["buildId"]
    assert "the canvas" in second.json()["message"]
    assert first["buildId"] not in second.json()["message"] + plan["message"]

    口 = Step(step_num=2, name="Cancel it",
             purpose="A cancel that outlasts its wait says the stop was asked; "
                     "the route's answers once the build ended; nothing recorded")
    from wfc.canvas import env_builds

    asked, noop = env_builds.cancel_env_build(tmp_project, first["buildId"], wait_s=0)
    assert noop is False and asked.state == "running"
    asked_message = asked.as_json()["message"]
    assert asked_message.startswith("The stop was asked, but the build "
                                    "has not ended after 0 s.")
    # What the user sees if the canvas exits first: the build reads interrupted, and
    # prune-envs stops the Docker build it left running.
    assert "reads interrupted" in asked_message and "prune-envs" in asked_message
    cancelled = client.post(f"/api/registry/envs/builds/{first['buildId']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled"
    assert client.get(f"/api/registry/envs/builds/{first['buildId']}/stream-logs"
                      "?tail=-1").status_code == 422
    assert "/api/" not in client.post("/api/registry/envs/build",
                                      json={**BODY, "name": "x"}).json()["hint"]
    assert not env_recorded(tmp_project)
    again = client.post(f"/api/registry/envs/builds/{first['buildId']}/cancel").json()
    assert again["noop"] is True and again["state"] == "cancelled"
    events = _events(client.get(
        f"/api/registry/envs/builds/{first['buildId']}/stream-logs").text)
    assert events[-1]["type"] == "terminal" and events[-1]["status"] == "cancelled"


def test_docker_not_ready_is_refused_in_the_terminal_s_words(tmp_project, monkeypatch):
    from wfc.execution import not_ready_text, readiness

    client = canvas_client(tmp_project, monkeypatch)
    stub_readiness_probes(monkeypatch, git=None, docker="fail")
    said = not_ready_text(readiness.check_docker(), one_line=True)
    assert said.startswith("This project isn't ready to run — ")
    assert said.endswith("Run `wfc doctor` to see all run-readiness checks.")

    plan = client.post("/api/registry/envs/plan", json=BODY).json()
    assert plan["ok"] is False and plan["message"] == said
    assert plan["checks"][-1] == {"name": "docker", "ok": False, "message": said}


@workflow(purpose="A build a restart cut off reads interrupted, nothing recorded, "
                  "and blocks no new build of the name; a build another process "
                  "runs cannot be cancelled here; an unknown id is not found")
def test_an_interrupted_build_and_builds_elsewhere(tmp_project, monkeypatch):
    client = canvas_client(tmp_project, monkeypatch)
    stub_readiness_probes(monkeypatch, git=None, docker="ok")

    口 = Step(step_num=1, name="A build whose process is gone",
             purpose="Claimed by a process that then exited, as a canvas "
                     "restart leaves one")
    subprocess.run([sys.executable, "-c",
                    "import sys; from pathlib import Path; "
                    "from wfc.environments import jobs; "
                    "print(jobs.claim_build(Path(sys.argv[1]), name=sys.argv[2], "
                    "source='conda:x', started_by='the canvas').id)",
                    str(tmp_project), ENV], check=True, capture_output=True)
    (job,) = jobs.list_builds(tmp_project)
    read = client.get(f"/api/registry/envs/builds/{job.id}").json()
    assert read["state"] == "interrupted" and "nothing was recorded" in read["message"]
    assert client.post("/api/registry/envs/plan", json=BODY).json()["ok"] is True
    assert client.post(f"/api/registry/envs/builds/{job.id}/cancel").json()["noop"]

    口 = Step(step_num=2, name="A build another process runs",
             purpose="This test process claims it, as wfc register-env would")
    other = jobs.claim_build(tmp_project, name="other", source="conda:other",
                             started_by="wfc register-env")
    refused = client.post(f"/api/registry/envs/builds/{other.id}/cancel")
    assert refused.status_code == 409 and refused.json()["kind"] == "build_not_here"
    assert client.get(f"/api/registry/envs/builds/{jobs.new_build_id()}"
                      ).status_code == 404
