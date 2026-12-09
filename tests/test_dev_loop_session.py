"""What a dev-loop session's container is given (Execution's session composer).

Cases 1, 2 and 6 of the notebooks request: a wired session's sample stays
readable after another pipeline over it ends; an env-only session maps each
``--sample`` to a readable path; ``--env NAME`` is the positional.

The project is built through the scenario harness (a registered env and
sample ``s1``); the container launch is stubbed at the dev loop's subprocess
call, so each test reads the ``docker run`` argv the session would start.
Does not prove: anything about a real Docker daemon.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes.docker import stub_dev_loop_launch
from wfc import layout
from wfc.cli import cli_main

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_YAML = ("inputs:\n  data:\n    type: .csv\n    required: true\n"
         "outputs:\n  result:\n    type: .csv\n    required: true\n"
         "executor: local\nenv: {env}\ngpus: false\n")


def _folder(parent: Path, env: str) -> Path:
    folder = parent / "probe"
    folder.mkdir(parents=True)
    (folder / "method.yaml").write_text(_YAML.format(env=env), encoding="utf-8")
    (folder / "probe.py").write_text("print('hi')\n", encoding="utf-8")
    return folder


def _flags(argv: list[str]) -> dict[str, str]:
    # A bare ``-e NAME`` (a token) takes its value from the Docker client's environment.
    return dict(argv[i + 1].split("=", 1) for i, flag in enumerate(argv)
                if flag == "-e" and "=" in argv[i + 1])


def _host(root: Path, container: str) -> Path:
    """The host path a container path reaches, over the session's base rows."""
    for mount in layout.mount_table(root, layout.dvc_cache_dir(root)):
        if container == mount.container or container.startswith(mount.container + "/"):
            return Path(mount.host, container[len(mount.container):].lstrip("/"))
    raise AssertionError(f"{container} is under no bind")


@pytest.fixture
def launched(monkeypatch) -> list[list[str]]:
    seen: list[list[str]] = []
    stub_dev_loop_launch(monkeypatch, lambda argv: seen.append(list(argv)) or 0)
    return seen


@workflow(purpose="Case 1: a wired session's sample input is its read copy, so "
                  "it is still readable on the host after another pipeline "
                  "that restored the same sample ends (D-570)")
def test_a_wired_sessions_sample_outlives_another_pipelines_end(
        tmp_project, monkeypatch, capsys, launched):
    from wfc.storage import end_pipeline_samples, restore_sample

    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", scenario.env_name)

    口 = Step(step_num=1, name="Start a wired session over s1",
             purpose="Through the CLI, the launch stubbed")
    assert cli_main(["shell", "--method", str(folder), "--module", module,
                     "--sample", "s1"]) == 0, capsys.readouterr().err
    (data,) = json.loads(_flags(launched[0])["WFC_INPUT_PATHS"])["data"]
    before = _host(tmp_project, data).read_bytes()

    口 = Step(step_num=2, name="Another pipeline over s1 ends",
             purpose="It restores s1 and ends; so does the pipeline that built "
                     "the project: the shared restored view goes")
    monkeypatch.delenv("WFC_PIPELINE_ID", raising=False)
    restore_sample("s1", project_root=tmp_project, pipeline_id="other")
    end_pipeline_samples(tmp_project, "other")
    end_pipeline_samples(tmp_project, scenario.pipeline_id)
    assert not layout.sample_dir(tmp_project, "s1").exists()

    口 = Step(step_num=3, name="The session's path still reads",
             purpose="The same bytes at the path the session was given")
    assert _host(tmp_project, data).read_bytes() == before


@workflow(purpose="Case 2: `wfc shell <env> --sample a --sample b` sets "
                  "WFC_SAMPLE_PATHS to {name: container path}, each path "
                  "reaching the sample's bytes through the mount table, with "
                  "the project and cache variables")
