"""register-env as a core: each source through it, the result object, the
plan's token, one build per name, ``uv:<folder>``, the stop event, the
still-running step and ``--verbose``.

Registrations run the production core (``wfc.environments.register_env``)
and its CLI printer (``wfc.environments.verbs.register_env``). Each source's
host side is faked through ``tests.fixtures.fakes`` at its boundary: a live
conda env's capture at its subprocess calls, as
``tests/test_register_env_progress_log.py`` does; a live pixi env's pip
freeze; a uv project's ``uv export``; the image daemon's inspect, content,
pull and registry digest. The build is faked at
``wfc.environments.docker.build`` or, for the stop event, at the build
client's process tree.
"""

from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
import threading
import time

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.env_builds import CONDA_LIST, ENV, live_conda, set_registry_base
from tests.fixtures.fakes import (
    fake_pip_freeze,
    fake_subprocess_run,
    refuse_os_open,
    refuse_path_write,
    short_register_env_heartbeat,
    stub_binary_lookup,
    stub_docker_build,
    stub_docker_image_content,
    stub_docker_image_inspect,
    stub_docker_pull,
    stub_docker_repo_digest,
)
from tests.fixtures.fakes.docker_build import fake_interruptible_build
from tests.fixtures.uv_projects import (
    UV_ON_PATH,
    lock_with,
    recording_export,
    uv_project,
)
from wfc import layout
from wfc.environments import jobs, progress, verbs
from wfc.environments.register_env import (
    BUILD_RUNNING,
    REFUSED,
    STOPPED,
    TOKEN_MISSING,
    TOKEN_STALE,
    PlanCheck,
    RegisterEnvRequest,
    plan_register_env,
    run_register_env,
)
from wfc.environments.register_steps import expand_uv_spec

BUILD_LINES = ["#5 [2/3] RUN micromamba install --file explicit-list.txt",
               "#5 1.2 Downloading numpy",
               "#6 exporting to image"]


def _quiet_build(build_dir, tag, labels=None, *, sink=None, **_controls):
    for line in BUILD_LINES:
        sink(line)


def _others(err: str) -> list[str]:
    return [ln for ln in err.splitlines() if not ln.startswith(progress.LINE_PREFIX)]


@workflow(purpose="The core returns the registration as a result object (image, "
                  "dependants, log, build id) and records the job as done, and "
                  "the CLI printer over it prints what register-env always "
                  "printed: the image on stdout, the methods to register again, "
                  "then the log's path last on stderr")
def test_core_result_and_unchanged_cli_output(tmp_project, monkeypatch, capsys,
                                              tmp_path_factory):
    口 = Step(step_num=1, name="Register through the CLI printer",
             purpose="A live conda env, a build that streams three lines")
    live_conda(monkeypatch,tmp_path_factory.mktemp("host"))
    stub_docker_build(monkeypatch, _quiet_build)
    rc = verbs.register_env(ENV, spec=f"conda:{ENV}", docker_gate=lambda: None,
                            dependants=["mod/seg"])
    out, err = capsys.readouterr()
    assert rc == 0, err

    口 = Step(step_num=2, name="The output is the verb's, byte for byte",
             purpose="stdout: the image, then the dependants block; stderr past "
                     "the phase lines: the log's path only")
    record = json.loads(layout.env_manifest_path(tmp_project).read_text(
        encoding="utf-8"))["envs"][ENV]
    (log,) = sorted(layout.register_env_log_dir(tmp_project).glob(f"{ENV}-*.log"))
    lines = out.splitlines()
    assert lines[0] == (f"  registry: no [registry] url is set, so the image "
                        f"stays on this machine; `wfc push-env {ENV}` pushes it")
    assert lines[1].startswith(
        f"  git: committed .wfc/envs.json and .wfc/captures/{ENV}/"
        f"{record['env_fingerprint']}/ as ")
    assert "\n".join(lines[2:]) + "\n" == (
        f"{record['container']}\n"
        f"1 method(s) run env {ENV!r} in their newest version, which records "
        f"the env's image from before this build:\n"
        f"  - mod/seg\n"
        f"  They keep running that image until registered again. Register "
        f"them again with `wfc register-method` to run the rebuilt env.\n")
    assert _others(err) == [f"Log: {log}"]

    口 = Step(step_num=3, name="The core returns the same as a result",
             purpose="A rebuild with --force through the core, its phase "
                     "lines on a stream of its own: the image is not printed")
    result = run_register_env(
        RegisterEnvRequest(name=ENV, spec=f"conda:{ENV}", force=True),
        project_dir=tmp_project, docker_gate=lambda: None,
        dependants=["mod/seg"], stream=io.StringIO(), spinner=False,
        started_by="the canvas")
    out, err = capsys.readouterr()
    assert result.container not in out and progress.LINE_PREFIX not in err
    assert result.refusal is None and result.exit_code == 0
    assert result.container and result.container.startswith("docker://local/")
    assert result.dependants == ("mod/seg",)
    assert result.log_path is not None and result.log_path.exists()
    job = jobs.read_build(tmp_project, result.build_id)
    assert job is not None and job.state == jobs.DONE
    assert job.container == result.container and job.started_by == "the canvas"


