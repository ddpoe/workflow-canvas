"""A ``wfc jupyter`` session's starter notebook, and relaunching from it.

Cases 3 and 4 of the notebooks request: every jupyter session writes a
starter notebook named for what it opened, holding the relaunch command and
the facts in a marked top cell and in its ``wfc`` metadata (wired: a ``ctx``
cell too); the same combination reuses it, refreshing the top cell and the
metadata and keeping the user's cells. ``wfc jupyter --notebook <file>``
opens the session the metadata describes, a typed flag overriding its saved
value; a file with no setup, an unknown format or a saved folder that is
gone is refused. The merge of the saved setup with typed flags is a pure
function with its decision table.

The project is built through the scenario harness; the container launch is
stubbed at the dev loop's subprocess call. Does not prove: that the
notebook runs (its cells are checked as JSON and never executed, request
Part 4), or anything about a real JupyterLab.
"""
from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes.docker import (
    container_variables,
    stub_bind_probe,
    stub_dev_loop_launch,
)
from wfc import layout
from wfc.cli import cli_main
from wfc.execution.session import SessionRequest, merge_saved_setup, relaunch_command

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_YAML = ("inputs:\n  data:\n    type: .csv\n    required: true\n"
         "outputs:\n  result:\n    type: .csv\n    required: true\n"
         "executor: local\nenv: {env}\ngpus: false\n")


def _folder(parent: Path, env: str) -> Path:
    folder = parent / "probe dir" / "probe"
    folder.mkdir(parents=True)
    (folder / "method.yaml").write_text(_YAML.format(env=env), encoding="utf-8")
    (folder / "probe.py").write_text("print('hi')\n", encoding="utf-8")
    return folder


def _values(argv: list[str], flag: str) -> list[str]:
    return [argv[i + 1] for i, f in enumerate(argv) if f == flag]


def _variables(argv: list[str]) -> dict[str, str]:
    # A bare ``-e NAME`` (the token) takes its value from the client's environment.
    return dict(v.split("=", 1) for v in _values(argv, "-e") if "=" in v)


def _without_vars(argv: list[str], names: tuple[str, ...]) -> list[str]:
    """The argv with the ``-e`` pairs of *names* left out (per-launch values)."""
    out, skip = [], False
    for i, arg in enumerate(argv):
        if skip:
            skip = False
            continue
        if arg == "-e" and i + 1 < len(argv) and argv[i + 1].split("=", 1)[0] in names:
            skip = True
            continue
        out.append(arg)
    return out


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _text(cell: dict) -> str:
    return "".join(cell["source"])


class _Launched(list):
    """Each launch's argv; ``client_envs`` the variables its Docker client's environment set."""

    client_envs: list[dict[str, str]]


@pytest.fixture
def launched(monkeypatch) -> _Launched:
    seen = _Launched()
    seen.client_envs = stub_dev_loop_launch(
        monkeypatch, lambda argv: seen.append(list(argv)) or 0)
    stub_bind_probe(monkeypatch, "visible")
    return seen


@workflow(purpose="Case 3: a jupyter session writes its starter notebook under "
                  "the combination's name with the relaunch command and the "
                  "facts in a marked top cell and the wfc metadata, plus a ctx "
                  "cell when wired; the same combination refreshes the top cell "
                  "and metadata and keeps the user's cells; a deleted top cell "
                  "is put back first; an env-only session gets no ctx cell")
