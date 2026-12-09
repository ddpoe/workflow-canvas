"""``wfc sessions``, the pointer under ``wfc list-envs`` and the doctor's ``sessions`` row.

- X6: ``wfc sessions`` through ``cli_main`` over the registered model daemon
  and process table: a connected and a disconnected session give the table
  with their ids and both guidance lines; only a connected one gives the
  first line; none says so; ``--json`` holds the same facts; a listing that
  fails is the two-line error and exit 1.
- X5: ``wfc list-envs`` prints its one pointer line only while a session is
  disconnected (not for a connected one, not when the sessions cannot be
  listed); ``wfc prune-envs``' plan lists no session; the doctor's
  ``sessions`` row warns for a disconnected session, is ok for a connected
  one and ok with "not checked" when the listing fails, and never fails.

Docker and the process table are the registered fakes at Environments'
edges; sessions are closed through ``wfc close-sessions``.
"""

from __future__ import annotations

import json

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.fakes import fake_build_processes, fake_leftover_daemon
from wfc.cli import cli_main
from wfc.environments import session_labels
from wfc.environments.containers import creator_label

pytestmark = pytest.mark.usefixtures("quiet_update_check")

_JUPYTER = "3f9c2a71" + "1" * 56
_SHELL = "b04e11d8" + "2" * 56

_CONNECTED_LINE = (
    "A connected session stops with Ctrl+C in the window it was started from (a "
    "shell: type exit). If you lost that window, `wfc close-sessions 3f9c2a71` "
    "closes it.")
_DISCONNECTED_LINE = (
    "A disconnected session is one whose wfc command has ended: it can no longer "
    "look up runs and samples. Save anything open in it, then run `wfc "
    "close-sessions --disconnected`.")


def _sessions(root, monkeypatch):
    """A connected jupyter session and a disconnected shell, in the model daemon."""
    daemon = fake_leftover_daemon(monkeypatch)
    processes = fake_build_processes(monkeypatch)
    alive = processes.wfc("jupyter", "cellpose")
    gone = processes.wfc("shell", "cellpose")
    processes.kill(gone)

    def start(cid, verb, owner, created, notebook=None):
        daemon.start(session_labels(root, verb=verb, env="cellpose", notebook=notebook,
                                    owner=creator_label(owner.pid, owner.created)),
                     created=created, cid=cid)

    start(_JUPYTER, "jupyter", alive, "2026-12-03 09:14:22 +0100 CET",
          "cellpose@plate1.ipynb")
    start(_SHELL, "shell", gone, "2026-12-02 17:40:05 +0100 CET")
    return daemon, processes


def _run(capsys, *argv) -> tuple[int, str, str]:
    capsys.readouterr()
    rc = cli_main(list(argv))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


@workflow(purpose="X6: wfc sessions lists each session with its id, verb, env, "
                  "notebook, start and state, then the guidance for the states "
                  "listed; --json holds the same facts; with none it says so; a "
                  "listing that fails is the error and exit 1")
def test_sessions_lists_each_session_and_the_guidance_for_its_state(
        tmp_project, monkeypatch, capsys):
    """Text, JSON, fewer states, none, and a failing listing, through cli_main."""
    daemon, _processes = _sessions(tmp_project, monkeypatch)

    口 = Step(step_num=1, name="A connected and a disconnected session",
             purpose="The table, then both guidance lines")
    rc, out, err = _run(capsys, "sessions")
    assert (rc, err) == (0, ""), err
    assert out.splitlines() == [
        "ID        VERB     ENV       NOTEBOOK               STARTED           STATE",
        "3f9c2a71  jupyter  cellpose  cellpose@plate1.ipynb  2026-12-03 09:14  connected",
        "b04e11d8  shell    cellpose  -                      2026-12-02 17:40  disconnected",
        "",
        _CONNECTED_LINE,
        _DISCONNECTED_LINE,
    ]

    口 = Step(step_num=2, name="--json",
             purpose="One object holding the same facts")
    rc, out, err = _run(capsys, "sessions", "--json")
    assert (rc, err) == (0, ""), err
    assert json.loads(out) == {"ok": True, "items": [
        {"id": "3f9c2a71", "verb": "jupyter", "env": "cellpose",
         "notebook": "cellpose@plate1.ipynb", "started": "2026-12-03T09:14:22+01:00",
         "state": "connected"},
        {"id": "b04e11d8", "verb": "shell", "env": "cellpose", "notebook": None,
         "started": "2026-12-02T17:40:05+01:00", "state": "disconnected"},
    ]}

    口 = Step(step_num=3, name="Only a connected session",
             purpose="The disconnected one closed: the first guidance line only")
    rc, _out, _err = _run(capsys, "close-sessions", "--disconnected", "--yes")
    assert rc == 0 and daemon.killed == [_SHELL]
    rc, out, _err = _run(capsys, "sessions")
    assert rc == 0
    assert out.splitlines()[-2:] == ["", _CONNECTED_LINE]
    assert "b04e11d8" not in out and "disconnected" not in out

    口 = Step(step_num=4, name="None running",
             purpose="One line says so")
    rc, _out, _err = _run(capsys, "close-sessions", "--all", "--yes")
    assert rc == 0
    rc, out, err = _run(capsys, "sessions")
    assert (rc, out.strip(), err) == (0, "No sessions are running for this project.", "")
    rc, out, _err = _run(capsys, "sessions", "--json")
    assert (rc, json.loads(out)) == (0, {"ok": True, "items": []})

    口 = Step(step_num=5, name="The listing fails",
             purpose="The two-line error on stderr, exit 1; --json says ok false")
    daemon.failure = "Cannot connect to the Docker daemon"
    rc, out, err = _run(capsys, "sessions")
    assert (rc, out) == (1, "")
    assert err.splitlines() == [
        "ERROR: The sessions could not be listed.",
        "Cause: Docker could not list the containers: Cannot connect to the Docker daemon."]
    rc, out, err = _run(capsys, "sessions", "--json")
    assert rc == 1 and json.loads(out)["ok"] is False
    assert err.splitlines()[0] == "ERROR: The sessions could not be listed."


