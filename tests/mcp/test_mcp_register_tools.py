"""The register tools against the real app: module, method, sample and env (US-2).

Each tool is called through the SDK's in-memory client
(``tests/mcp/harness.py``) against the real canvas app. Env builds run the
production core on a server thread over a live conda env whose capture is
faked at its subprocess boundary, with ``docker build`` faked by a build
that holds until the test releases it, as the env-build route tests do
(``tests/test_canvas_env_build_routes.py``).
"""

from __future__ import annotations

import dataclasses
import shutil
import threading
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.env_builds import (
    ENV,
    env_recorded,
    held_build,
    live_conda,
    registrations_opened,
)
from tests.fixtures.fakes import stub_docker_build, stub_readiness_probes
from tests.fixtures.routes import canvas_client, sample_source_dir
from tests.mcp.harness import WrappedCanvas, call_tools, text_of
from wfc.canvas import env_builds, state
from wfc.environments import jobs
from wfc.mcp.calls import Limits
from wfc.mcp.tools.register import ENV_PLAN_PATH
from wfc.mcp.tools.runs import env_cancel_text

METHOD = "transform"
ENV_BUILD = "/api/registry/envs/build"


def _held(root) -> list:
    """The builds the server's table holds, found through the project's job files."""
    found = (state._env_builds.get(job.id) for job in jobs.list_builds(root))
    return [build for build in found if build is not None]


@pytest.fixture
def building(served, monkeypatch, tmp_path_factory):
    """``served``, a live conda env and a held docker build; ``(app, root, release, held)``.

    ``held`` collects builds a restart dropped from the server's table, so
    the fixture still waits for their threads.
    """
    app, root = served
    live_conda(monkeypatch, tmp_path_factory.mktemp("host"))
    release = threading.Event()
    stub_docker_build(monkeypatch, held_build(release))
    stub_readiness_probes(monkeypatch, git=None, docker="ok")
    held: list = []
    yield app, root, release, held
    release.set()
    for build in held + _held(root):
        build.ended.wait(20)


@workflow(purpose="register_module then register_method: the method's call without a token "
                  "shows the plan and its token, writing nothing; with the token it registers; "
                  "a token whose plan changed, and a module already registered, are refused "
                  "writing nothing")
def test_register_a_module_and_a_method_through_its_plan(served, tmp_path_factory):
    app, root = served
    source = tmp_path_factory.mktemp("elsewhere") / METHOD
    shutil.copytree(Path(__file__).resolve().parents[1] / "fixtures" / "methods" / METHOD,
                    source)
    method = {"directory": str(source), "module": "mod"}

    Step(step_num=1, name="Register the module, then plan the method",
         purpose="The plan names v1 and carries a token; nothing is registered yet")
    module, plan, again = call_tools(app, root, [
        ("register_module", {"name": "mod", "description": "transforms"}),
        ("register_method", method),
        ("register_module", {"name": "mod"})])
    assert text_of(module) == "Module mod is registered."
    assert not plan.is_error, text_of(plan)
    token = text_of(plan).split('token="')[1].split('"')[0]
    assert "Nothing was written yet" in text_of(plan)
    assert again.is_error
    assert "- name available: already registered as mod" in text_of(again)

    Step(step_num=2, name="A changed script makes the token stale; the fresh one registers",
         purpose="The canvas refuses the stale plan; the token of a new plan applies it")
    script = source / f"{METHOD}.py"
    script.write_text(script.read_text(encoding="utf-8") + "\n# v2\n", encoding="utf-8")
    stale, fresh = call_tools(app, root, [("register_method", {**method, "token": token}),
                                      ("register_method", method)])
    assert stale.is_error
    fresh_token = text_of(fresh).split('token="')[1].split('"')[0]
    (applied,) = call_tools(app, root, [("register_method", {**method, "token": fresh_token})])
    assert not applied.is_error, text_of(applied)
    assert f"mod/{METHOD}" in text_of(applied)


