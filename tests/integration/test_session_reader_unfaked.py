"""A real session's container reads the project through its read service.

Test plan row S7. Everywhere else the dev loop's launch is replaced; here
Docker is real. ``wfc exec`` on a registered env starts a container with no
canvas running; a standard-library script inside it reads the session's two
variables and asks the service, speaking its protocol with ``urllib``, for
runs recorded on the host. This file also witnesses the Docker question the
host-reach rule asks on Linux (``docker network inspect bridge``), which
unit tests answer with ``stub_docker_bridge_gateway``.

Does not prove: the Linux row (the bridge gateway bind); run on Docker
Desktop, the container reaches the host at ``127.0.0.1``.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from axiom_annotations import Step, workflow

from tests.conftest import requires_docker
from tests.fixtures.routes import completed_run, write_env_record

pytestmark = [pytest.mark.integration, requires_docker,
              pytest.mark.usefixtures("quiet_update_check")]

_THREAD = "wfc-session-read-service"
#: The exchange folder, under a path the project's ``.gitignore`` ignores.
_EXCHANGE = Path(".wfc") / "cache" / "s7"
#: Seconds either side waits for the other before giving up.
_WAIT = 120

#: The in-container script: standard library only, the service's protocol 1.
_PROBE = '''\
import json, os, sys, time, urllib.error, urllib.request

url = os.environ["WFC_READER_URL"].rstrip("/")
token = os.environ["WFC_READER_TOKEN"]
here = "/work/.wfc/cache/s7"


def ask(query, params, token):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Wfc-Token"] = token
    request = urllib.request.Request(
        url + "/query", method="POST", headers=headers,
        data=json.dumps({"query": query, "params": params}).encode("utf-8"))
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return [answer.status, json.loads(answer.read())]
    except urllib.error.HTTPError as exc:
        return [exc.code, json.loads(exc.read())]


def put(name, value):
    with open(f"{here}/{name}.tmp", "w") as handle:
        json.dump(value, handle)
    os.replace(f"{here}/{name}.tmp", f"{here}/{name}")


first = int(sys.argv[1])
report = {"url": url,
          "first": ask("run", {"run_id": first}, token),
          "refused": ask("run", {"run_id": first}, None)}
put("first.json", report)
deadline = time.time() + %(wait)d
while not os.path.exists(f"{here}/second_id") and time.time() < deadline:
    time.sleep(0.2)
second = int(open(f"{here}/second_id").read())
report["second"] = ask("run", {"run_id": second}, token)
put("report.json", report)
''' % {"wait": _WAIT}


def _wait_for(path: Path, alive) -> bool:
    deadline = time.monotonic() + _WAIT
    while time.monotonic() < deadline:
        if path.exists():
            return True
        if not alive():
            return path.exists()
        time.sleep(0.2)
    return False


def _refuses(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(5)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _remove_project_containers(root: Path) -> list[str]:
    """Remove any container still carrying the project's label; return their ids."""
    from wfc.environments.containers import container_labels

    filters = [arg for name, value in container_labels(root).items()
               for arg in ("--filter", f"label={name}={value}")]
    ids = subprocess.run(["docker", "ps", "-aq", *filters], capture_output=True,
                         text=True, timeout=60).stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, timeout=60)
    return ids


@workflow(purpose="S7: through the real `wfc exec` on a registered env, with no "
                  "canvas running, a standard-library script in the container "
                  "reads WFC_READER_URL and WFC_READER_TOKEN and gets a run "
                  "recorded on the host from the session read service; a run "
                  "recorded while the container is up is found by a second "
                  "request; a request without the token is refused; after the "
                  "command returns the port is closed")
def test_a_session_container_reads_runs_recorded_on_the_host(
        tmp_project, monkeypatch, fixture_container_image):
    from wfc.cli import cli_main

    口 = Step(step_num=1, name="A run on the host and a registered env",
             purpose="The run is recorded through production's phases; the env "
                     "names the real fixture image")
    first = completed_run(tmp_project, monkeypatch=monkeypatch, method="seg",
                          module="mod", sample="s")
    write_env_record(tmp_project, "dev-env", image="local/wfc-test-minimal",
                     digest=fixture_container_image)
    exchange = tmp_project / _EXCHANGE
    exchange.mkdir(parents=True)
    (exchange / "probe.py").write_text(_PROBE, encoding="utf-8", newline="\n")

    口 = Step(step_num=2, name="wfc exec runs the script",
             purpose="The command runs on its own thread, the container in the "
                     "foreground under it, as a user's would")
    outcome: dict = {}

    def run():
        try:
            outcome["rc"] = cli_main(["exec", "dev-env", "python3",
                                      f"/work/{_EXCHANGE.as_posix()}/probe.py",
                                      str(first.run_id)])
        except BaseException as exc:  # noqa: BLE001 - asserted below
            outcome["error"] = exc

    command = threading.Thread(target=run, name="s7-wfc-exec")
    command.start()
    try:
        口 = Step(step_num=3, name="A second run while the container is up",
                 purpose="Recorded after the script's first answer, before its "
                         "second request")
        assert _wait_for(exchange / "first.json", command.is_alive), outcome
        second = completed_run(tmp_project, monkeypatch=monkeypatch, method="seg",
                               module="mod", sample="s2")
        (exchange / "second_id.tmp").write_text(str(second.run_id), encoding="utf-8")
        (exchange / "second_id.tmp").replace(exchange / "second_id")
        command.join(timeout=_WAIT + 60)
    finally:
        if command.is_alive():
            _remove_project_containers(tmp_project)
            command.join(timeout=60)
    assert outcome.get("rc") == 0, outcome

    口 = Step(step_num=4, name="What the container got",
             purpose="Both runs, by id; the request without the token refused")
    report = json.loads((exchange / "report.json").read_text(encoding="utf-8"))
    status, body = report["first"]
    assert status == 200 and body["protocol"] == 1, body
    assert [r["id"] for r in body["rows"]] == [first.run_id]
    assert body["rows"][0]["sample"] == "s" and body["rows"][0]["status"] == "completed"
    status, body = report["second"]
    assert status == 200, body
    assert [r["id"] for r in body["rows"]] == [second.run_id]
    assert body["rows"][0]["sample"] == "s2"
    status, body = report["refused"]
    assert status == 401 and body["error"]["kind"] == "token-refused", body

    口 = Step(step_num=5, name="After the command returns",
             purpose="The port refuses, the service's thread has ended, and no "
                     "container of the project is left")
    url = urlsplit(report["url"])
    assert url.hostname == "host.docker.internal"
    assert _refuses(url.port)
    assert not any(t.name == _THREAD and t.is_alive() for t in threading.enumerate())
    assert _remove_project_containers(tmp_project) == []


def test_docker_names_a_private_bridge_gateway():
    """Docker answers the default bridge's gateway as a private IPv4 address.

    On Docker Desktop the address lies inside Docker's VM and is never
    listened on; the answer's shape is what the Linux rule reads.
    """
    from wfc.environments.docker import bridge_gateway
    from wfc.environments.host_reach import host_reach

    answer = bridge_gateway()
    assert answer is not None
    address = ipaddress.ip_address(answer)
    assert address.version == 4 and address.is_private and not address.is_unspecified
    assert host_reach("docker", "linux", answer).bind_host == answer
