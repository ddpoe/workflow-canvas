"""Every session carries the command that starts it again.

Test plan row X11 (US-6). ``WFC_SESSION_RELAUNCH`` is set in every session
container, with or without run and sample lookups: the ``wfc`` command for
the verb that ran (``jupyter``, ``shell``, ``exec`` with its command), spelled
from the session's facts with host paths and quoted for a shell. It holds no
address and no token. A step's container gets none: the dispatch's whole
vocabulary is pinned by ``tests/test_contracts_wfc_vocabulary.py::
test_dispatch_forwards_exactly_the_wfc_vocabulary``, unchanged.

The project is built through the scenario harness; the container launch is
stubbed at the dev loop's subprocess call. Does not prove: that the command
typed in a real shell opens the same session (its argv is compared instead).
"""
from __future__ import annotations

import shlex
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes.docker import (
    container_variables,
    stub_bind_probe,
    stub_dev_loop_launch,
    stub_docker_bridge_gateway,
    stub_host_platform,
)
from wfc.cli import cli_main

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_RELAUNCH = "WFC_SESSION_RELAUNCH"
_YAML = ("inputs:\n  data:\n    type: .csv\n    required: true\n"
         "outputs:\n  result:\n    type: .csv\n    required: true\n"
         "executor: local\nenv: {env}\ngpus: false\n")


def _folder(parent: Path, env: str) -> Path:
    folder = parent / "probe dir" / "probe"
    folder.mkdir(parents=True)
    (folder / "method.yaml").write_text(_YAML.format(env=env), encoding="utf-8")
    (folder / "probe.py").write_text("print('hi')\n", encoding="utf-8")
    return folder


@workflow(purpose="X11: WFC_SESSION_RELAUNCH, for wfc shell, exec and jupyter, "
                  "env-only and wired, splits back into the command that ran; "
                  "it holds neither the session's lookup address nor its "
                  "token; a session started without lookups carries it too")
def test_every_session_carries_the_command_that_starts_it_again(
        tmp_project, monkeypatch, capsys):
    scenario, module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name
    folder = str(_folder(tmp_project.parent / f"{tmp_project.name}-m", env).resolve())
    seen: list[list[str]] = []
    client_envs = stub_dev_loop_launch(monkeypatch, lambda argv: seen.append(list(argv)) or 0)
    stub_bind_probe(monkeypatch, "visible")

    口 = Step(step_num=1, name="Each verb, env-only and wired",
             purpose="The variable splits into the typed command; no address or "
                     "token in it")
    typed = [
        ["shell", "--env", env, "--sample", "s1"],
        ["exec", "--env", env, "python", "-c", "print('a b')"],
        ["jupyter", "--env", env, "--sample", "s1"],
        ["shell", "--method", folder, "--module", module, "--sample", "s1",
         "--params", '{"k": 1}'],
        ["jupyter", "--method", folder, "--module", module, "--sample", "s1",
         "--params", '{"k": 1}'],
    ]
    for argv in typed:
        assert cli_main(argv) == 0, capsys.readouterr().err
    assert len(seen) == len(typed)
    for argv, launched, client_env in zip(typed, seen, client_envs):
        variables = container_variables(launched, client_env)
        relaunch = variables[_RELAUNCH]
        assert shlex.split(relaunch) == ["wfc", *argv]
        assert variables["WFC_READER_TOKEN"] not in relaunch
        assert urlsplit(variables["WFC_READER_URL"]).netloc not in relaunch
        assert "token" not in relaunch.lower() and "http" not in relaunch

    口 = Step(step_num=2, name="A session without lookups",
             purpose="Docker on Linux names no gateway: no reader variables, the "
                     "relaunch command all the same")
    stub_host_platform(monkeypatch, "linux")
    stub_docker_bridge_gateway(monkeypatch, None)
    assert cli_main(["exec", "--env", env, "python", "-V"]) == 0
    variables = container_variables(seen[-1], client_envs[-1])
    assert "WFC_READER_URL" not in variables
    assert shlex.split(variables[_RELAUNCH]) == ["wfc", "exec", "--env", env, "python", "-V"]
