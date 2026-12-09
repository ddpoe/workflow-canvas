"""A real JupyterLab, started by ``wfc jupyter``, opens the notebook folder.

Everywhere else the JupyterLab flags are read off the argv the dev loop
built. Here ``wfc jupyter`` resolves a registered env whose image holds
JupyterLab, over a real project, and Docker starts the argv it built; the
server is then asked, through its own API and the token it printed, where its
file browser opens and what it lists at ``/work`` and in the notebook folder.

The one change to the argv: ``-it`` becomes ``-d``, since a test has no
terminal to attach. Everything else, the binds, the variables and the
JupyterLab flags, is the session's own. The container is stopped by the
project label wfc gives it.
"""
from __future__ import annotations

import json
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.conftest import requires_docker
from tests.fixtures.conftest import write_env_record

pytestmark = [pytest.mark.integration, requires_docker]

REPO = Path(__file__).resolve().parents[2]
JUPYTER_IMAGE = "local/wfc-test-jupyter"
#: How long the server may take to print its token and answer.
STARTUP_SECONDS = 90


@pytest.fixture(scope="module")
def jupyter_image() -> str:
    """Build the JupyterLab fixture image; return its bare sha256 digest."""
    build = subprocess.run(
        ["docker", "build", "-t", f"{JUPYTER_IMAGE}:latest", "-f",
         str(REPO / "tests" / "fixtures" / "Dockerfile.jupyter"),
         str(REPO / "tests" / "fixtures")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=900,
    )
    if build.returncode != 0:
        pytest.fail(f"docker build of the JupyterLab image failed:\n{build.stderr}")
    image_id = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", f"{JUPYTER_IMAGE}:latest"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return image_id.removeprefix("sha256:")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _logs(container: str) -> str:
    out = subprocess.run(["docker", "logs", container], capture_output=True,
                         text=True, encoding="utf-8", errors="replace")
    return out.stdout + out.stderr


def _token(container: str) -> str:
    """Wait for the server to print its URL; return the token in it."""
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        found = re.search(r"\?token=([0-9a-f]+)", _logs(container))
        if found:
            return found.group(1)
        time.sleep(1)
    pytest.fail(f"JupyterLab printed no token:\n{_logs(container)}")


def _get(port: int, path: str, token: str, method: str = "GET",
         body: dict | None = None) -> bytes:
    """Ask the server; retry until it answers or the startup time runs out."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method,
        headers={"Authorization": f"token {token}",
                 "Content-Type": "application/json"})
    deadline = time.monotonic() + STARTUP_SECONDS
    while True:
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.read()
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def _names(port: int, folder: str, token: str) -> set[str]:
    listing = json.loads(_get(port, f"/api/contents/{folder}", token))
    return {entry["name"] for entry in listing["content"]}


def _lan_address() -> str | None:
    """This machine's address on its network (not loopback), or None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("10.255.255.255", 1))
        except OSError:
            return None
        address = probe.getsockname()[0]
    return None if address.startswith("127.") else address


@workflow(purpose="Case 13: a real JupyterLab started by wfc jupyter on a "
                  "registered env prints one link that opens JupyterLab's page "
                  "on this computer only, shows none of JupyterLab's own "
                  "output, reports the notebook folder as where its browser "
                  "opens, lists both /work and that folder, saves a script's "
                  "checkpoint under .ipynb_checkpoints/ beside it, and is gone "
                  "after the stop")
def test_a_real_jupyterlab_opens_the_notebook_folder_and_reaches_work(
        tmp_project, jupyter_image, monkeypatch, capsys, quiet_update_check):
    import threading

    from wfc import layout
    from wfc.cli import cli_main
    from wfc.environments.containers import container_labels, list_containers, stop_containers

    口 = Step(step_num=1, name="Start wfc jupyter for real",
             purpose="An env-only session on a registered env whose image holds "
                     "JupyterLab; Docker runs the argv the dev loop built, "
                     "without a terminal; the browser opener is the suite's spy")
    write_env_record(tmp_project, "lab-env", image=JUPYTER_IMAGE, digest=jupyter_image)
    port = _free_port()
    codes: list[int] = []
    session = threading.Thread(target=lambda: codes.append(
        cli_main(["jupyter", "lab-env", "--port", str(port)])), daemon=True)
    session.start()
    out = err = ""
    try:
        deadline = time.monotonic() + STARTUP_SECONDS
        while "JupyterLab is ready" not in out and session.is_alive():
            assert time.monotonic() < deadline, out + err
            captured = capsys.readouterr()
            out, err = out + captured.out, err + captured.err
            time.sleep(0.5)
        found = re.search(rf"http://127\.0\.0\.1:{port}/lab\?token=([0-9a-f]+)", out)
        assert found, out + err
        token = found.group(1)

        口 = Step(step_num=2, name="The one link",
                 purpose="It answers with JupyterLab's page; the port on this "
                         "machine's network address is refused; wfc's output "
                         "holds no :8888 link")
        with urllib.request.urlopen(found.group(0), timeout=10) as response:
            assert response.status == 200
            assert "jupyter-config-data" in response.read().decode("utf-8")
        lan = _lan_address()
        if lan is not None:
            with socket.socket() as sock:
                sock.settimeout(5)
                assert sock.connect_ex((lan, port)) != 0
        assert ":8888" not in out + err

        口 = Step(step_num=3, name="Where the browser opens",
                 purpose="The page config JupyterLab serves names the notebook "
                         "folder's container path as its preferred path")
        page = _get(port, "/lab", token).decode("utf-8")
        config = json.loads(re.search(
            r'<script id="jupyter-config-data" type="application/json">(.*?)</script>',
            page, re.S).group(1))
        assert config["preferredPath"].strip("/") == "work/notebooks", config

        口 = Step(step_num=4, name="What it reaches",
                 purpose="The browser's root lists /work, and /work/notebooks "
                         "holds the session's starter notebook")
        assert "work" in _names(port, "", token)
        assert {"methods", "notebooks"} <= _names(port, "work", token)
        notebook = layout.notebook_filename(env="lab-env")
        assert notebook in _names(port, "work/notebooks", token)

        口 = Step(step_num=5, name="A saved script's checkpoint",
                 purpose="Saving a .py through the contents API and checkpointing "
                         "it as JupyterLab's editor does writes "
                         ".ipynb_checkpoints/<name>-checkpoint.py beside it")
        _get(port, "/api/contents/work/notebooks/probe.py", token, "PUT",
             {"type": "file", "format": "text", "content": "x = 1\n"})
        _get(port, "/api/contents/work/notebooks/probe.py/checkpoints", token, "POST")
        checkpoint = (layout.notebooks_dir(tmp_project) / ".ipynb_checkpoints"
                      / "probe-checkpoint.py")
        assert checkpoint.is_file()
    finally:
        stop_containers(container_labels(tmp_project))

    口 = Step(step_num=6, name="Gone after the stop",
             purpose="Closed by its labels, JupyterLab ends: wfc jupyter returns "
                     "with the exit line and no container carries the labels")
    session.join(timeout=60)
    out += capsys.readouterr().out
    assert not session.is_alive() and len(codes) == 1
    assert "JupyterLab stopped. Your notebooks are in" in out
    assert list_containers(container_labels(tmp_project)) == []