@workflow(purpose="register_sample registers a folder of files; a folder with nothing in it "
                  "is refused in the canvas's words")
def test_register_sample_registers_a_folder_or_passes_the_canvas_refusal(served):
    app, root = served
    plate = sample_source_dir(root) / "plate"
    plate.mkdir(parents=True)
    (plate / "a.csv").write_text("id\n1\n", encoding="utf-8")
    empty = sample_source_dir(root) / "empty"
    empty.mkdir()
    done, refused = call_tools(app, root, [
        ("register_sample", {"name": "plate", "source": str(plate), "description": "plate 3"}),
        ("register_sample", {"name": "empty", "source": str(empty)})])
    assert text_of(done) == "Sample plate is registered."
    assert refused.is_error and "empty" in text_of(refused)


@workflow(purpose="register_env plans the build, starts it under an id wfc-mcp minted and "
                  "waits for it to end; a second build of the name while one runs is refused "
                  "at the plan, starting nothing; cancel with the build id stops it")
def test_register_env_builds_waits_and_cancel_stops_a_build(building):
    app, root, release, _held = building

    Step(step_num=1, name="A build that ends inside the wait",
         purpose="Released after 1 s; the result says it is done")
    threading.Timer(1.0, release.set).start()
    (built,) = call_tools(app, root, [("register_env", {"name": ENV, "spec": f"conda:{ENV}",
                                                    "wait_seconds": 30})])
    assert not built.is_error, text_of(built)
    build_id = text_of(built).split()[2]
    assert jobs.is_build_id(build_id)
    assert f"Env build {build_id} started." in text_of(built)
    assert "still running" not in text_of(built) and env_recorded(root)
    release.clear()

    Step(step_num=2, name="A second build while one runs; cancel the first",
         purpose="The plan's running-build check refuses the second, its text shown once; "
                 "cancel stops the first")
    first, second = call_tools(app, root, [
        ("register_env", {"name": ENV, "spec": f"conda:{ENV}", "force": True}),
        ("register_env", {"name": ENV, "spec": f"conda:{ENV}", "force": True})])
    running = text_of(first).split()[2]
    (cancelled,) = call_tools(app, root, [("cancel", {"id": running})])
    assert second.is_error
    assert "register_env wrote nothing: the canvas's checks failed." in text_of(second)
    (check,) = [line for line in text_of(second).splitlines()
                if line.startswith("- running build: ")]
    # The plan's message is this check's own text: the refusal prints it once.
    said = check.removeprefix("- running build: ")
    assert text_of(second).count(said) == 1, text_of(second)
    assert text_of(cancelled).startswith(f"Env build {running} is cancelled: it was stopped.")


def test_cancel_of_a_build_still_stopping_says_it_is_stopping(building):
    app, root, _release, _held = building
    (started,) = call_tools(app, root, [("register_env", {"name": ENV, "spec": f"conda:{ENV}"})])
    build_id = text_of(started).split()[2]
    # The cancel route's answer for a build not ended within its wait (here none).
    view, noop = env_builds.cancel_env_build(root, build_id, wait_s=0)
    text = env_cancel_text(build_id, view.as_json(noop=noop))
    assert text.startswith(f"Env build {build_id} is stopping."), text
    assert "is cancelled" not in text and "State: running" in text
    # The headline and the route's message do not say the stop was asked twice.
    assert text.lower().count("the stop was asked") == 1, text


