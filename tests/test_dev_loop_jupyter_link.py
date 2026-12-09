"""``wfc jupyter`` prints one correct link, stays quiet, opens the browser when JupyterLab answers.

Test plan X8 and X9 (US-6). ``wfc jupyter`` runs through ``cli_main`` over a
project built by the scenario harness; the launch without the terminal is
the registered fake ``fake_jupyterlab``, which answers JupyterLab's no-token
address over real HTTP on the published host port, so the dev loop's own
wait, banner, browser opener (the suite's ``stub_browser_open``) and stop run
for real. Does not prove: that Docker starts the container or that a real
JupyterLab takes the token (case 13, ``-m integration``).
"""
from __future__ import annotations

import json
import random
import socket

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes import fake_jupyterlab, fake_leftover_daemon, stub_browser_open
from wfc import layout
from wfc.cli import cli_main
from wfc.execution.session import KEEP_TERMINAL_OPEN

pytestmark = pytest.mark.usefixtures("quiet_update_check")

PRINTS = [f"[I jupyter] line {i}: http://127.0.0.1:8888/lab?token=..." for i in range(25)]


def _free_port() -> int:
    """A free port below every system's ephemeral range (Linux 32768 up, Windows
    and macOS 49152 up), so no ``bind(0)`` -- the session's read service, a
    connection in another worker -- can be handed it before the fake binds it."""
    for port in random.sample(range(20000, 30000), 500):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port between 20000 and 29999")


def _variables(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, flag in enumerate(argv) if flag == "-e"]


@pytest.fixture
def env(tmp_project, monkeypatch) -> str:
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    return scenario.env_name


@workflow(purpose="X8: wfc jupyter on a host port other than 8888 publishes it on "
                  "127.0.0.1 only, gives JupyterLab a token of its own per "
                  "launch, prints the one link with that port and token, opens "
                  "the browser on it once after JupyterLab answers, and on "
                  "Ctrl+C prints where the notebooks are; the token is in no "
                  "notebook, relaunch command or argv")
def test_jupyter_prints_one_link_with_its_port_and_token_and_opens_it(
        tmp_project, env, monkeypatch, capsys):
    port = _free_port()
    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened)
    lab = fake_jupyterlab(monkeypatch, prints=PRINTS, interrupt="after-answer")

    口 = Step(step_num=1, name="Launch",
             purpose="The argv publishes 127.0.0.1:<port>:8888 with no terminal "
                     "flag and takes the token from the client's environment")
    assert cli_main(["jupyter", env, "--port", str(port)]) == 0
    out, err = capsys.readouterr()
    ((argv, client_env),) = lab.launches
    assert argv[argv.index("-p") + 1] == f"127.0.0.1:{port}:8888"
    assert not {"-it", "-t", "-i", "--tty", "--interactive"} & set(argv)
    assert "JUPYTER_TOKEN" in _variables(argv)
    (token,) = lab.tokens
    assert len(token) >= 32
    assert token not in " ".join(argv)

    口 = Step(step_num=2, name="The one link, opened once it answered",
             purpose="The banner holds the link; the opener was called once with "
                     "it, after the fake answered; no :8888 link is shown")
    link = f"http://127.0.0.1:{port}/lab?token={token}"
    assert lab.answers >= 1 and opened == [link]
    notebooks = layout.notebooks_dir(tmp_project).resolve()
    notebook = layout.notebook_filename(env=env)
    assert out.startswith(f"Starting JupyterLab in env {env} ...\n")
    assert (f"JupyterLab is ready:\n\n  {link}\n\nIt is open in your browser. 127.0.0.1 "
            f"means this computer: the link works only here.\nNotebooks are saved in "
            f"{notebooks} (this session's notebook: {notebook}).\nKeep this window "
            f"open while you work. Press Ctrl+C here to stop the session.\n") in out
    assert ":8888" not in out + err
    assert KEEP_TERMINAL_OPEN not in err

    口 = Step(step_num=3, name="Ctrl+C",
             purpose="One interrupt: the exit line names the notebook folder")
    assert lab.interrupted == 1
    assert out.endswith(f"JupyterLab stopped. Your notebooks are in {notebooks}.\n")

    口 = Step(step_num=4, name="The token stays out of files",
             purpose="Not in the starter notebook (cells, metadata, relaunch "
                     "command); a second launch gets another token")
    text = (notebooks / notebook).read_text(encoding="utf-8")
    assert token not in text
    relaunch = json.loads(text)["metadata"]["wfc"]
    assert token not in json.dumps(relaunch)
    assert cli_main(["jupyter", env, "--port", str(port), "--no-open"]) == 0
    first, second = lab.tokens
    assert first != second and len(opened) == 1


