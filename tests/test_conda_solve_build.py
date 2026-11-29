"""Subsystem tests: the build half of a conda env solved for linux-64.

A pinned version with no linux-64 build cannot be solved; micromamba's
solver report says so in the failed build's output, and registration turns
it into a refusal naming the package and suggesting pixi. The report under
``tests/fixtures/conda_solve/micromamba-no-linux-64-build.txt`` is the real
``docker build`` failure of the solve recipe for a spec pinning
``vc14_runtime=14.44.35208`` (a Windows-only package), recorded on Docker
Desktop with the pinned micromamba base.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from axiom_annotations import workflow

from tests.fixtures.fakes import (stub_docker_build, stub_docker_image_content,
                                  stub_docker_image_inspect)

FIXTURES = Path(__file__).parent / "fixtures" / "conda_solve"


def _recorded_failure() -> str:
    """The recorded micromamba solve failure, as docker.build raises it."""
    return (FIXTURES / "micromamba-no-linux-64-build.txt").read_text(encoding="utf-8")


def _solve_source(*specs: str) -> dict:
    """A solve payload, as live capture on Windows hands it to register."""
    from wfc import layout
    from wfc.environments.introspect import (HOST_CAPTURE_SOURCE_KEY,
                                             SOLVE_SOURCE_KEY, SolveSpec)

    return {
        SOLVE_SOURCE_KEY: SolveSpec(channels=("conda-forge", "defaults"),
                                    specs=specs),
        "pip_freeze_content": "",
        HOST_CAPTURE_SOURCE_KEY: {layout.CAPTURE_HOST_INFO_FILENAME: "{}\n"},
    }


@workflow(
    purpose="A conda env solved for linux-64 whose pinned version has no "
            "linux-64 build is refused from micromamba's recorded solver "
            "report: the error names the package and version and suggests "
            "pixi, and no record, captures folder or build context is left"
)
def test_a_pin_with_no_linux_64_build_is_refused_naming_it_and_pixi(
        tmp_path, monkeypatch):
    from wfc import environments as envs_mod

    (tmp_path / ".wfc").mkdir()
    stub_docker_build(monkeypatch, RuntimeError(_recorded_failure()))
    stub_docker_image_inspect(monkeypatch, "sha256:" + "e" * 64)
    stub_docker_image_content(monkeypatch)

    with pytest.raises(ValueError) as exc:
        envs_mod.register(
            name="win-env", backend="conda",
            source=_solve_source("python=3.12.11", "vc14_runtime=14.44.35208"),
            project_dir=tmp_path)

    message = str(exc.value)
    assert "vc14_runtime=14.44.35208" in message
    assert "python=3.12.11" not in message
    assert "linux-64" in message
    assert "pixi" in message
    assert not (tmp_path / ".wfc" / "envs.json").exists()
    assert not (tmp_path / ".wfc" / "captures").exists()
    assert not (tmp_path / ".wfc" / "build" / "win-env").exists()


def test_another_build_failure_is_not_read_as_a_missing_build(tmp_path, monkeypatch):
    """A failure with no solver report passes through as Docker's error."""
    from wfc import environments as envs_mod

    (tmp_path / ".wfc").mkdir()
    stub_docker_build(monkeypatch, RuntimeError(
        "docker build failed (exit 1):\nERROR: failed to solve: "
        "failed to fetch anonymous token: unexpected status 503"))

    with pytest.raises(RuntimeError, match="unexpected status 503"):
        envs_mod.register(name="win-env", backend="conda",
                          source=_solve_source("python=3.12.11"),
                          project_dir=tmp_path)


def test_unsolvable_requests_reads_each_missing_pin_once():
    """Every ``└─``/``├─`` ``does not exist`` line names one request; the
    report BuildKit repeats in its summary is read once."""
    from wfc.environments.dockerfiles.conda import unsolvable_requests

    assert unsolvable_requests(_recorded_failure()) == ["vc14_runtime=14.44.35208"]
    two = ("    The following packages are incompatible\n"
           "    ├─ pywin32 =306 * does not exist (perhaps a typo).\n"
           "    └─ conda-forge::wmi =1.5.1 * does not exist (perhaps a typo).\n")
    assert unsolvable_requests(two) == ["pywin32=306", "wmi=1.5.1"]
    assert unsolvable_requests("ERROR: failed to solve: 503") == []


