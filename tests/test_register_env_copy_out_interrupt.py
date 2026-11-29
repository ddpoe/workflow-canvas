"""Ctrl-C during register-env's list-only solve build ends with one line, exit 130.

A conda env on a Windows host is registered through the production verb
(``wfc.environments.verbs.register_env``), so the registration first builds
the solve recipe's explicit-list stage to a host folder. Docker is faked at
its subprocess edges as in ``test_register_env_log_commands`` (the same
edges, reused); the build client is replaced at
``wfc.environments.docker.build``, which raises ``BuildInterruptedError`` for
the list-only build, as it does once a Ctrl-C has ended the client.
"""

from __future__ import annotations

import json

from axiom_annotations import Step, workflow

from tests.fixtures.fakes import (
    fake_conda_list_explicit,
    fake_conda_solve_capture,
    fake_pip_freeze,
    stub_docker_build,
    stub_host_conda_platform,
)
from tests.test_register_env_log_commands import ENV, FIXTURES, _conda_env, _Edges
from wfc import layout
from wfc.environments import progress


def _recorded(project) -> bool:
    manifest = layout.env_manifest_path(project)
    return manifest.exists() and ENV in json.loads(
        manifest.read_text(encoding="utf-8")).get("envs", {})


@workflow(purpose="Ctrl-C during register-env's list-only solve build ends with "
                  "the same one plain line the image build's Ctrl-C gets, "
                  "naming the log, exit 130, no traceback; no image build "
                  "follows, no container is touched and nothing is recorded")
def test_ctrl_c_during_the_list_only_build_ends_with_one_line_and_records_nothing(
        tmp_project, monkeypatch, capsys, tmp_path_factory):
    """A Ctrl-C in the list-only build ends as the image build's does."""
    from wfc.environments import verbs
    from wfc.environments.docker import BuildInterruptedError

    口 = Step(step_num=1, name="A Windows conda env whose solve build is stopped",
             purpose="The host solves for linux-64, so the registration starts "
                     "with the list-only build; that build is stopped by Ctrl-C")
    conda_root = _conda_env(tmp_path_factory.mktemp("host"))
    stub_host_conda_platform(monkeypatch, "win-64")
    fake_conda_list_explicit(monkeypatch,
                             (FIXTURES / "win-64-explicit-list.txt").read_text(
                                 encoding="utf-8"))
    fake_conda_solve_capture(
        monkeypatch,
        from_history=(FIXTURES / "from-history.yml").read_text(encoding="utf-8"),
        list_json=json.loads((FIXTURES / "conda-list.json").read_text(
            encoding="utf-8")))
    fake_pip_freeze(monkeypatch, "")
    edges = _Edges(monkeypatch, conda_root)
    builds: list[dict] = []

    def stopped_list_build(build_dir, tag, labels=None, **kwargs):
        builds.append({"tag": tag, **kwargs})
        if kwargs.get("target") is not None:
            raise BuildInterruptedError(client_ended=True)

    stub_docker_build(monkeypatch, stopped_list_build)

    口 = Step(step_num=2, name="Register the env", purpose="The production verb")
    rc = verbs.register_env(ENV, spec=f"conda:{ENV}", docker_gate=lambda: None)
    err = capsys.readouterr().err

    口 = Step(step_num=3, name="One plain line naming the log, exit 130",
             purpose="Besides the phase lines, stderr holds only the Stopped "
                     "line, which names the log; no traceback")
    assert rc == 130, err
    (log,) = sorted(layout.register_env_log_dir(tmp_project).glob(f"{ENV}-*.log"))
    others = [ln for ln in err.splitlines()
              if not ln.startswith(progress.LINE_PREFIX)]
    assert others == ["Stopped: the image build was stopped and nothing was "
                      f"recorded. (log: {log})"]
    assert "Traceback" not in err

    口 = Step(step_num=4, name="No image build, no container, nothing recorded",
             purpose="The stopped build was the list-only one and the only "
                     "one; Docker was asked for nothing after it")
    assert len(builds) == 1 and builds[0]["tag"] is None, builds
    assert builds[0]["target"] == "explicit-list"
    assert edges.docker == [], edges.docker
    assert not _recorded(tmp_project)
    assert not layout.env_build_dir(tmp_project, ENV).exists()