def test_a_jupyter_session_writes_its_notebook_and_keeps_the_users_cells(
        tmp_project, monkeypatch, capsys, launched):
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", env)
    wired = ["jupyter", "--method", str(folder), "--module", module, "--sample", "s1",
             "--port", "8890"]

    口 = Step(step_num=1, name="A wired session writes its notebook",
             purpose="Named for module.method@sample in the method folder; the "
                     "top cell and the metadata hold the facts; a ctx cell")
    assert cli_main(wired + ["--params", '{"k": 1}']) == 0, capsys.readouterr().err
    path = folder / layout.notebook_filename(module=module, method="probe", samples=["s1"])
    notebook = _load(path)
    top, ctx = notebook["cells"]
    assert top["cell_type"] == "markdown" and top["metadata"] == {"wfc": {"cell": "session"}}
    relaunch = relaunch_command(notebook["metadata"]["wfc"], folder)
    assert relaunch in _text(top)
    assert shlex.split(relaunch) == ["wfc", "jupyter", "--method", str(folder.resolve()),
                                     "--module", module, "--sample", "s1",
                                     "--params", '{"k": 1}']
    assert env in _text(top) and "s1" in _text(top)
    assert notebook["metadata"]["wfc"] == {
        "format": 1, "env": env, "module": module, "method": "probe",
        "method_dir": str(folder.resolve()), "samples": ["s1"], "params": {"k": 1},
        "parent_run_ids": [], "notebook_dir": str(folder.resolve())}
    assert ctx["cell_type"] == "code"
    assert _text(ctx) == ('from wfc_client import RunContext\n\nctx = RunContext()\n'
                          'data = ctx.input("data")\nparams = ctx.params')

    口 = Step(step_num=2, name="The same combination reuses it",
             purpose="Other params, same name: top cell and metadata refreshed, "
                     "the edited ctx cell and the user's cell kept as they are")
    ctx["source"] = ["ctx = RunContext()  # mine\n"]
    mine = {"cell_type": "code", "execution_count": 3, "id": "user-1",
            "metadata": {"tags": ["keep"]}, "outputs": [], "source": ["x = 1\n", "y = 2"]}
    notebook["cells"].append(mine)
    path.write_text(json.dumps(notebook, indent=1, sort_keys=True), encoding="utf-8")
    assert cli_main(wired + ["--params", '{"k": 2}']) == 0, capsys.readouterr().err
    again = _load(path)
    assert [c["id"] for c in again["cells"]] == [top["id"], ctx["id"], "user-1"]
    assert again["cells"][1:] == [ctx, mine]
    assert '{"k": 2}' in _text(again["cells"][0])
    assert again["metadata"]["wfc"]["params"] == {"k": 2}
    assert sorted(p.name for p in folder.glob("*.ipynb")) == [path.name]

    口 = Step(step_num=3, name="A deleted top cell is put back first",
             purpose="The user's cells follow it unchanged")
    again["cells"] = again["cells"][1:]
    path.write_text(json.dumps(again), encoding="utf-8")
    assert cli_main(wired) == 0, capsys.readouterr().err
    third = _load(path)
    assert third["cells"][0]["metadata"] == {"wfc": {"cell": "session"}}
    assert third["cells"][1:] == [ctx, mine]

    口 = Step(step_num=4, name="An env-only session",
             purpose="<env>@<sample>.ipynb in the project's notebooks/, the top "
                     "cell only")
    assert cli_main(["jupyter", "--env", env, "--sample", "s1", "--port", "8890"]) == 0
    env_path = layout.notebooks_dir(tmp_project) / layout.notebook_filename(
        env=env, samples=["s1"])
    env_notebook = _load(env_path)
    assert len(env_notebook["cells"]) == 1
    assert env_notebook["metadata"]["wfc"] == {
        "format": 1, "env": env, "samples": ["s1"],
        "notebook_dir": str(layout.notebooks_dir(tmp_project).resolve())}
    assert f"wfc jupyter --env {env} --sample s1" in _text(env_notebook["cells"][0])


@workflow(purpose="Case 4: `wfc jupyter --notebook <file>` starts the session "
                  "its metadata describes (same env, variables and binds); a "
                  "flag typed beside it overrides the saved value and the "
                  "metadata is rewritten; no wfc metadata, an unknown format "
                  "and a saved folder that is gone are refused")