def test_cancel_of_a_build_that_ended_on_its_own_says_how_it_ended(building):
    app, root, release, _held = building
    release.set()
    (built,) = call_tools(app, root, [("register_env", {"name": ENV, "spec": f"conda:{ENV}",
                                                    "wait_seconds": 30})])
    build_id = text_of(built).split()[2]
    view = env_builds.build_view(root, build_id)
    assert view.state == jobs.DONE
    # The cancel route's answer when the build ended within the cancel's wait, before the
    # stop took effect: the state it ended in, and noop false (the stop was set).
    for state in (jobs.DONE, jobs.FAILED, jobs.INTERRUPTED):
        text = env_cancel_text(build_id, dataclasses.replace(view, state=state)
                               .as_json(noop=False))
        assert text.startswith(f"Env build {build_id} had ended ({state}) before the stop "
                               f"took effect: nothing was stopped."), text
        assert f"State: {state}" in text, text


@workflow(purpose="A register_env whose canvas goes down while the call waits for the build "
                  "it started says it started, says the wait failed, and gives one piece of "
                  "advice: start the canvas, then follow the id with status, and do not call "
                  "register_env again")
def test_a_register_env_wait_that_fails_after_the_start_keeps_the_build_id(building):
    app, root, _release, _held = building
    wrapped = WrappedCanvas(app, down_after={ENV_BUILD})
    (started,) = call_tools(wrapped, root, [("register_env", {"name": ENV,
                                                          "spec": f"conda:{ENV}",
                                                          "wait_seconds": 5})])
    text = text_of(started)
    assert started.is_error
    (job,) = jobs.list_builds(root)
    before, down, after = text.partition("The canvas is not running")
    assert down, text
    assert f"Env build {job.id} started." in before, text
    assert after.index("start_canvas") < after.index(f"status with {job.id}"), text
    assert "Do not call register_env again." in after, text
    assert "try again" not in text.lower(), text


#: The plan's own limit (1 s) runs out inside the call's deadline (3 s).
PLAN_TIMES_OUT = Limits(connect=1.0, read=1.0, long=1.0, other=1.0, margin=2.0)
#: The call's deadline (1 s) passes inside the plan's own limit (3 s).
DEADLINE_PASSES = Limits(connect=1.0, read=3.0, long=3.0, other=3.0, margin=-2.0)


@pytest.mark.parametrize(("limits", "said"), [
    (PLAN_TIMES_OUT, f"The canvas did not answer POST {ENV_PLAN_PATH} within 1 s. Try again"),
    (DEADLINE_PASSES, f"register_env did not finish within 1 s (it was waiting on POST "
                      f"{ENV_PLAN_PATH}). Try again"),
], ids=["timeout", "deadline"])
@workflow(purpose="A register_env whose plan gets no answer, by its own limit or the call's "
                  "deadline, says to try again: the plan changes nothing, so the text never "
                  "says the canvas may still finish the change")
def test_a_plan_with_no_answer_says_try_again(served, limits, said):
    app, root = served
    wrapped = WrappedCanvas(app, stall={ENV_PLAN_PATH})
    (planned,) = call_tools(wrapped, root, [("register_env", {"name": ENV,
                                                          "spec": f"conda:{ENV}"})],
                            limits=limits)
    text = text_of(planned)
    assert planned.is_error
    assert said in text, text
    assert "finish the change" not in text and "check what it did" not in text, text
    assert jobs.list_builds(root) == []


@workflow(purpose="A register_env whose connection drops is sent once more with the same id; "
                  "after a canvas restart between the two, the second answers the build the "
                  "first started and nothing starts twice")
def test_a_dropped_register_env_starts_nothing_twice_across_a_restart(building, monkeypatch):
    app, root, _release, held = building

    def restart():
        held.extend(_held(root))
        canvas_client(root, monkeypatch)

    wrapped = WrappedCanvas(app, drop={ENV_BUILD}, on_drop=restart)
    (started,) = call_tools(wrapped, root, [("register_env", {"name": ENV,
                                                          "spec": f"conda:{ENV}"})])
    assert not started.is_error, text_of(started)
    (build,) = held
    assert text_of(started).startswith(
        f"Env build {build.build_id} was already started with this id; nothing new")
    assert len(jobs.list_builds(root)) == 1
    assert registrations_opened(root) == 1
