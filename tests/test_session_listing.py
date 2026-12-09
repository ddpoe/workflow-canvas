"""Session labels on every session container, and the project's session listing.

- X1: ``wfc jupyter``, ``wfc shell`` and ``wfc exec`` each start a container
  carrying the session labels, this wfc process as the owner.
- X2: the connected-or-disconnected decision over listed containers and a
  process table.
- The listing over a model daemon: short id, verb, env, notebook, started,
  state; Docker not answering is said, never guessed.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import psutil
import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.fakes import stub_docker_image_inspect
from tests.fixtures.fakes.containers import argv_labels
from tests.fixtures.fakes.docker import stub_dev_loop_launch
from tests.fixtures.fakes.leftovers import fake_build_processes, fake_leftover_daemon
from wfc.environments import (
    DISCONNECTED,
    CONNECTED,
    PROJECT_LABEL,
    SESSION_ENV_LABEL,
    SESSION_LABEL,
    SESSION_NOTEBOOK_LABEL,
    SESSION_OWNER_LABEL,
    ContainerQueryError,
    StarterNotebook,
    container_labels,
    list_sessions,
    project_label,
    session_labels,
)
from wfc.environments.build_clients import ProcessInfo
from wfc.environments.containers import creator_label, parse_creator_label
from wfc.environments.sessions import sessions_from

VALID_DIGEST = "a" * 64
DAEMON_REF = f"sha256:{VALID_DIGEST}"


@pytest.fixture(autouse=True)
def _fresh_resolver():
    """Each test resolves its own tree: the canonical resolver caches per process."""
    from wfc.persistence import reset_engine

    reset_engine()
    yield
    reset_engine()


@workflow(purpose="X1: wfc jupyter, shell and exec each start a container carrying "
                  "the session labels (the verb, this wfc process as owner in the "
                  "creator label's form, the env, and for jupyter the notebook's "
                  "file name) beside the project label, and no pipeline or run label")
def test_every_session_container_carries_the_session_labels(tmp_project, monkeypatch):
    from tests.fixtures.conftest import write_env_record
    from wfc.environments import dev_loop

    write_env_record(tmp_project, "image-io", backend="pixi", digest=VALID_DIGEST)
    stub_docker_image_inspect(monkeypatch, DAEMON_REF)
    launched: list[list[str]] = []
    stub_dev_loop_launch(monkeypatch, lambda argv: launched.append(list(argv)) or 0)

    口 = Step(step_num=1, name="Launch the three verbs",
             purpose="jupyter with a starter notebook, shell, exec; Docker stubbed")
    notebooks = tmp_project / "notebooks"
    starter = StarterNotebook(path=notebooks / "mod.probe@s1.ipynb")
    assert dev_loop.jupyter("image-io", port=8890, notebook_dir=notebooks,
                            starter=starter) == 0
    assert dev_loop.shell("image-io") == 0
    assert dev_loop.exec_("image-io", ["true"]) == 0

    口 = Step(step_num=2, name="Each argv's labels",
             purpose="The owner is this process (pid and creation time, read back "
                     "by the creator label's parser); the rest are the verb's")
    me = psutil.Process(os.getpid())
    assert len(launched) == 3
    for argv, verb in zip(launched, ("jupyter", "shell", "exec"), strict=True):
        labels = argv_labels(argv)
        pid, created = parse_creator_label(labels.pop(SESSION_OWNER_LABEL))
        assert pid == me.pid and abs(created - me.create_time()) < 0.01
        expected = {PROJECT_LABEL: project_label(tmp_project), SESSION_LABEL: verb,
                    SESSION_ENV_LABEL: "image-io"}
        if verb == "jupyter":
            expected[SESSION_NOTEBOOK_LABEL] = "mod.probe@s1.ipynb"
        assert labels == expected


def _process(pid: int, created: float) -> ProcessInfo:
    return ProcessInfo(pid=pid, ppid=1, name="python.exe", cmdline=("wfc",), created=created)


_ROOT_PROJECT = "p" * 12
_OWNER_PID, _OWNER_CREATED = 4242, 1_700_000_000.0


@pytest.mark.parametrize(
    ("row", "table", "expected"),
    [
        ({}, {_OWNER_PID: _process(_OWNER_PID, _OWNER_CREATED)}, CONNECTED),
        ({}, {}, DISCONNECTED),
        ({}, {_OWNER_PID: _process(_OWNER_PID, _OWNER_CREATED + 3600)}, DISCONNECTED),
        ({SESSION_OWNER_LABEL: "not-a-process"}, {}, CONNECTED),
        ({SESSION_OWNER_LABEL: ""}, {}, CONNECTED),
        ({PROJECT_LABEL: "another-proj"}, {_OWNER_PID: _process(_OWNER_PID, _OWNER_CREATED)},
         None),
        ({SESSION_LABEL: ""}, {_OWNER_PID: _process(_OWNER_PID, _OWNER_CREATED)}, None),
    ],
    ids=["owner-alive", "pid-absent", "pid-reused", "unreadable-label", "empty-label",
         "another-project", "no-session-label"],
)
def test_a_session_is_connected_while_its_owner_is_that_process(row, table, expected):
    listed = {"id": "3f9c2a71" + "0" * 56, "created": "2026-12-03 09:14:22 +0000 UTC",
              PROJECT_LABEL: _ROOT_PROJECT, SESSION_LABEL: "shell",
              SESSION_OWNER_LABEL: creator_label(_OWNER_PID, _OWNER_CREATED),
              SESSION_ENV_LABEL: "cellpose", **row}
    found = sessions_from([listed], _ROOT_PROJECT, table)
    if expected is None:
        assert found == []
    else:
        assert [s.state for s in found] == [expected]


@workflow(purpose="The session listing: one Docker listing of the project's running "
                  "containers gives each session's short id, verb, env, notebook, "
                  "start and state, leaves out step containers, an older wfc's "
                  "unlabelled dev container and another project's sessions, and "
                  "says Docker not answering instead of guessing")
def test_the_listing_names_each_session_and_its_state(tmp_project, monkeypatch):
    daemon = fake_leftover_daemon(monkeypatch)
    processes = fake_build_processes(monkeypatch)
    root = tmp_project

    口 = Step(step_num=1, name="Sessions and bystanders running",
             purpose="A connected jupyter, a shell whose wfc was killed, a step, an "
                     "older wfc's dev container, another project's session")
    alive = processes.wfc("jupyter", "cellpose")
    gone = processes.wfc("shell", "cellpose")
    processes.kill(gone)
    jupyter = daemon.start(session_labels(root, verb="jupyter",
                                          owner=creator_label(alive.pid, alive.created),
                                          env="cellpose", notebook="cellpose@plate1.ipynb"),
                           created="2026-12-03 09:14:22 +0100 CET")
    shell = daemon.start(session_labels(root, verb="shell",
                                        owner=creator_label(gone.pid, gone.created),
                                        env="cellpose"),
                         created="2026-12-02 17:40:05 +0100 CET")
    daemon.start(container_labels(root, pipeline_id="p-1", run_id="7"))
    daemon.start(container_labels(root), name="wfc-shell")
    daemon.start(session_labels(root.parent / "other", verb="shell", owner="",
                                env="cellpose"))

    口 = Step(step_num=2, name="List them", purpose="One Docker call")
    calls_before = len(daemon.calls)
    sessions = {s.id: s for s in list_sessions(root)}
    assert len(daemon.calls) == calls_before + 1
    assert set(sessions) == {jupyter, shell}
    cet = timezone(timedelta(hours=1))
    first, second = sessions[jupyter], sessions[shell]
    assert (first.short_id, first.verb, first.env, first.notebook, first.started,
            first.state) == (jupyter[:8], "jupyter", "cellpose", "cellpose@plate1.ipynb",
                             datetime(2026, 12, 3, 9, 14, 22, tzinfo=cet), CONNECTED)
    assert (second.verb, second.notebook, second.started, second.state) == (
        "shell", None, datetime(2026, 12, 2, 17, 40, 5, tzinfo=cet), DISCONNECTED)
    assert second.disconnected and not first.disconnected

    口 = Step(step_num=3, name="Docker not answering",
             purpose="The listing raises ContainerQueryError naming why")
    daemon.failure = "Cannot connect to the Docker daemon"
    with pytest.raises(ContainerQueryError, match="Cannot connect"):
        list_sessions(root)