@workflow(purpose="A refusal is a result too: the existing-name refusal carries "
                  "its message and log, the printer prints it with the log on "
                  "its own line, and the job ends failed")
def test_a_refusal_is_a_result_and_prints_as_before(tmp_project, monkeypatch,
                                                    capsys, tmp_path_factory):
    live_conda(monkeypatch,tmp_path_factory.mktemp("host"))
    stub_docker_build(monkeypatch, _quiet_build)
    assert verbs.register_env(ENV, spec=f"conda:{ENV}",
                              docker_gate=lambda: None) == 0
    capsys.readouterr()

    result = run_register_env(RegisterEnvRequest(name=ENV, spec=f"conda:{ENV}"),
                              project_dir=tmp_project, docker_gate=lambda: None,
                              stream=io.StringIO())
    assert result.refusal == REFUSED and result.exit_code == 1
    assert result.message.startswith("ERROR: ") and ENV in result.message
    assert jobs.read_build(tmp_project, result.build_id).state == jobs.FAILED

    assert verbs.print_register_env_result(result) == 1
    assert capsys.readouterr().err == f"{result.message}\nLog: {result.log_path}\n"


def _conda_live(monkeypatch, tmp_path_factory, project):
    """A live conda env: ``conda:<env>``."""
    live_conda(monkeypatch,tmp_path_factory.mktemp("host"))
    return RegisterEnvRequest(name=ENV, spec=f"conda:{ENV}")


def _pixi_live(monkeypatch, tmp_path_factory, project):
    """A live pixi env under the project's default ``[pixi] root``:
    ``pixi:<project>:<env>``, its pip freeze faked."""
    pixi_project = project / ".pixi" / "wcia-3f2a"
    env_dir = pixi_project / "envs" / "hello"
    python = env_dir / ("python.exe" if sys.platform == "win32" else "bin/python")
    python.parent.mkdir(parents=True)
    python.touch()
    (pixi_project / "pixi.lock").write_text("version: 6\npackages: []\n",
                                            encoding="utf-8")
    (pixi_project / "pixi.toml").write_text('[workspace]\nname = "wcia"\n',
                                            encoding="utf-8")
    fake_pip_freeze(monkeypatch, "numpy==1.26.4\n")
    _image_daemon(monkeypatch)
    return RegisterEnvRequest(name=ENV, spec="pixi:wcia:hello")


