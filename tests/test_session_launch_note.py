"""A session launch names the project's disconnected sessions in one note, then starts.

Test plan row X7 (US-6). Once the session is composed and before its
container starts, every session launch asks Environments for the project's
sessions and, when one or more is disconnected, prints one note on stderr
naming it (or their number), ``wfc sessions`` and ``wfc close-sessions
--disconnected``; then it launches. A connected session, no session, or a
listing that fails prints nothing and the launch goes ahead. The note is
asked before the launch's own container exists, so it never names the
session being launched. A launch whose
flags are refused prints only the refusal: neither the note nor the line to
keep the window open.

The project is built through the scenario harness; Docker and the process
table are the registered fakes at Environments' edges, and the container
launch is stubbed at the dev loop's subprocess call. Does not prove: that a
real Docker lists the session (``tests/integration/test_close_sessions_docker.py``
lists real ones).
"""

from __future__ import annotations

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.draft_project import built_draft_project
from tests.fixtures.fakes import fake_build_processes, fake_leftover_daemon
from tests.fixtures.fakes.containers import argv_labels
from tests.fixtures.fakes.docker import stub_bind_probe, stub_dev_loop_launch
from wfc.cli import cli_main
from wfc.environments import list_sessions, session_labels
from wfc.environments.containers import creator_label
from wfc.execution.session import KEEP_TERMINAL_OPEN, disconnected_note

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_ONE = (
    "Note: an earlier session of this project is disconnected: the wfc command "
    "that started it has ended (jupyter, env cellpose, started 2026-12-02 17:40). "
    "`wfc sessions` shows it; `wfc close-sessions --disconnected` closes it. This "
    "session starts now.")
_TWO = (
    "Note: 2 earlier sessions of this project are disconnected: the wfc commands "
    "that started them have ended. `wfc sessions` shows them; `wfc close-sessions "
    "--disconnected` closes them. This session starts now.")


def _notes(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("Note:")]


@workflow(purpose="X7: a session launch with one disconnected session prints the "
                  "note naming it, wfc sessions and wfc close-sessions "
                  "--disconnected, and launches; two give their number; a "
                  "connected one, none, or a listing that fails print nothing "
                  "and the launch goes ahead")
def test_a_launch_names_the_disconnected_sessions_once_and_starts_anyway(
        tmp_project, monkeypatch, capsys):
    """wfc shell launches with no note, one note, a plural note, and over a failing listing."""
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    env = scenario.env_name
    daemon = fake_leftover_daemon(monkeypatch)
    processes = fake_build_processes(monkeypatch)
    launched: list[list[str]] = []
    stub_dev_loop_launch(monkeypatch, lambda argv: launched.append(list(argv)) or 0)
    stub_bind_probe(monkeypatch, "visible")

    def session(verb, *, alive, created="2026-12-02 17:40:05 +0100 CET"):
        owner = processes.wfc(verb, "cellpose")
        if not alive:
            processes.kill(owner)
        return daemon.start(session_labels(tmp_project, verb=verb, env="cellpose",
                                           owner=creator_label(owner.pid, owner.created)),
                            created=created)

    def launch() -> str:
        capsys.readouterr()
        before = len(launched)
        assert cli_main(["shell", "--env", env]) == 0
        assert len(launched) == before + 1, "the session did not launch"
        err = capsys.readouterr().err
        assert KEEP_TERMINAL_OPEN in err, err
        return err

    口 = Step(step_num=1, name="None, then a connected one",
             purpose="No note; the session launches")
    assert _notes(launch()) == []
    session("shell", alive=True)
    assert _notes(launch()) == []

    口 = Step(step_num=2, name="One disconnected session",
             purpose="One note naming it, printed before the container starts")
    first = session("jupyter", alive=False)
    err = launch()
    assert _notes(err) == [_ONE], err
    assert err.splitlines()[0] == _ONE, err

    口 = Step(step_num=3, name="Two disconnected sessions",
             purpose="One note with their number")
    session("exec", alive=False)
    assert _notes(launch()) == [_TWO]

    口 = Step(step_num=4, name="The listing fails",
             purpose="Nothing printed; the session launches")
    daemon.failure = "Cannot connect to the Docker daemon"
    err = launch()
    assert _notes(err) == [] and "could not be listed" not in err, err
    assert first in daemon.running


def test_the_note_never_names_the_session_being_launched(tmp_project, monkeypatch, capsys):
    """One earlier session is disconnected; the launch's own container starts in
    the model daemon with the labels its argv gives it. The model process table
    does not hold this wfc process, so once that container is listed the new
    session reads disconnected too: the note names the earlier session alone."""
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    daemon = fake_leftover_daemon(monkeypatch)
    processes = fake_build_processes(monkeypatch)
    owner = processes.wfc("jupyter", "cellpose")
    processes.kill(owner)
    daemon.start(session_labels(tmp_project, verb="jupyter", env="cellpose",
                                owner=creator_label(owner.pid, owner.created)),
                 created="2026-12-02 17:40:05 +0100 CET")
    started: list[str] = []
    stub_dev_loop_launch(monkeypatch,
                         lambda argv: started.append(daemon.start(argv_labels(argv))) or 0)
    stub_bind_probe(monkeypatch, "visible")
    capsys.readouterr()

    assert cli_main(["shell", "--env", scenario.env_name]) == 0
    err = capsys.readouterr().err
    assert len(started) == 1, "the session did not launch"
    assert _notes(err) == [_ONE], err
    listed = list_sessions(tmp_project)
    assert sum(s.disconnected for s in listed) == 2, listed
    assert disconnected_note(listed) == _TWO


def test_a_refused_launch_prints_only_its_refusal(tmp_project, monkeypatch, capsys):
    """With a disconnected session listed and the read service up, refused flags
    print the refusal alone: no session note, no line to keep the window open."""
    scenario, _module, _up, _mid = built_draft_project(tmp_project, monkeypatch)
    daemon = fake_leftover_daemon(monkeypatch)
    processes = fake_build_processes(monkeypatch)
    owner = processes.wfc("jupyter", "cellpose")
    processes.kill(owner)
    daemon.start(session_labels(tmp_project, verb="jupyter", env="cellpose",
                                owner=creator_label(owner.pid, owner.created)),
                 created="2026-12-02 17:40:05 +0100 CET")
    launched: list[list[str]] = []
    stub_dev_loop_launch(monkeypatch, lambda argv: launched.append(list(argv)) or 0)
    stub_bind_probe(monkeypatch, "visible")
    capsys.readouterr()

    assert cli_main(["shell", "--env", scenario.env_name, "--module", "m"]) != 0
    err = capsys.readouterr().err
    assert launched == []
    assert "--module, --params and --parent-run-id need --method <dir>." in err, err
    assert _notes(err) == [], err
    assert KEEP_TERMINAL_OPEN not in err, err
