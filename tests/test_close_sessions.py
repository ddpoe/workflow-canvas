"""``wfc close-sessions``: the plan, the question and the apply, through the CLI.

- X3: over the registered model daemon and process table, through
  ``cli_main``: ``--disconnected`` closes the disconnected session and never a
  connected one (one that reads as connected at the second look included);
  ``--all`` lists every session and asks; ids close exactly the sessions
  named, by a 4-character beginning too; an unknown id, an ambiguous
  beginning, no form and two forms refuse and close nothing; no terminal and
  no ``--yes`` refuses.
- X4: closing a connected session ends its launching command: the launch
  returns, ``run_session`` returns the container's code, and the read
  service's port refuses connections afterwards.
"""

from __future__ import annotations

import socket
import threading
import time
from urllib.parse import urlsplit

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.fakes import (
    block_dev_loop_launch,
    fake_build_processes,
    fake_leftover_daemon,
    stub_interactive_prompt,
    stub_terminal,
)
from tests.fixtures.fakes.docker import KILLED_CONTAINER_EXIT
from wfc.cli import cli_main
from wfc.environments import session_labels
from wfc.environments.containers import creator_label

pytestmark = pytest.mark.usefixtures("quiet_update_check")

#: Session ids as Docker gives them: they differ in their first characters.
_JUPYTER = "3f9c2a71" + "1" * 56
_SHELL = "b04e11d8" + "2" * 56
_OTHER_SHELL = "b0c7a2e9" + "3" * 56
_ELSEWHERE = "3f9c9999" + "4" * 56


def _sessions(root, monkeypatch):
    """A connected jupyter, two disconnected shells, another project's session."""
    daemon = fake_leftover_daemon(monkeypatch)
    processes = fake_build_processes(monkeypatch)
    alive = processes.wfc("jupyter", "cellpose")
    gone = processes.wfc("shell", "cellpose")
    reused = processes.wfc("shell", "cellpose")
    processes.kill(gone)
    processes.kill(reused)

    def start(cid, verb, owner, created, notebook=None, project=root):
        daemon.start(session_labels(project, verb=verb, env="cellpose", notebook=notebook,
                                    owner=creator_label(owner.pid, owner.created)),
                     created=created, cid=cid)

    start(_JUPYTER, "jupyter", alive, "2026-12-03 09:14:22 +0100 CET", "cellpose@plate1.ipynb")
    start(_SHELL, "shell", gone, "2026-12-02 17:40:05 +0100 CET")
    start(_OTHER_SHELL, "shell", reused, "2026-12-02 18:02:00 +0100 CET")
    start(_ELSEWHERE, "shell", alive, "2026-12-02 18:02:00 +0100 CET",
          project=root.parent / "another-project")
    return daemon, processes, reused


def _close(capsys, *argv) -> tuple[int, str]:
    capsys.readouterr()
    rc = cli_main(["close-sessions", *argv])
    captured = capsys.readouterr()
    return rc, captured.out + captured.err


@workflow(purpose="X3: --disconnected closes the disconnected session after --yes "
                  "and never a connected one, including one whose owner is back "
                  "at the second look; no terminal and no --yes closes nothing; "
                  "with none disconnected it asks nothing and exits 0")
def test_disconnected_closes_only_the_sessions_whose_wfc_has_ended(
        tmp_project, monkeypatch, capsys):
    daemon, processes, reused = _sessions(tmp_project, monkeypatch)

    口 = Step(step_num=1, name="No terminal and no --yes",
             purpose="The plan prints; the refusal names --yes; nothing closes")
    stub_terminal(monkeypatch, False)
    rc, out = _close(capsys, "--disconnected")
    assert rc == 1, out
    assert "Sessions to close (2):" in out and "Re-run with --yes" in out
    assert "Nothing was closed." in out and daemon.killed == []

    口 = Step(step_num=2, name="--yes, one owner back at the second look",
             purpose="The plan lists both disconnected shells; the apply closes "
                     "the one still disconnected and leaves the other alone")
    second_look = []

    def owner_comes_back(args):
        if args[0] == "ps" and "--format" in args:
            second_look.append(args)
            if len(second_look) == 2:  # the apply's look, after the plan's
                processes.alive.add(reused.pid)

    daemon.on_call = owner_comes_back
    rc, out = _close(capsys, "--disconnected", "--yes")
    assert rc == 0, out
    assert out.splitlines() == [
        "Sessions to close (2):",
        "  b04e11d8  shell, env cellpose, started 2026-12-02 17:40, disconnected",
        "  b0c7a2e9  shell, env cellpose, started 2026-12-02 18:02, disconnected",
        "Closing a session ends its JupyterLab or shell. Saved files stay; changes "
        "not saved in an open notebook are lost.",
        "Closed session b04e11d8 (shell, env cellpose).",
        "Left alone: session b0c7a2e9 (shell, env cellpose): it is connected.",
    ]
    assert daemon.killed == [_SHELL]
    assert {_JUPYTER, _OTHER_SHELL, _ELSEWHERE} <= set(daemon.running)

    口 = Step(step_num=3, name="None disconnected",
             purpose="Says so, asks nothing, exits 0")
    daemon.on_call = None
    asked: list[str] = []
    stub_interactive_prompt(monkeypatch, "y", prompts=asked)
    rc, out = _close(capsys)  # no form: refused first
    assert rc == 1 and "one of the three" in out
    rc, out = _close(capsys, "--disconnected")
    assert (rc, out.strip(), asked) == (0, "No session is disconnected. Nothing to close.", [])