def test_a_notebook_relaunches_its_session_and_a_typed_flag_overrides(
        tmp_project, monkeypatch, capsys, launched):
    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", env)

    口 = Step(step_num=1, name="The launch that makes the notebook",
             purpose="A wired session over s1 with params")
    assert cli_main(["jupyter", "--method", str(folder), "--module", module,
                     "--sample", "s1", "--params", '{"k": 1}', "--port", "8890"]) == 0
    made = launched[-1]
    made_vars = container_variables(made, launched.client_envs[-1])
    path = folder / layout.notebook_filename(module=module, method="probe", samples=["s1"])

    口 = Step(step_num=2, name="Relaunch from the notebook",
             purpose="The same image, variables and binds")
    assert cli_main(["jupyter", "--notebook", str(path), "--port", "8890"]) == 0, \
        capsys.readouterr().err
    again_vars = container_variables(launched[-1], launched.client_envs[-1])
    per_launch = ("WFC_READER_URL", "WFC_READER_TOKEN")
    assert _without_vars(launched[-1], per_launch) == _without_vars(made, per_launch)
    assert all(again_vars[name] and made_vars[name] for name in per_launch)
    assert again_vars["WFC_READER_TOKEN"] != made_vars["WFC_READER_TOKEN"]
    assert not any(made_vars[name] in path.read_text(encoding="utf-8")
                   for name in per_launch)

    口 = Step(step_num=3, name="A typed flag overrides",
             purpose="--params beside --notebook: the container gets it, the "
                     "same file's metadata is rewritten to match")
    assert cli_main(["jupyter", "--notebook", str(path), "--params", '{"k": 2}',
                     "--port", "8890"]) == 0, capsys.readouterr().err
    assert json.loads(_variables(launched[-1])["WFC_PARAMS"]) == {"k": 2}
    assert _values(launched[-1], "-v") == _values(made, "-v")
    assert _load(path)["metadata"]["wfc"]["params"] == {"k": 2}
    assert len(list(folder.glob("*.ipynb"))) == 1

    口 = Step(step_num=4, name="Refusals",
             purpose="No wfc metadata, a format this wfc does not know, an env "
                     "typed beside a wired notebook, a saved method folder gone; "
                     "nothing starts")
    count = len(launched)
    plain = tmp_project / "plain.ipynb"
    plain.write_text(json.dumps({"cells": [], "metadata": {}, "nbformat": 4,
                                 "nbformat_minor": 5}), encoding="utf-8")
    assert cli_main(["jupyter", "--notebook", str(plain)]) == 1
    assert "no `wfc` metadata" in capsys.readouterr().err
    newer = _load(path)
    newer["metadata"]["wfc"]["format"] = 99
    future = tmp_project / "future.ipynb"
    future.write_text(json.dumps(newer), encoding="utf-8")
    assert cli_main(["jupyter", "--notebook", str(future)]) == 1
    err = capsys.readouterr().err
    assert "format 99" in err and "format 1" in err
    assert cli_main(["jupyter", "--notebook", str(path), "--env", env]) == 1
    assert "one of the two" in capsys.readouterr().err
    kept = tmp_project / "kept.ipynb"
    shutil.copy(path, kept)
    shutil.rmtree(folder)
    assert cli_main(["jupyter", "--notebook", str(kept)]) == 1
    err = capsys.readouterr().err
    assert "method folder" in err and str(folder.resolve()) in err and "gone" in err
    assert len(launched) == count


def test_a_notebook_whose_saved_notebook_folder_is_gone_is_refused(
        tmp_project, monkeypatch, capsys, launched):
    """A notebook saved in a typed --notebook-dir: with that folder gone,
    ``--notebook`` refuses naming the folder, and nothing starts."""
    scenario, _module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    folder = tmp_project.parent / f"{tmp_project.name}-notebooks"
    folder.mkdir()
    assert cli_main(["jupyter", "--env", scenario.env_name, "--notebook-dir",
                     str(folder), "--port", "8890"]) == 0, capsys.readouterr().err
    (made,) = folder.glob("*.ipynb")
    kept = tmp_project / "kept.ipynb"
    shutil.copy(made, kept)
    shutil.rmtree(folder)
    count = len(launched)
    capsys.readouterr()

    assert cli_main(["jupyter", "--notebook", str(kept)]) == 1
    err = capsys.readouterr().err
    assert "notebook folder" in err and str(folder.resolve()) in err and "gone" in err, err
    assert len(launched) == count


def test_a_wired_sessions_run_context_reads_as_a_session(
        tmp_project, tmp_path, monkeypatch, capsys, launched):
    """The run id a wired session gives its container is the one wfc_client
    takes for a session: a RunContext over it says it is a session, not a
    recorded run."""
    from wfc_client import RunContext

    scenario, module, _up_run, _mid_ref = built_draft_project(tmp_project, monkeypatch)
    folder = _folder(tmp_project.parent / f"{tmp_project.name}-m", scenario.env_name)
    assert cli_main(["shell", "--method", str(folder), "--module", module,
                     "--sample", "s1"]) == 0, capsys.readouterr().err
    run_id = container_variables(launched[-1], launched.client_envs[-1])["WFC_RUN_ID"]

    for name in ("WFC_INPUT_PATHS", "WFC_PARAMS", "WFC_DECLARED_NAMES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WFC_RUN_DIR", str(tmp_path))
    monkeypatch.setenv("WFC_RUN_ID", run_id)
    assert repr(RunContext()).splitlines()[0] == "RunContext: a session, not a recorded run"


