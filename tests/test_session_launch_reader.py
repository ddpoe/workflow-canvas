"""Every dev-loop session runs its read service for as long as the container runs.

Test plan rows S2 and S3. ``wfc jupyter``, ``wfc shell``, ``wfc exec`` and a
``--notebook`` relaunch each start the session read service before the
container and stop it when the dev-loop verb returns, however it returns;
the container's variables carry its address and token, the token through
the Docker client's environment (a bare ``-e NAME``), never the argv. How the container
reaches the host is Environments' rule, checked by its decision table; with
no address the session starts without the service, after one note.

The project is built through the scenario harness; the container launch is
stubbed at the dev loop's subprocess call, and the request answered during
the launch goes to the real service over a real socket. Docker's bridge
gateway is stubbed at its Docker seam. Does not prove: that a real
container reaches the service (the integration case does, on Docker
Desktop).
"""
from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes.docker import (
    container_variables,
    stub_dev_loop_launch,
    stub_docker_bridge_gateway,
    stub_host_platform,
)
from wfc import layout
from wfc.cli import cli_main
from wfc.environments.host_reach import ADD_HOST_FLAG, HostReach, host_reach

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_URL, _TOKEN = "WFC_READER_URL", "WFC_READER_TOKEN"
_THREAD = "wfc-session-read-service"


def _variables(argv: list[str]) -> dict[str, str]:
    # Only the argv's ``-e NAME=VALUE`` pairs: a bare ``-e NAME`` (the tokens)
    # takes its value from the Docker client's environment.
    return dict(argv[i + 1].split("=", 1) for i, f in enumerate(argv)
                if f == "-e" and "=" in argv[i + 1])