@pytest.mark.parametrize("flag, result", [("--no-open", True), (None, False)],
                         ids=["no-open", "no-browser"])
def test_no_open_or_no_browser_changes_one_banner_line(env, monkeypatch, capsys,
                                                       flag, result):
    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened, result=result)
    fake_jupyterlab(monkeypatch, interrupt="after-answer")
    port = _free_port()
    argv = ["jupyter", env, "--port", str(port)] + ([flag] if flag else [])
    assert cli_main(argv) == 0
    out = capsys.readouterr().out
    assert len(opened) == (0 if flag else 1)
    assert ("\n\nOpen the link in your browser. 127.0.0.1 means this computer: the "
            "link works only here.\n") in out
    assert "It is open in your browser." not in out


@pytest.mark.parametrize("verbose", [False, True], ids=["quiet", "verbose"])
@workflow(purpose="X9: without --verbose nothing JupyterLab prints reaches the "
                  "window; with it every line does")
def test_jupyterlab_output_shows_only_with_verbose(env, monkeypatch, capsys, verbose):
    fake_jupyterlab(monkeypatch, prints=PRINTS, interrupt="after-answer")
    port = _free_port()
    口 = Step(step_num=1, name="Run and stop",
             purpose="The fake prints 25 lines, answers, then Ctrl+C")
    assert cli_main(["jupyter", env, "--port", str(port)]
                    + (["--verbose"] if verbose else [])) == 0
    out, err = capsys.readouterr()
    口 = Step(step_num=2, name="What reached the window",
             purpose="All 25 lines with --verbose, none without")
    shown = [line for line in PRINTS if line in out + err]
    assert shown == (PRINTS if verbose else [])


@workflow(purpose="X9: JupyterLab that ends before it answers gives its last 20 "
                  "lines, the observed exit code on a last Cause: line, a "
                  "non-zero exit, no banner and no browser")
def test_jupyterlab_that_stops_before_answering_shows_its_last_lines(
        env, monkeypatch, capsys):
    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened)
    fake_jupyterlab(monkeypatch, prints=PRINTS, answers=False, exit_code=3)
    口 = Step(step_num=1, name="Run", purpose="The fake ends with code 3, unanswered")
    assert cli_main(["jupyter", env, "--port", str(_free_port())]) == 3
    out, err = capsys.readouterr()
    口 = Step(step_num=2, name="Its last lines",
             purpose="d-30 3d: the error, the last 20 lines indented, Cause: last")
    expected = ("ERROR: JupyterLab stopped before it could be opened. The last lines it "
                "printed:\n" + "".join(f"  {line}\n" for line in PRINTS[-20:])
                + "Cause: the session ended with exit code 3.\n")
    assert expected in err and err.rstrip().endswith("exit code 3.")
    assert PRINTS[4] not in err
    assert "JupyterLab is ready" not in out and opened == []