_SAVED_WIRED = {"env": "e", "module": "m", "method": "meth", "method_dir": "/x/meth",
                "samples": ["s1"], "params": {"k": 1}, "parent_run_ids": ["a:r1"],
                "notebook_dir": "/x/meth"}
_SAVED_ENV = {"env": "e", "samples": ["a", "b"], "notebook_dir": "/p/notebooks"}
_FROM_WIRED = SessionRequest(method_dir="/x/meth", module="m", samples=("s1",),
                             params='{"k": 1}', parent_entries=("a:r1",),
                             notebook_dir="/x/meth")
_FROM_ENV = SessionRequest(env="e", samples=("a", "b"), notebook_dir="/p/notebooks")


@pytest.mark.parametrize("saved, typed, merged", [
    (_SAVED_WIRED, SessionRequest(), _FROM_WIRED),
    (_SAVED_WIRED, SessionRequest(method_dir="/y/other"),
     SessionRequest(**{**_FROM_WIRED.__dict__, "method_dir": "/y/other"})),
    (_SAVED_WIRED, SessionRequest(module="m2"),
     SessionRequest(**{**_FROM_WIRED.__dict__, "module": "m2"})),
    (_SAVED_WIRED, SessionRequest(samples=("s2",)),
     SessionRequest(**{**_FROM_WIRED.__dict__, "samples": ("s2",)})),
    (_SAVED_WIRED, SessionRequest(params='{"k": 2}'),
     SessionRequest(**{**_FROM_WIRED.__dict__, "params": '{"k": 2}'})),
    (_SAVED_WIRED, SessionRequest(parent_entries=("a:r2", "b:r3")),
     SessionRequest(**{**_FROM_WIRED.__dict__, "parent_entries": ("a:r2", "b:r3")})),
    (_SAVED_WIRED, SessionRequest(notebook_dir="/n"),
     SessionRequest(**{**_FROM_WIRED.__dict__, "notebook_dir": "/n"})),
    (_SAVED_WIRED, SessionRequest(env="e2"),
     SessionRequest(**{**_FROM_WIRED.__dict__, "env": "e2"})),
    (_SAVED_ENV, SessionRequest(), _FROM_ENV),
    (_SAVED_ENV, SessionRequest(env="e2"),
     SessionRequest(**{**_FROM_ENV.__dict__, "env": "e2"})),
    (_SAVED_ENV, SessionRequest(samples=("c",)),
     SessionRequest(**{**_FROM_ENV.__dict__, "samples": ("c",)})),
    (_SAVED_ENV, SessionRequest(notebook_dir="/n"),
     SessionRequest(**{**_FROM_ENV.__dict__, "notebook_dir": "/n"})),
    ({**_SAVED_WIRED, "params": {}}, SessionRequest(),
     SessionRequest(**{**_FROM_WIRED.__dict__, "params": None})),
], ids=["wired-none-typed", "method", "module", "sample", "params", "parents",
        "notebook-dir", "env-beside-wired", "env-none-typed", "env", "env-samples",
        "env-notebook-dir", "empty-params"])
@workflow(purpose="The merge of a notebook's saved setup with typed flags: each "
                  "flag typed replaces its saved value whole, each not typed "
                  "keeps it; an env typed beside a wired setup is kept beside "
                  "the method for the shape check to refuse")
def test_the_saved_setup_and_typed_flags_merge_by_the_table(saved, typed, merged):
    assert merge_saved_setup(saved, typed) == merged


def test_the_relaunch_command_quotes_a_path_a_shell_would_split(tmp_path):
    method_dir = str(tmp_path / "my methods" / "seg")
    facts = {"env": "e", "module": "m", "method": "seg", "method_dir": method_dir,
             "samples": ["s 1"], "params": {"t": "a b"}, "parent_run_ids": ["in:r1"],
             "notebook_dir": str(tmp_path / "nb dir")}
    assert shlex.split(relaunch_command(facts, method_dir)) == [
        "wfc", "jupyter", "--method", method_dir, "--module", "m", "--sample", "s 1",
        "--params", '{"t": "a b"}', "--parent-run-id", "in:r1",
        "--notebook-dir", str(tmp_path / "nb dir")]