@workflow(purpose="X3: --all lists every session of this project, connected ones "
                  "with their warning, asks, and closes nothing on a no; ids close "
                  "exactly the sessions named, by a 4-character beginning too, "
                  "never another project's")
def test_all_asks_first_and_ids_close_exactly_the_sessions_named(
        tmp_project, monkeypatch, capsys):
    daemon, _processes, _reused = _sessions(tmp_project, monkeypatch)
    stub_terminal(monkeypatch, True)

    口 = Step(step_num=1, name="--all, answered no",
             purpose="Every session listed with the connected warning; nothing closes")
    asked: list[str] = []
    stub_interactive_prompt(monkeypatch, "n", prompts=asked)
    rc, out = _close(capsys, "--all")
    assert rc == 1 and asked == ["Proceed? [y/N]: "], out
    assert out.splitlines() == [
        "Sessions to close (3):",
        "  3f9c2a71  jupyter, env cellpose, notebook cellpose@plate1.ipynb, "
        "started 2026-12-03 09:14, connected",
        "  b04e11d8  shell, env cellpose, started 2026-12-02 17:40, disconnected",
        "  b0c7a2e9  shell, env cellpose, started 2026-12-02 18:02, disconnected",
        "Closing a session ends its JupyterLab or shell. Saved files stay; changes "
        "not saved in an open notebook are lost.",
        "Closing a connected session also ends the wfc command in the window it was "
        "started from.",
        "Nothing was closed.",
    ]
    assert daemon.killed == []

    口 = Step(step_num=2, name="Ids, answered yes",
             purpose="A 4-character beginning and a whole short id close those "
                      "two; another project's session sharing the beginning stays")
    stub_interactive_prompt(monkeypatch, "y")
    rc, out = _close(capsys, "3f9c", "b04e11d8")
    assert rc == 0, out
    assert out.splitlines()[-2:] == ["Closed session 3f9c2a71 (jupyter, env cellpose).",
                                     "Closed session b04e11d8 (shell, env cellpose)."]
    assert daemon.killed == [_JUPYTER, _SHELL]
    assert {_OTHER_SHELL, _ELSEWHERE} <= set(daemon.running)

    口 = Step(step_num=3, name="--all with none left of this project",
             purpose="After the last one closes, --all says none are running")
    rc, out = _close(capsys, "b0c7", "--yes")
    assert rc == 0 and daemon.killed[-1] == _OTHER_SHELL, out
    rc, out = _close(capsys, "--all")
    assert (rc, out.strip()) == (0, "No sessions are running for this project. "
                                    "Nothing to close.")


@pytest.mark.parametrize(("argv", "expected"), [
    (["abcd"], "ERROR: No running session of this project has an id starting with "
               "'abcd'. `wfc sessions` lists them."),
    (["b0"], "ERROR: 'b0' matches more than one session (b04e11d8, b0c7a2e9). "
             "Type more of the id."),
    (["3f9"], "ERROR: '3f9' is too short to name a session: type at least 4 "
              "characters of its id."),
    (["b04e", "abcd"], "ERROR: No running session of this project has an id "
                       "starting with 'abcd'. `wfc sessions` lists them."),
    ([], "ERROR: wfc close-sessions takes session ids, --disconnected or --all: one "
         "of the three. `wfc sessions` lists the ids."),
    (["--all", "--disconnected"], "ERROR: wfc close-sessions takes session ids, "
                                  "--disconnected or --all: one of the three. "
                                  "`wfc sessions` lists the ids."),
    (["b04e", "--all"], "ERROR: wfc close-sessions takes session ids, "
                        "--disconnected or --all: one of the three. "
                        "`wfc sessions` lists the ids."),
], ids=["unknown", "ambiguous", "too-short", "one-of-two-unknown", "no-form",
        "two-flags", "id-and-flag"])
def test_a_refused_close_closes_nothing(tmp_project, monkeypatch, capsys, argv, expected):
    daemon, _processes, _reused = _sessions(tmp_project, monkeypatch)
    rc, out = _close(capsys, *argv, "--yes")
    assert (rc, out.strip()) == (1, expected)
    assert daemon.killed == []


def test_sessions_that_cannot_be_listed_are_said_and_nothing_closes(
        tmp_project, monkeypatch, capsys):
    daemon, _processes, _reused = _sessions(tmp_project, monkeypatch)
    daemon.failure = "Cannot connect to the Docker daemon"
    rc, out = _close(capsys, "--all", "--yes")
    assert rc == 1
    assert out.splitlines() == [
        "ERROR: The sessions could not be listed.",
        "Cause: Docker could not list the containers: Cannot connect to the Docker daemon."]