def test_a_slow_answer_says_wfc_is_still_waiting_once(env, monkeypatch, capsys):
    # The answer comes after Windows' refusal of a connect to a port no one
    # listens on (about 2 seconds of retries): sooner, the first ask can reach
    # the answer within its own retries and never see a slow moment.
    fake_jupyterlab(monkeypatch, answer_after_s=3.0, interrupt="after-answer",
                    slow_after_s=0.3)
    assert cli_main(["jupyter", env, "--port", str(_free_port())]) == 0
    out = capsys.readouterr().out
    line = ("JupyterLab has not answered after 0.3 seconds. wfc is still waiting. To "
            "see what JupyterLab prints, stop with Ctrl+C and run the command again "
            "with --verbose.\n")
    assert out.count(line) == 1
    assert out.index(line) < out.index("JupyterLab is ready:")


def test_ctrl_c_before_the_answer_opens_nothing_and_says_where_notebooks_are(
        tmp_project, env, monkeypatch, capsys):
    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened)
    fake_jupyterlab(monkeypatch, answer_after_s=60, interrupt="before-answer")
    assert cli_main(["jupyter", env, "--port", str(_free_port())]) == 0
    out = capsys.readouterr().out
    assert opened == [] and "JupyterLab is ready" not in out
    notebooks = layout.notebooks_dir(tmp_project).resolve()
    assert out.endswith(f"JupyterLab stopped. Your notebooks are in {notebooks}.\n")


@workflow(purpose="X9: a JupyterLab that does not end on Ctrl+C has its container "
                  "stopped by the session's labels; the container is gone and the "
                  "exit line prints")
def test_ctrl_c_stops_a_container_that_stays_by_its_session_labels(
        tmp_project, env, monkeypatch, capsys):
    daemon = fake_leftover_daemon(monkeypatch)
    fake_jupyterlab(monkeypatch, interrupt="after-answer", on_interrupt="stays",
                    daemon=daemon)
    口 = Step(step_num=1, name="Run and Ctrl+C", purpose="The fake ignores the interrupt")
    assert cli_main(["jupyter", env, "--port", str(_free_port())]) == 0
    口 = Step(step_num=2, name="Gone", purpose="No container runs; the exit line printed")
    assert daemon.running == {}
    assert "JupyterLab stopped. Your notebooks are in" in capsys.readouterr().out


def test_jupyterlab_ending_by_itself_prints_the_exit_line_and_its_code(
        tmp_project, env, monkeypatch, capsys):
    import threading
    import time

    daemon = fake_leftover_daemon(monkeypatch)
    fake_jupyterlab(monkeypatch, daemon=daemon)
    codes: list[int] = []
    run = threading.Thread(target=lambda: codes.append(
        cli_main(["jupyter", env, "--port", str(_free_port())])), daemon=True)
    run.start()
    deadline = time.monotonic() + 30
    while not daemon.running and time.monotonic() < deadline:
        time.sleep(0.02)
    (cid,) = daemon.running
    out = ""
    while "JupyterLab is ready" not in out and run.is_alive():
        out += capsys.readouterr().out
        time.sleep(0.05)
    daemon.running.pop(cid)
    run.join(timeout=30)
    out += capsys.readouterr().out
    assert codes == [137]
    notebooks = layout.notebooks_dir(tmp_project).resolve()
    assert out.endswith(f"JupyterLab stopped. Your notebooks are in {notebooks}.\n")


def test_a_jupyterlab_that_refuses_wfcs_token_is_never_ready(env, monkeypatch, capsys):
    """Another JupyterLab on the port answers ``/api`` but refuses the token: wfc keeps waiting.

    No banner and no browser while it is asked; when the launch ends by
    itself the early-stop text prints.
    """
    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened)
    lab = fake_jupyterlab(monkeypatch, takes_token=False, ends_after_s=1.5, exit_code=3)
    assert cli_main(["jupyter", env, "--port", str(_free_port())]) == 3
    out, err = capsys.readouterr()
    assert lab.refused >= 1 and lab.answers == 0
    assert opened == []
    assert "JupyterLab is ready" not in out
    assert "JupyterLab stopped before it could be opened" in err