def _ask(port: int, token: str | None) -> tuple[int, dict]:
    """POST the ``samples`` query to the service at the bind address."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/query", method="POST",
        data=json.dumps({"query": "samples"}).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 **({"X-Wfc-Token": token} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _refuses(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(5)
        return sock.connect_ex(("127.0.0.1", port)) != 0


class _Launch:
    """The stubbed ``docker run``: asks the service while the launch is in progress."""

    def __init__(self, outcome=0):
        self.outcome = outcome
        self.seen: list[dict] = []
        self.client_envs: list[dict[str, str]] = []

    def stub(self, monkeypatch) -> _Launch:
        """Make this the dev loop's launch; it sees each launch's client environment."""
        self.client_envs = stub_dev_loop_launch(monkeypatch, self)
        return self

    def __call__(self, argv):
        variables = container_variables(argv, self.client_envs[-1])
        url = urlsplit(variables[_URL])
        status, body = _ask(url.port, variables[_TOKEN])
        refused, _ = _ask(url.port, None)
        self.seen.append({"argv": list(argv), "host": url.hostname, "port": url.port,
                          "token": variables[_TOKEN], "status": status,
                          "body": body, "refused": refused})
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _no_service_thread() -> bool:
    return not any(t.name == _THREAD and t.is_alive() for t in threading.enumerate())


@workflow(purpose="S2: every launch of wfc jupyter, shell and exec, and a "
                  "--notebook relaunch, runs the read service while the "
                  "container runs: the argv carries its URL and the add-host "
                  "flag and names its token's variable bare, the token itself "
                  "only in the Docker client's environment; a request with "
                  "the token is answered and one "
                  "without is refused, and after the launch returns (exit 0, "
                  "non-zero, or Ctrl-C) the port refuses connections; two "
                  "launches have two tokens and ports")
def test_every_session_launch_runs_the_read_service_while_the_container_runs(
        tmp_project, monkeypatch, capsys):
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name
    launch = _Launch().stub(monkeypatch)

    口 = Step(step_num=1, name="Each verb, and a relaunch from a notebook",
             purpose="The service answers during the launch and is gone after; "
                     "the argv names the token's variable bare and holds no "
                     "token, the Docker client's environment holds it")
    verbs = [["shell", "--env", env], ["exec", env, "python", "-V"],
             ["jupyter", "--env", env, "--port", "8890"]]
    for argv in verbs:
        assert cli_main(argv) == 0, capsys.readouterr().err
    notebook = layout.notebooks_dir(tmp_project) / layout.notebook_filename(env=env)
    assert cli_main(["jupyter", "--notebook", str(notebook), "--port", "8890"]) == 0
    assert len(launch.seen) == 4
    for seen in launch.seen:
        assert seen["host"] == "host.docker.internal"
        assert ADD_HOST_FLAG in seen["argv"]
        bare = [i for i, a in enumerate(seen["argv"]) if a == _TOKEN]
        assert len(bare) == 1 and seen["argv"][bare[0] - 1] == "-e"
        assert not any(seen["token"] in a for a in seen["argv"])
        assert seen["status"] == 200 and seen["body"]["protocol"] == 1
        assert seen["refused"] == 401
        assert _refuses(seen["port"])
    assert len({s["token"] for s in launch.seen}) == 4
    assert len({s["port"] for s in launch.seen}) == 4
    assert _no_service_thread()
    text = notebook.read_text(encoding="utf-8")
    assert not any(s["token"] in text or str(s["port"]) in text for s in launch.seen)

    口 = Step(step_num=2, name="A launch that fails, and one interrupted",
             purpose="The service is stopped on every way out")
    launch.outcome = 3
    assert cli_main(["shell", "--env", env]) == 3
    launch.outcome = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        cli_main(["exec", env, "python", "-V"])
    for seen in launch.seen[-2:]:
        assert seen["status"] == 200 and _refuses(seen["port"])
    assert _no_service_thread()


@pytest.mark.parametrize("engine, platform, gateway, expected", [
    ("docker", "win32", None, HostReach("127.0.0.1", "host.docker.internal", (ADD_HOST_FLAG,))),
    ("docker", "darwin", "172.17.0.1",
     HostReach("127.0.0.1", "host.docker.internal", (ADD_HOST_FLAG,))),
    ("docker", "linux", "172.17.0.1",
     HostReach("172.17.0.1", "host.docker.internal", (ADD_HOST_FLAG,))),
    ("docker", "linux", None, "no address"),
    ("docker", "linux", "0.0.0.0", "no address"),
    ("docker", "linux", "8.8.8.8", "no address"),
    ("docker", "linux", "not-an-ip", "no address"),
    ("docker", "freebsd", "172.17.0.1", "no address"),
    ("apptainer", "linux", None, HostReach("127.0.0.1", "127.0.0.1", ())),
    ("apptainer", "win32", None, HostReach("127.0.0.1", "127.0.0.1", ())),
])
def test_the_host_reach_rule_by_engine_and_platform(engine, platform, gateway, expected):
    """S3: the decision table; never 0.0.0.0; no address says why, keeps the flag."""
    reach = host_reach(engine, platform, gateway)
    if expected == "no address":
        assert reach.bind_host is None and reach.container_host is None
        assert reach.run_flags == (ADD_HOST_FLAG,) and reach.reason
    else:
        assert reach == expected


def test_an_unknown_engine_has_no_rule():
    with pytest.raises(ValueError, match="engine"):
        host_reach("podman", "linux")


@workflow(purpose="S3: on Docker on Linux, the service listens on the bridge "
                  "gateway Docker names; when Docker names none, or 0.0.0.0, "
                  "the session still starts, without the service and its two "
                  "variables, after one note saying why")
def test_a_linux_session_listens_on_the_gateway_or_starts_without_the_reader(
        tmp_project, monkeypatch, capsys):
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name
    stub_host_platform(monkeypatch, "linux")
    seen: list[list[str]] = []
    stub_dev_loop_launch(monkeypatch, lambda argv: seen.append(list(argv)) or 0)

    口 = Step(step_num=1, name="Docker names a gateway",
             purpose="The service listens there; the container uses the host name")
    asked: list[bool] = []
    stub_docker_bridge_gateway(monkeypatch, lambda: asked.append(True) or "127.0.0.1")
    launch = _Launch().stub(monkeypatch)
    assert cli_main(["shell", "--env", env]) == 0
    assert asked and launch.seen[-1]["status"] == 200

    口 = Step(step_num=2, name="Docker names none, or every interface",
             purpose="One note; the session starts with the flag and neither variable")
    stub_dev_loop_launch(monkeypatch, lambda argv: seen.append(list(argv)) or 0)
    for answer in (None, "0.0.0.0"):
        capsys.readouterr()
        stub_docker_bridge_gateway(monkeypatch, answer)
        assert cli_main(["shell", "--env", env]) == 0
        err = capsys.readouterr().err
        assert err.count("this session starts without run and sample lookups") == 1, err
        assert err.count("\nCause: ") == 1, err
        variables = _variables(seen[-1])
        assert _URL not in variables and _TOKEN not in variables
        assert ADD_HOST_FLAG in seen[-1]
    assert _no_service_thread()