def test_the_solve_recipe_writes_the_list_in_its_solve_stage_before_any_pip_layer():
    """The solve stage installs the staged spec, then writes the explicit
    list as root; a scratch stage holds only that list; the last stage
    continues from the solve stage with the pip set (--no-deps)."""
    from wfc.environments.dockerfiles.conda import (IMAGE_EXPLICIT_LIST_PATH,
                                                    SOLVE_SPEC_FILENAME,
                                                    generate_solve)

    text = generate_solve("e", "tomli==2.0.1\n", base_image="base@sha256:" + "a" * 64)
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    solve_from = lines.index("FROM base@sha256:" + "a" * 64 + " AS solve")
    scratch = lines.index("FROM scratch AS explicit-list")
    last_from = lines.index("FROM solve")
    assert solve_from == 0
    # The scratch stage holds the list and nothing else.
    assert lines[scratch + 1:last_from] == [
        f"COPY --from=solve {IMAGE_EXPLICIT_LIST_PATH} /"]
    assert [ln for ln in lines if ln.startswith("FROM ")] == [
        lines[solve_from], lines[scratch], lines[last_from]]

    install = text.index(f"micromamba install -y -n base -f /opt/{SOLVE_SPEC_FILENAME}")
    export = text.index(f"micromamba env export -n base --explicit > {IMAGE_EXPLICIT_LIST_PATH}")
    pip = text.index("pip install --no-deps -r /opt/pip-freeze.txt")
    assert install < export < text.index("FROM scratch") < text.index("FROM solve\n") < pip
    # The export runs as root: the last user switch before it is to root.
    assert text.rindex("USER ", 0, export) == text.rindex("USER root", 0, export)


#: An image build's output, as Docker 29 prints it straight after the
#: list-only build: each solve RUN step is followed by its CACHED line.
_REUSED = (
    "#7 [solve 1/4] FROM docker.io/mambaorg/micromamba@sha256:fb18",
    "#7 DONE 0.1s",
    "#8 [solve 2/4] COPY solve-spec.yml /opt/",
    "#8 CACHED",
    "#9 [solve 3/4] RUN --mount=type=cache,target=/opt/conda/pkgs micromamba install",
    "#9 CACHED",
    "#10 [solve 4/4] RUN mkdir -p /opt/wfc && micromamba env export",
    "#10 CACHED",
    "#11 [stage-2 1/1] RUN pip install --no-deps -r /opt/pip-freeze.txt",
    "#11 DONE 0.8s",
)
#: The same build with the install solved again (its cache was lost).
_SOLVED_AGAIN = tuple("#9 DONE 41.0s" if ln == "#9 CACHED" else ln
                      for ln in _REUSED)
#: Output that names no solve step, so reuse cannot be read from it.
_NO_SOLVE_STEPS = ("#1 [1/2] FROM base", "#2 DONE 0.1s")


def test_solve_steps_reused_reads_the_cached_mark_of_each_solve_run_step():
    """Only the solve stage's RUN steps count, and each must be cached; the
    base's FROM step reads DONE on a fully reused build."""
    from wfc.environments.dockerfiles.conda import (generate_solve,
                                                    solve_steps_reused)

    recipe = generate_solve("e", "tomli==2.0.1\n")
    assert solve_steps_reused(_REUSED, recipe) is True
    assert solve_steps_reused(_SOLVED_AGAIN, recipe) is False
    only_export_ran = tuple("#10 DONE 2.0s" if ln == "#10 CACHED" else ln
                            for ln in _REUSED)
    assert solve_steps_reused(only_export_ran, recipe) is False
    assert solve_steps_reused(_NO_SOLVE_STEPS, recipe) is False
    assert solve_steps_reused((), recipe) is False


def test_solve_steps_reused_needs_every_solve_run_step_the_recipe_has():
    """The recipe has two solve RUN steps (the install and the one that
    writes the list); output that names only one of them, cached, does not
    show the solve was reused."""
    from wfc.environments.dockerfiles.conda import (generate_solve,
                                                    solve_steps_reused)

    recipe = generate_solve("e", "")
    for missing in ("#9", "#10"):
        one_named = tuple(ln for ln in _REUSED
                          if not ln.startswith(missing + " "))
        assert solve_steps_reused(one_named, recipe) is False, missing
    # A recipe with no solve stage has no step to prove reused.
    assert solve_steps_reused(_REUSED, "FROM base\nRUN true\n") is False