def test_two_sessions_with_the_same_labels_are_not_closed_and_the_cause_is_said(
        tmp_project, monkeypatch, capsys):
    """Two sessions with no owner label and the same verb and env: closing either
    would stop both, so neither closes; the jupyter session still does."""
    daemon, _processes, _reused = _sessions(tmp_project, monkeypatch)
    twins = ["c1a0d2e3" + "5" * 56, "d7e8f9a0" + "6" * 56]
    for cid in twins:
        daemon.start(session_labels(tmp_project, verb="shell", env="cellpose", owner=""),
                     created="2026-12-02 19:00:00 +0100 CET", cid=cid)
    rc, out = _close(capsys, "3f9c", "c1a0", "d7e8", "--yes")
    assert rc == 1, out
    assert out.splitlines()[-4:] == [
        "Closed session 3f9c2a71 (jupyter, env cellpose).",
        "Could not close: session c1a0d2e3 (shell, env cellpose).",
        "Could not close: session d7e8f9a0 (shell, env cellpose).",
        "Cause: another running session carries the same labels (no owner label), "
        "so stopping this one by its labels would stop that one too.",
    ]
    assert daemon.killed == [_JUPYTER]
    assert set(twins) <= set(daemon.running)


def test_ctrl_c_during_the_close_ends_with_one_line_and_no_traceback(
        tmp_project, monkeypatch, capsys):
    """Ctrl-C while the sessions are being closed: one line says the close was
    interrupted, which planned sessions are still running and how to finish."""
    daemon, _processes, _reused = _sessions(tmp_project, monkeypatch)

    def interrupt_the_second_kill(args):
        if args[0] == "kill" and daemon.killed:
            raise KeyboardInterrupt

    daemon.on_call = interrupt_the_second_kill
    rc, out = _close(capsys, "--disconnected", "--yes")
    assert rc == 130, out
    assert "Traceback" not in out
    assert out.splitlines()[-1] == (
        "Stopped: the close was interrupted; still running: b0c7a2e9. Run "
        "`wfc close-sessions --disconnected` to finish.")
    assert daemon.killed == [_SHELL]

    def interrupt_every_kill(args):
        if args[0] == "kill":
            raise KeyboardInterrupt

    daemon.on_call = interrupt_every_kill
    rc, out = _close(capsys, "b0c7", "3f9c", "--yes")
    assert rc == 130 and "Traceback" not in out, out
    assert out.splitlines()[-1] == (
        "Stopped: the close was interrupted; still running: b0c7a2e9, 3f9c2a71. "
        "Run `wfc close-sessions b0c7a2e9 3f9c2a71` to finish.")

    def interrupt_again_while_counting(args):
        if args[0] == "kill" or (args[0] == "ps" and daemon.calls[-2][0] == "kill"):
            raise KeyboardInterrupt

    daemon.on_call = interrupt_again_while_counting
    rc, out = _close(capsys, "b0c7", "--yes")
    assert rc == 130 and "Traceback" not in out, out
    assert out.splitlines()[-1] == (
        "Stopped: the close was interrupted; what is left was not counted. "
        "`wfc sessions` lists the sessions still running.")


def _refuses(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(5)
        return sock.connect_ex(("127.0.0.1", port)) != 0


@workflow(purpose="X4: closing a connected session from another window ends its "
                  "launching command cleanly: the launch returns, run_session "
                  "returns the container's exit code, and the session's read "
                  "service refuses connections afterwards")
def test_closing_a_connected_session_ends_its_command_and_its_service(
        tmp_project, monkeypatch, capsys):
    from tests.fixtures.draft_project import built_draft_project
    from wfc.execution.session import SessionRequest, run_session

    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    daemon = fake_leftover_daemon(monkeypatch)
    launched = block_dev_loop_launch(monkeypatch, daemon)

    口 = Step(step_num=1, name="Start a session",
             purpose="run_session in its own thread; its launch blocks while the "
                     "container runs")
    returned: list[int] = []
    session = threading.Thread(
        target=lambda: returned.append(
            run_session("shell", SessionRequest(env=scenario.env_name), tmp_project)),
        daemon=True)
    session.start()
    deadline = time.monotonic() + 30
    while not launched and time.monotonic() < deadline:
        time.sleep(0.02)
    assert launched, "the session never launched"
    variables = dict(launched[0][i + 1].split("=", 1)
                     for i, flag in enumerate(launched[0])
                     if flag == "-e" and "=" in launched[0][i + 1])
    port = urlsplit(variables["WFC_READER_URL"]).port
    assert not _refuses(port)
    (cid,) = daemon.running

    口 = Step(step_num=2, name="Close it from the test",
             purpose="wfc close-sessions <id> --yes closes it")
    rc, out = _close(capsys, cid[:8], "--yes")
    assert rc == 0 and f"Closed session {cid[:8]} (shell, env {scenario.env_name})." in out

    口 = Step(step_num=3, name="The command ended",
             purpose="run_session returned the container's code; the port refuses")
    session.join(timeout=30)
    assert not session.is_alive() and returned == [KILLED_CONTAINER_EXIT]
    assert _refuses(port)