@workflow(purpose="X5: list-envs prints its one pointer line only while a session "
                  "is disconnected; prune-envs' plan lists no session; the "
                  "doctor's sessions row warns for a disconnected session and "
                  "is ok for a connected one or when the listing fails")
def test_list_envs_points_and_the_doctor_warns_only_for_a_disconnected_session(
        tmp_project, monkeypatch, capsys):
    """The list-envs pointer and the doctor row, for each state and a failing listing."""
    from wfc.execution import check_sessions, env_image_checks

    daemon, _processes = _sessions(tmp_project, monkeypatch)

    口 = Step(step_num=1, name="One disconnected session",
             purpose="list-envs ends with the pointer; the doctor row warns; "
                     "prune-envs lists neither session")
    rc, out, _err = _run(capsys, "list-envs")
    assert rc == 0
    assert out.rstrip().splitlines()[-1] == "1 session disconnected: see `wfc sessions`."
    assert sum("session" in line for line in out.splitlines()) == 1, out
    row = check_sessions(tmp_project)
    assert (row.name, row.status, row.message, row.fix_hint) == (
        "sessions", "warn", "1 session disconnected (its wfc command has ended).",
        "Run `wfc sessions` to see it and `wfc close-sessions --disconnected` to "
        "close it.")
    assert "sessions" in [r.name for r in env_image_checks(tmp_project)]
    rc, out, _err = _run(capsys, "prune-envs", "--dry-run")
    assert rc == 0 and "3f9c2a71" not in out and "b04e11d8" not in out, out
    assert "session" not in out.lower(), out
    assert daemon.killed == []

    口 = Step(step_num=2, name="Only a connected session",
             purpose="No session line in list-envs; the row is ok")
    rc, _out, _err = _run(capsys, "close-sessions", "b04e", "--yes")
    assert rc == 0
    rc, out, _err = _run(capsys, "list-envs")
    assert rc == 0 and "session" not in out, out
    row = check_sessions(tmp_project)
    assert (row.status, row.message) == ("ok", "No session is disconnected.")

    口 = Step(step_num=3, name="The sessions cannot be listed",
             purpose="list-envs prints no session line and does not fail; the "
                     "row is ok and says not checked")
    daemon.failure = "Cannot connect to the Docker daemon"
    rc, out, _err = _run(capsys, "list-envs")
    assert rc == 0 and "session" not in out, out
    row = check_sessions(tmp_project)
    assert row.status == "ok"
    assert row.message == ("Sessions not checked: Docker could not list the "
                           "containers: Cannot connect to the Docker daemon.")


def test_two_disconnected_sessions_are_counted(tmp_project, monkeypatch, capsys):
    """The pointer and the row give the number when more than one is disconnected."""
    from wfc.execution import check_sessions

    daemon, processes = _sessions(tmp_project, monkeypatch)
    gone = processes.wfc("exec", "cellpose")
    processes.kill(gone)
    daemon.start(session_labels(tmp_project, verb="exec", env="cellpose",
                                owner=creator_label(gone.pid, gone.created)),
                 cid="c0ffee12" + "5" * 56)
    rc, out, _err = _run(capsys, "list-envs")
    assert rc == 0
    assert out.rstrip().splitlines()[-1] == "2 sessions disconnected: see `wfc sessions`."
    row = check_sessions(tmp_project)
    assert (row.status, row.message, row.fix_hint) == (
        "warn", "2 sessions disconnected (their wfc commands have ended).",
        "Run `wfc sessions` to see them and `wfc close-sessions --disconnected` to "
        "close them.")