def _uv_folder(monkeypatch, tmp_path_factory, project):
    """A uv project folder, its ``uv export`` faked: ``uv:<folder>``."""
    folder = uv_project(tmp_path_factory.mktemp("src"), lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    fake_subprocess_run(monkeypatch, recording_export([]), only="uv")
    _image_daemon(monkeypatch)
    return RegisterEnvRequest(name=ENV, spec=f"uv:{folder}")


def _from_list(monkeypatch, tmp_path_factory, project):
    """A conda explicit list on disk: ``--from <list> --backend conda``."""
    path = tmp_path_factory.mktemp("from") / "conda-linux-64.lock"
    path.write_text(CONDA_LIST, encoding="utf-8", newline="\n")
    _image_daemon(monkeypatch)
    return RegisterEnvRequest(name=ENV, from_path=str(path), backend="conda")


def _byo_image(monkeypatch, tmp_path_factory, project):
    """A registry image: ``--backend byo --image docker://...``, pulled."""
    _image_daemon(monkeypatch)
    stub_docker_repo_digest(monkeypatch, "sha256:" + "a" * 64)
    stub_docker_pull(monkeypatch)
    return RegisterEnvRequest(name=ENV, backend="byo",
                              image="docker://ghcr.io/lab/tools:1.0")


def _image_daemon(monkeypatch):
    """The daemon's answers for a built or pulled image."""
    stub_docker_image_inspect(monkeypatch, "sha256:" + "c" * 64)
    stub_docker_image_content(monkeypatch)


SOURCES = [
    pytest.param(_conda_live, "conda", id="conda-capture"),
    pytest.param(_pixi_live, "pixi", id="pixi-capture"),
    pytest.param(_uv_folder, "uv", id="uv-project"),
    pytest.param(_from_list, "conda", id="from-a-list"),
    pytest.param(_byo_image, "byo", id="bring-your-own-image"),
]


@workflow(purpose="Each source registers through the core: a live conda env, a "
                  "live pixi env, a uv project, --from a list and a "
                  "bring-your-own image each come back as a result with no "
                  "refusal and the env's image, the manifest records the env "
                  "under its backend, and the build's job ends done")
@pytest.mark.parametrize("source,backend", SOURCES)
def test_each_source_registers_through_the_core(tmp_project, monkeypatch,
                                                tmp_path_factory, source,
                                                backend):
    口 = Step(step_num=1, name="Set up the source",
             purpose="Its host tools and Docker faked through the fakes registry")
    stub_docker_build(monkeypatch, _quiet_build)
    request = source(monkeypatch, tmp_path_factory, tmp_project)

    口 = Step(step_num=2, name="Register through the core",
             purpose="run_register_env, its phase lines on a stream of its own")
    result = run_register_env(request, project_dir=tmp_project,
                              docker_gate=lambda: None, stream=io.StringIO(),
                              spinner=False)

    口 = Step(step_num=3, name="The env is recorded and the job is done",
             purpose="The result's image is the manifest's, under the source's "
                     "backend")
    assert result.refusal is None and result.exit_code == 0, result.message
    assert result.container and result.container.startswith("docker://")
    record = json.loads(layout.env_manifest_path(tmp_project).read_text(
        encoding="utf-8"))["envs"][ENV]
    assert record["container"] == result.container
    assert record["backend"] == backend
    job = jobs.read_build(tmp_project, result.build_id)
    assert job is not None and job.state == jobs.DONE
    assert job.container == result.container


@workflow(purpose="uv:<folder> is --from <folder> --backend uv: both reach the "
                  "same staging and the same refusal, both register the same "
                  "env from a uv project, and naming --from or --backend "
                  "beside it is refused")
def test_uv_spec_is_from_folder_backend_uv(tmp_project, tmp_path, monkeypatch):
    folder = str(tmp_path / "no-such-project")
    as_spec = run_register_env(RegisterEnvRequest(name="uvenv", spec=f"uv:{folder}"),
                               project_dir=tmp_project, docker_gate=lambda: None,
                               stream=io.StringIO())
    as_flags = run_register_env(
        RegisterEnvRequest(name="uvenv", from_path=folder, backend="uv"),
        project_dir=tmp_project, docker_gate=lambda: None, stream=io.StringIO())
    assert as_spec.refusal == as_flags.refusal == REFUSED
    assert as_spec.message == as_flags.message
    assert expand_uv_spec(f"uv:{folder}", None, None) == (None, "uv", folder)

    both = run_register_env(
        RegisterEnvRequest(name="uvenv", spec=f"uv:{folder}", from_path=folder),
        project_dir=tmp_project, docker_gate=lambda: None, stream=io.StringIO())
    assert both.refusal == REFUSED and "--backend uv" in both.message
    assert both.log_path is None

    # A real uv project: the two spellings register the same env.
    project = uv_project(tmp_path / "src", lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    exports: list = []
    fake_subprocess_run(monkeypatch, recording_export(exports), only="uv")
    stub_docker_build(monkeypatch, _quiet_build)
    _image_daemon(monkeypatch)
    records = []
    for request in (RegisterEnvRequest(name="uvspec", spec=f"uv:{project}"),
                    RegisterEnvRequest(name="uvflags", from_path=str(project),
                                       backend="uv")):
        result = run_register_env(request, project_dir=tmp_project,
                                  docker_gate=lambda: None, stream=io.StringIO(),
                                  spinner=False)
        assert result.refusal is None, result.message
        records.append(_recorded_env(tmp_project, request.name))
    assert records[0][1], "the uv registration wrote no captures folder"
    assert records[0] == records[1]
    assert records[0][0]["backend"] == "uv"
    assert exports[0] == exports[1]


def _recorded_env(project, name: str) -> tuple[dict, dict]:
    """*name*'s manifest record and captures folder, its name and time left out.

    Returns:
        The record without ``built_at`` and with the name in its image ref
        replaced, and the captures folder's files by name (``image.json``
        parsed, its image ref left out).
    """
    record = json.loads(layout.env_manifest_path(project).read_text(
        encoding="utf-8"))["envs"][name]
    capture = layout.env_capture_dir(project, name, record["env_fingerprint"])
    files = {p.name: p.read_bytes() for p in capture.iterdir()}
    image = json.loads(files.pop(layout.CAPTURE_IMAGE_FILENAME))
    assert image.pop("image") == record["container"]
    files[layout.CAPTURE_IMAGE_FILENAME] = image
    record = {k: v for k, v in record.items() if k != "built_at"}
    record["container"] = record["container"].replace(f"/{name}@", "/<name>@")
    return record, files


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


@workflow(purpose="One build per env name: a second build of a running name is "
                  "refused by the plan and by the core, naming the running "
                  "build; a job whose process is gone reads as interrupted, "
                  "blocks nothing, and recorded nothing")
def test_one_build_per_name_and_an_interrupted_job(tmp_project):
    口 = Step(step_num=1, name="A build of the name is running",
             purpose="Claimed by this process, so it is alive")
    first = jobs.claim_build(tmp_project, name=ENV, source=f"conda:{ENV}",
                             started_by="the canvas")
    request = RegisterEnvRequest(name=ENV, spec=f"conda:{ENV}")

    口 = Step(step_num=2, name="A second is refused naming the first",
             purpose="The plan and the core alike: the text names it by start, "
                     "who and source; its id travels in the running job only")
    plan = plan_register_env(request, project_dir=tmp_project,
                             docker_gate=lambda: None)
    assert plan.refusal == BUILD_RUNNING and plan.running.id == first.id
    result = run_register_env(request, project_dir=tmp_project,
                              docker_gate=lambda: None, stream=io.StringIO())
    assert result.refusal == BUILD_RUNNING and result.exit_code == 1
    assert result.running.id == first.id
    for message in (plan.message, result.message):
        assert first.started in message and "the canvas" in message
        assert f"conda:{ENV}" in message and first.id not in message

    口 = Step(step_num=3, name="A job whose process is gone",
             purpose="Rewritten as running under a dead pid")
    jobs.finish_build(tmp_project, first, jobs.DONE)
    path = layout.env_build_job_path(tmp_project, first.id)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(state=jobs.RUNNING, pid=_dead_pid(), pid_started=None, ended=None)
    path.write_text(json.dumps(data), encoding="utf-8")
    job = jobs.read_build(tmp_project, first.id)
    assert job.state == jobs.INTERRUPTED and "nothing was recorded" in job.message
    assert jobs.running_build_for(tmp_project, ENV) is None
    assert not layout.env_manifest_path(tmp_project).exists() or ENV not in json.loads(
        layout.env_manifest_path(tmp_project).read_text(encoding="utf-8")).get("envs", {})
    second = jobs.claim_build(tmp_project, name=ENV, source=f"conda:{ENV}",
                              started_by="wfc register-env")
    assert second.state == jobs.RUNNING


def test_a_build_from_a_plan_needs_its_token_and_writes_nothing_without(tmp_project):
    request = RegisterEnvRequest(name="fresh", spec="conda:fresh")
    plan = plan_register_env(request, project_dir=tmp_project,
                             docker_gate=lambda: None)
    assert plan.refusal is None and len(plan.token) == 64
    assert [c.name for c in plan.checks] == ["name", "arguments", "existing env",
                                             "registry name", "running build",
                                             "docker"]
    for token, kind in ((None, TOKEN_MISSING), ("0" * 64, TOKEN_STALE)):
        result = run_register_env(request, project_dir=tmp_project,
                                  docker_gate=lambda: None, token=token,
                                  check_token=True, stream=io.StringIO())
        assert result.refusal == kind and result.log_path is None
    assert not layout.env_builds_dir(tmp_project).exists()
    other = plan_register_env(RegisterEnvRequest(name="fresh", spec="conda:other"),
                              project_dir=tmp_project, docker_gate=lambda: None)
    assert other.token != plan.token
    docker_down = plan_register_env(request, project_dir=tmp_project,
                                    docker_gate=lambda: "Docker is not running")
    assert docker_down.refusal == REFUSED and docker_down.checks[-1].name == "docker"


def test_the_plan_refuses_a_name_no_registry_accepts_as_the_build_does(tmp_project):
    set_registry_base(tmp_project)
    request = RegisterEnvRequest(name="MyTools", spec="conda:MyTools")
    plan = plan_register_env(request, project_dir=tmp_project,
                             docker_gate=lambda: None)
    result = run_register_env(request, project_dir=tmp_project,
                              docker_gate=lambda: None, stream=io.StringIO())
    assert result.refusal == REFUSED and result.build_id is None
    assert plan.refusal == REFUSED and plan.message == result.message
    assert plan.checks[-1] == PlanCheck("registry name", False, result.message)


def test_a_job_whose_end_could_not_be_written_blocks_nothing(tmp_project,
                                                             monkeypatch, caplog):
    job = jobs.claim_build(tmp_project, name=ENV, source=f"conda:{ENV}",
                           started_by="the canvas")
    refuse_path_write(monkeypatch, f".{job.id}.json.{os.getpid()}.part")
    with caplog.at_level(logging.WARNING, logger=jobs.__name__):
        ended = jobs.finish_build(tmp_project, job, jobs.FAILED, message="ERROR: x")
    assert ended.state == jobs.FAILED
    assert any(job.id in r.getMessage() and r.levelno >= logging.WARNING
               for r in caplog.records), caplog.text
    on_disk = json.loads(layout.env_build_job_path(tmp_project, job.id).read_text(
        encoding="utf-8"))
    assert on_disk["state"] == jobs.RUNNING
    assert jobs.read_build(tmp_project, job.id).state == jobs.FAILED
    assert jobs.running_build_for(tmp_project, ENV) is None
    assert jobs.claim_build(tmp_project, name=ENV, source=f"conda:{ENV}",
                            started_by="the canvas").state == jobs.RUNNING


def test_a_claim_lock_the_os_refuses_is_refused_naming_its_path(tmp_project,
                                                                monkeypatch):
    lock = layout.env_build_claim_lock_path(tmp_project)
    refuse_os_open(monkeypatch, lock)
    answer: dict = {}

    def register():
        answer["result"] = run_register_env(
            RegisterEnvRequest(name=ENV, spec=f"conda:{ENV}"),
            project_dir=tmp_project, docker_gate=lambda: "Docker is not running",
            stream=io.StringIO())

    worker = threading.Thread(target=register, daemon=True)
    worker.start()
    worker.join(timeout=8)
    assert not worker.is_alive(), "the claim kept waiting on a lock the OS refuses"
    result = answer["result"]
    assert result.refusal == REFUSED and result.build_id is None
    assert str(lock) in result.message and "Docker" not in result.message
    assert jobs.list_builds(tmp_project) == []


@workflow(purpose="A stop event set from another thread ends a running build "
                  "the Ctrl-C way: the interrupt goes to the client's group, "
                  "the client ends on it, and the build raises "
                  "BuildInterruptedError")
def test_the_stop_event_ends_a_running_build(monkeypatch, tmp_path):
    from wfc.environments import docker
    from wfc.environments.docker import BuildInterruptedError

    script = fake_interruptible_build(monkeypatch, returncode=None)
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    with pytest.raises(BuildInterruptedError) as caught:
        docker.build(tmp_path, "local/x:_wfc-build", stop=stop, spinner=False)
    assert caught.value.client_ended is True
    assert script.events[0][0] == "interrupt"
    assert not script.client.alive and not script.plugin.alive


def test_a_stop_during_the_core_build_records_nothing(tmp_project, monkeypatch,
                                                      tmp_path_factory):
    from wfc.environments.docker import BuildInterruptedError

    live_conda(monkeypatch,tmp_path_factory.mktemp("host"))
    seen: dict = {}

    def build(build_dir, tag, labels=None, *, sink=None, stop=None, spinner=None):
        seen.update(stop=stop, spinner=spinner)
        raise BuildInterruptedError(client_ended=True)

    stub_docker_build(monkeypatch, build)
    stop = threading.Event()
    result = run_register_env(RegisterEnvRequest(name=ENV, spec=f"conda:{ENV}"),
                              project_dir=tmp_project, docker_gate=lambda: None,
                              stop=stop, spinner=False, stream=io.StringIO())
    assert seen == {"stop": stop, "spinner": False}
    assert result.refusal == STOPPED and result.exit_code == 130
    assert jobs.read_build(tmp_project, result.build_id).state == jobs.CANCELLED
    assert not layout.env_captures_dir(tmp_project, ENV).exists()


@workflow(purpose="Off a terminal the still-running line names the build's "
                  "current step, read from the output the log keeps; with "
                  "--verbose the output is printed as it arrives; both read "
                  "the registration's one stream")
def test_still_running_names_the_step_and_verbose_prints_output(tmp_path,
                                                                monkeypatch):
    short_register_env_heartbeat(monkeypatch, 0.05)
    for verbose in (False, True):
        out = io.StringIO()
        with progress.registration_log(tmp_path, ENV, stream=out,
                                       verbose=verbose) as reporter:
            seen: list = []
            reporter.output_stream.subscribe(seen.append)
            with progress.phase("build"):
                for line in BUILD_LINES[:2]:
                    reporter.output(line)
                time.sleep(0.4)
        text = out.getvalue()
        assert ("build still running (" in text
                and "at step 2/3: RUN micromamba install --file explicit-list.txt"
                in text), text
        assert (BUILD_LINES[1] in text.splitlines()) is verbose
        assert [ln.text for ln in seen if ln.kind == progress.LINE_OUTPUT] == \
            BUILD_LINES[:2]
        assert reporter.output_stream.closed
        log = reporter.log_path.read_text(encoding="utf-8")
        assert f"| {BUILD_LINES[1]}" in log

    stream = progress.OutputStream()
    for line in BUILD_LINES:
        stream.publish(progress.LINE_OUTPUT, line)
    assert stream.current_step == "writing the image"