def _windows_conda_env(monkeypatch, tmp_path_factory, **edge_kwargs):
    """A conda env on a Windows host, with Docker faked at its subprocess edges.

    Returns:
        The :class:`tests.test_register_env_log_commands._Edges` recording
        every docker call.
    """
    import json

    from tests.fixtures.fakes import (fake_conda_list_explicit,
                                      fake_conda_solve_capture, fake_pip_freeze,
                                      stub_host_conda_platform)
    from tests.test_register_env_log_commands import _conda_env, _Edges

    conda_root = _conda_env(tmp_path_factory.mktemp("host"))
    stub_host_conda_platform(monkeypatch, "win-64")
    fake_conda_list_explicit(
        monkeypatch,
        (FIXTURES / "win-64-explicit-list.txt").read_text(encoding="utf-8"))
    fake_conda_solve_capture(
        monkeypatch,
        from_history=(FIXTURES / "from-history.yml").read_text(encoding="utf-8"),
        list_json=json.loads((FIXTURES / "conda-list.json").read_text(
            encoding="utf-8")))
    fake_pip_freeze(monkeypatch, "")
    return _Edges(monkeypatch, conda_root, **edge_kwargs)


def _recorded(project, env: str) -> bool:
    import json

    from wfc import layout

    manifest = layout.env_manifest_path(project)
    return manifest.exists() and env in json.loads(
        manifest.read_text(encoding="utf-8")).get("envs", {})


@workflow(
    purpose="Registering a conda env from a host that is not linux-64 "
            "creates no container: a list-only build of the solve recipe "
            "writes the solved explicit list to the host, the image is then "
            "built from the same context, both builds are wfc's marked build "
            "client, and the staged build context holds the list the "
            "list-only build wrote"
)
def test_registering_off_linux_64_creates_no_container_and_keeps_the_builds_list(
        tmp_project, monkeypatch, capsys, tmp_path_factory):
    from tests.test_register_env_log_commands import ENV, LINUX_LIST
    from wfc import layout
    from wfc.environments import verbs
    from wfc.environments.docker import BUILD_CLIENT_MARK

    edges = _windows_conda_env(monkeypatch, tmp_path_factory)

    rc = verbs.register_env(ENV, spec=f"conda:{ENV}", docker_gate=lambda: None)
    err = capsys.readouterr().err
    assert rc == 0, err

    # No container is created, copied from, started or removed.
    assert not [a for a in edges.docker
                if a[1] in ("create", "cp", "rm", "run", "start", "container")]
    list_build, image_build = [a for a in edges.docker
                               if a[:2] == ["docker", "build"]]
    assert list_build[list_build.index("--target") + 1] == "explicit-list"
    assert list_build[list_build.index("--output") + 1].startswith("type=local,dest=")
    assert "-t" not in list_build and "--label" not in list_build
    assert "-t" in image_build and "--output" not in image_build
    assert list_build[-1] == image_build[-1], "the two builds read one context"
    assert [env.get(BUILD_CLIENT_MARK) for env in edges.build_envs] == ["1", "1"]

    assert _recorded(tmp_project, ENV)
    staged = layout.env_build_dir(tmp_project, ENV) / "explicit-list.txt"
    assert staged.read_text(encoding="utf-8") == LINUX_LIST
    # The phases: the solve build, then the image build; no copy-out.
    assert "copy-out" not in err
    assert err.index("solve build") < err.index("resolve")


@pytest.mark.parametrize("image_build_output", [_SOLVED_AGAIN, _NO_SOLVE_STEPS],
                         ids=["a-solve-step-ran-again", "no-solve-step-named"])
@workflow(
    purpose="When the image build's output does not show that it reused the "
            "solve the package list came from (a solve step ran again, or "
            "the output names no solve step), the registration fails saying "
            "so and records and stages nothing"
)
def test_an_image_build_not_shown_to_reuse_the_solve_records_nothing(
        tmp_project, monkeypatch, capsys, tmp_path_factory, image_build_output):
    from tests.test_register_env_log_commands import ENV
    from wfc import layout
    from wfc.environments import verbs

    _windows_conda_env(monkeypatch, tmp_path_factory,
                       build_output=image_build_output)

    rc = verbs.register_env(ENV, spec=f"conda:{ENV}", docker_gate=lambda: None)
    err = capsys.readouterr().err

    assert rc == 1, err
    assert (f"The image build for env {ENV!r} did not reuse the solve that "
            "produced its package list, so the list would not describe the "
            "image; nothing was recorded. Run the registration again.") in err
    assert "Traceback" not in err
    assert not _recorded(tmp_project, ENV)
    assert not layout.env_build_dir(tmp_project, ENV).exists()
    assert not (tmp_project / ".wfc" / "captures" / ENV).exists()
