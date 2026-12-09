"""A dev-loop session's binds: the method and notebook folders, checked first.

Case 5 and A4 of the notebooks request: a wired session binds its method
folder read-write at ``/method`` in the Docker argv, translation and the bind
check alike; an env-only ``wfc jupyter`` opens the project's ``notebooks/``
(created, ignoring itself) through ``/work``; a ``--notebook-dir`` outside
the project gets the ``/notebooks`` row; JupyterLab's file browser is rooted
at ``/`` and opens in the notebook folder. A session with extra rows runs the
bind check first: an empty bind refuses it, a check that cannot run lets it
start with one note.

The project is built through the scenario harness; the container launch is
stubbed at the dev loop's subprocess call and the bind check's container run
through ``stub_bind_probe``. Does not prove: that a real JupyterLab honours
the flags (the integration case does), or anything about a real Docker
daemon.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes.docker import stub_bind_probe, stub_dev_loop_launch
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


def _values(argv: list[str], flag: str) -> list[str]:
    return [argv[i + 1] for i, f in enumerate(argv) if f == flag]


def _base_binds(root: Path) -> list[str]:
    return [layout.bind_spec(m) for m in layout.mount_table(root, layout.dvc_cache_dir(root))]


@pytest.fixture
def launched(monkeypatch) -> list[list[str]]:
    seen: list[list[str]] = []
    stub_dev_loop_launch(monkeypatch, lambda argv: seen.append(list(argv)) or 0)
    return seen


@workflow(purpose="Case 5: a method folder outside the project is a read-write "
                  "row at /method in the session's Docker argv, its translation "
                  "and its bind check alike; env-only jupyter opens the "
                  "project's notebooks/ (created, ignoring itself) through "
                  "/work; a --notebook-dir outside the project gets /notebooks; "
                  "JupyterLab roots its browser at / and opens the notebook "
                  "folder; shell and exec with no extra row bind only the base "
                  "rows and run no check")
def test_a_sessions_folders_ride_the_table_and_jupyter_opens_the_notebook_folder(
        tmp_project, monkeypatch, capsys, launched):
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", env)
    probes: list[list[str]] = []
    stub_bind_probe(monkeypatch, "visible", record=probes)

    口 = Step(step_num=1, name="A wired jupyter session",
             purpose="The method folder at /method, read-write, in every consumer")
    assert cli_main(["jupyter", "--method", str(folder), "--module", module,
                     "--port", "8890"]) == 0, capsys.readouterr().err
    argv = launched[-1]
    method_row = layout.Mount(folder.resolve(), layout.METHOD_MOUNT)
    table = layout.mount_table(tmp_project, layout.dvc_cache_dir(tmp_project),
                               extra=(method_row,))
    binds = [layout.bind_spec(m) for m in table]
    assert binds[-1] == f"{folder.resolve().as_posix()}:/method"
    assert _values(argv, "-v") == binds
    (probe,) = probes
    assert _values(probe, "-v") == binds
    assert "/method" in probe[-3].split()
    assert layout.translate_host_path(str(folder / "probe.py"), table) == "/method/probe.py"
    assert argv[-2:] == ["--ServerApp.root_dir=/", "--ServerApp.preferred_dir=/method"]

    口 = Step(step_num=2, name="An env-only jupyter session",
             purpose="notebooks/ is created with its self-ignore file and opened "
                     "at its /work path; no extra row, no check")
    probes.clear()
    assert cli_main(["jupyter", env, "--port", "8890"]) == 0, capsys.readouterr().err
    argv = launched[-1]
    ignore = layout.notebooks_ignore_path(tmp_project)
    assert ignore.read_text(encoding="utf-8") == layout.SELF_IGNORE_CONTENT
    assert _values(argv, "-v") == _base_binds(tmp_project)
    assert argv[-1] == "--ServerApp.preferred_dir=/work/notebooks"
    assert probes == []

    口 = Step(step_num=3, name="A typed notebook folder",
             purpose="Outside the project: created and bound read-write at "
                     "/notebooks; inside it: reached at its /work path")
    outside = tmp_project.parent / f"{tmp_project.name}-nb" / "analysis"
    assert cli_main(["jupyter", env, "--port", "8890",
                     "--notebook-dir", str(outside)]) == 0, capsys.readouterr().err
    argv = launched[-1]
    assert outside.is_dir()
    assert _values(argv, "-v") == _base_binds(tmp_project) + [
        f"{outside.resolve().as_posix()}:/notebooks"]
    assert argv[-1] == "--ServerApp.preferred_dir=/notebooks"
    assert _values(probes[-1], "-v")[-1].endswith(":/notebooks")
    inside = tmp_project / "analysis"
    assert cli_main(["jupyter", env, "--port", "8890",
                     "--notebook-dir", str(inside)]) == 0, capsys.readouterr().err
    assert _values(launched[-1], "-v") == _base_binds(tmp_project)
    assert launched[-1][-1] == "--ServerApp.preferred_dir=/work/analysis"

    口 = Step(step_num=4, name="Shell and exec with no extra row",
             purpose="The base binds only, no JupyterLab flags, no check")
    probes.clear()
    assert cli_main(["shell", env]) == 0, capsys.readouterr().err
    assert cli_main(["exec", env, "python", "-c", "print(1)"]) == 0
    for argv in launched[-2:]:
        assert _values(argv, "-v") == _base_binds(tmp_project)
        assert not any(a.startswith("--ServerApp.") for a in argv)
    assert launched[-1][-3:] == ["python", "-c", "print(1)"]
    assert probes == []


@workflow(purpose="A4: a session's extra bind that comes up empty in the bind "
                  "check refuses the session, naming the bind and its host "
                  "path, and nothing starts; a check that cannot run prints "
                  "one note and the session starts, as a launch does")
def test_a_session_bind_that_comes_up_empty_refuses_the_session(
        tmp_project, monkeypatch, capsys, launched):
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", scenario.env_name)
    wired = ["shell", "--method", str(folder), "--module", module]

    口 = Step(step_num=1, name="The method bind comes up empty",
             purpose="The probe sees the project and cache but an empty /method")
    stub_bind_probe(monkeypatch, "visible", empty=("/method",))
    assert cli_main(wired) == 1
    err = capsys.readouterr().err
    assert "/method" in err and folder.resolve().as_posix() in err
    assert "Nothing was started" in err
    assert launched == []

    口 = Step(step_num=2, name="The check cannot run",
             purpose="One note; the session starts")
    stub_bind_probe(monkeypatch, OSError("docker is not running"))
    assert cli_main(wired) == 0
    err = capsys.readouterr().err
    assert err.count("Note: could not check") == 1
    assert "docker is not running" in err
    assert len(launched) == 1