def test_an_env_session_maps_each_sample_to_a_readable_path(
        tmp_project, monkeypatch, capsys, launched):
    from wfc.registration import register_sample

    scenario, _module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    src = tmp_project.parent / f"{tmp_project.name}-src" / "second.csv"
    src.parent.mkdir()
    src.write_bytes(b"id,v\n2,b\n")
    register_sample("s2", src, project_root=tmp_project)

    口 = Step(step_num=1, name="Open the env with two samples",
             purpose="Through the CLI, the launch stubbed")
    assert cli_main(["shell", scenario.env_name, "--sample", "s1",
                     "--sample", "s2"]) == 0, capsys.readouterr().err
    flags = _flags(launched[0])

    口 = Step(step_num=2, name="Each name maps to a readable path",
             purpose="Open each container path on the host through the table")
    paths = json.loads(flags["WFC_SAMPLE_PATHS"])
    assert set(paths) == {"s1", "s2"}
    assert _host(tmp_project, paths["s2"]).read_bytes() == b"id,v\n2,b\n"
    assert _host(tmp_project, paths["s1"]).is_file()
    assert all(p.startswith("/work/.wfc/runs/sample-copies/") for p in paths.values())
    assert flags["WFC_PROJECT_ROOT"] == "/work"
    assert _host(tmp_project, flags["WFC_CACHE_DIR"]) == layout.dvc_cache_dir(tmp_project)
    assert "WFC_RUN_DIR" not in flags and "WFC_INPUT_PATHS" not in flags


@workflow(purpose="Case 6: --env NAME gives the same session as the positional "
                  "on jupyter, shell and exec; exec --env NAME keeps the whole "
                  "command; both forms, or --env with --method, are refused")
def test_env_flag_is_the_positional(tmp_project, monkeypatch, capsys, launched):
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name

    口 = Step(step_num=1, name="Each verb both ways",
             purpose="The same docker argv")
    pairs = [
        (["jupyter", env, "--port", "8890"], ["jupyter", "--env", env, "--port", "8890"]),
        (["shell", env], ["shell", "--env", env]),
        (["exec", env, "python", "-c", "print(1)"],
         ["exec", "--env", env, "python", "-c", "print(1)"]),
    ]
    for positional, flagged in pairs:
        launched.clear()
        assert cli_main(positional) == 0, capsys.readouterr().err
        assert cli_main(flagged) == 0, capsys.readouterr().err
        per_launch = [[a for a in argv if not a.startswith(("WFC_READER_URL=",
                                                             "WFC_READER_TOKEN="))]
                      for argv in launched[:2]]
        assert per_launch[0] == per_launch[1], positional[0]
    assert launched[1][-3:] == ["python", "-c", "print(1)"]

    口 = Step(step_num=2, name="Refusals",
             purpose="Both forms; --env beside --method; nothing launches")
    launched.clear()
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", env)
    for argv in (["shell", env, "--env", env],
                 ["jupyter", "--env", env, "--method", str(folder), "--module", module]):
        assert cli_main(argv) == 1
        assert "not both" in capsys.readouterr().err
    assert launched == []


@pytest.mark.parametrize("argv, words", [
    (["shell", "{env}", "--module", "m"], "need --method"),
    (["shell", "{env}", "--params", "{{}}"], "need --method"),
    (["shell", "{env}", "--parent-run-id", "data:1"], "need --method"),
    (["shell", "--method", "{folder}", "--module", "{module}", "--sample", "s1",
      "--sample", "s2"], "one --sample"),
    (["shell", "{env}", "--sample", "nope"], "sample 'nope' cannot be read"),
], ids=["module", "params", "parents", "two-wired-samples", "unknown-sample"])
def test_a_session_refuses_what_it_cannot_give(tmp_project, monkeypatch, capsys,
                                               launched, argv, words):
    """Inputs without --method, several samples with it, and an unknown sample are refused."""
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", scenario.env_name)
    filled = [a.format(env=scenario.env_name, folder=folder, module=module) for a in argv]
    assert cli_main(filled) == 1
    assert words in capsys.readouterr().err
    assert launched == []
