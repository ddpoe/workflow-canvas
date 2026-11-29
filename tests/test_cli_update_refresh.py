"""The long-running commands refresh the update check.

``wfc run-pipeline``, ``wfc register-env`` and ``wfc try`` start the
background update check when they begin: it asks PyPI when the cached answer
is missing or a day old, and the command neither waits for it nor changes
with its outcome. Every other command only reads the cached answer, and with
``[updates] check = false`` nothing starts.

Each verb is run through ``cli_main`` with an invocation it refuses at its
own door (a pipeline file, an image or a method folder that is not there),
so the command returns at once and what is observed is the check alone: it
starts before the verb runs, whatever the verb then does. The home is the
test's own and starts empty, so the first check is always due; the requests
are answered by the faked HTTP seam (``fakes.fake_release_http``).
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.fakes import fake_release_http, redirect_home, stub_wall_clock
from tests.test_cli_update_line import (
    INSTALLED,
    NEWER,
    NEXT_NOON,
    NOON,
    PYPI,
    _pypi,
    _run,
    _set_updates,
)
from wfc import cli, layout, release

pytestmark = pytest.mark.usefixtures("ready_preflight")

#: How long a test waits for a check that was started (seconds).
SETTLE_S = 10.0


def _argv(verb: str, tmp_path: Path) -> list[str]:
    """An invocation of *verb* that the verb refuses at its own door."""
    return {
        "run-pipeline": ["run-pipeline", "--pipeline", str(tmp_path / "no-such-pipeline.json")],
        "register-env": ["register-env", "no-such-env", "--backend", "byo"],
        "try": ["try", str(tmp_path / "no-such-method"), "--module", "m", "--sample", "s1"],
    }[verb]


def _run_untimed(capsys, argv: list[str]) -> tuple[int, str, str]:
    """Run *argv*; its exit code, stdout and stderr with every log stamp masked.

    A command names its log file by the second it started
    (``YYYYmmddTHHMMSSZ``), so two runs of one command differ in that stamp
    and in nothing else. With the stamp masked and every other digit kept,
    two results are equal when the command printed the same lines.
    """
    rc, out, err = _run(capsys, argv)
    stamp = r"\d{8}T\d{6}Z"
    return rc, re.sub(stamp, "<stamp>", out), re.sub(stamp, "<stamp>", err)


def _cached_answer() -> Path:
    return layout.update_check_path(Path.home())


VERBS = sorted(cli.REFRESHES_UPDATE_CHECK)


def test_the_refreshing_commands_are_the_three_long_running_ones():
    assert cli.REFRESHES_UPDATE_CHECK == {"run-pipeline", "register-env", "try"}


@workflow(purpose="A long-running command starts the background update check "
                  "when it is due: the first run of the day sends one request "
                  "to PyPI and caches the answer, a second run the same day "
                  "sends none, and a run the next day sends one again")
@pytest.mark.parametrize("verb", VERBS)
def test_a_long_running_command_starts_the_check_once_a_day(
        verb, tmp_project, tmp_path, monkeypatch, capsys):
    stub_wall_clock(monkeypatch, NOON)
    requests = fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED)})
    argv = _argv(verb, tmp_path)
    assert not _cached_answer().exists()

    口 = Step(step_num=1, name="The first run of the day",
             purpose="The check is due, so the command starts it: PyPI is "
                     "asked once and the answer is cached in the home")
    first = _run_untimed(capsys, argv)
    assert release.wait_for_update_check(SETTLE_S)
    assert [request["url"] for request in requests] == [PYPI]
    assert _cached_answer().is_file()

    口 = Step(step_num=2, name="The same command again that day",
             purpose="The cached answer is fresh: nothing is started and "
                     "nothing is sent")
    assert _run_untimed(capsys, argv) == first
    assert release.wait_for_update_check(SETTLE_S)
    assert len(requests) == 1

    口 = Step(step_num=3, name="The next day",
             purpose="The answer is a day old, so the command starts the "
                     "check again")
    stub_wall_clock(monkeypatch, NEXT_NOON)
    assert _run_untimed(capsys, argv) == first
    assert release.wait_for_update_check(SETTLE_S)
    assert [request["url"] for request in requests] == [PYPI, PYPI]


@workflow(purpose="With PyPI unreachable a long-running command is the same "
                  "command: it returns while the check's request is still "
                  "open, and its exit code, stdout and stderr are what they "
                  "are when PyPI answers")
@pytest.mark.parametrize("verb", VERBS)
def test_a_long_running_command_never_waits_for_the_check_or_changes_with_it(
        verb, tmp_project, tmp_path, monkeypatch, capsys):
    argv = _argv(verb, tmp_path)

    口 = Step(step_num=1, name="PyPI answers",
             purpose="The command's exit code and output with the check "
                     "answered, to compare against")
    answered = fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED)})
    plain = _run_untimed(capsys, argv)
    assert release.wait_for_update_check(SETTLE_S)
    assert [request["url"] for request in answered] == [PYPI]

    口 = Step(step_num=2, name="PyPI cannot be reached, and the request hangs",
             purpose="In a fresh home the check is due again; its request is "
                     "held open, and the command has returned before it ends")
    redirect_home(monkeypatch, tmp_path / "home-offline")
    asked = threading.Event()
    release_the_request = threading.Event()

    def unreachable(url):
        asked.set()
        release_the_request.wait(60)
        raise OSError("offline")

    fake_release_http(monkeypatch, {PYPI: unreachable})
    try:
        offline = _run_untimed(capsys, argv)
        assert asked.wait(SETTLE_S), "the command should have started the check"
        assert not release.wait_for_update_check(0), (
            "the check's request is still open, and the command has returned"
        )
    finally:
        release_the_request.set()

    口 = Step(step_num=3, name="The request fails",
             purpose="The command's exit code, stdout and stderr are the "
                     "same as with PyPI answering, and no answer is offered")
    assert release.wait_for_update_check(SETTLE_S)
    assert offline == plain
    assert release.update_offer(INSTALLED, check=True, prereleases=None,
                                path=_cached_answer()) is None


@workflow(purpose="A short command never starts the update check, even with "
                  "no answer cached: it sends no request and writes no answer")
@pytest.mark.parametrize("argv", [["list-samples"], ["list-envs"], ["runs"]],
                         ids=["list-samples", "list-envs", "runs"])
def test_a_short_command_never_starts_the_check(
        argv, tmp_project, monkeypatch, capsys):
    requests = fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED, NEWER)})

    rc, _out, err = _run(capsys, argv)

    assert rc == 0, err
    assert release.wait_for_update_check(SETTLE_S)
    assert requests == []
    assert not _cached_answer().exists()


@workflow(purpose="With [updates] check = false a long-running command starts "
                  "nothing: no request is sent and no answer is written")
@pytest.mark.parametrize("verb", VERBS)
def test_a_long_running_command_starts_nothing_with_the_check_off(
        verb, tmp_project, tmp_path, monkeypatch, capsys):
    requests = fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED, NEWER)})
    _set_updates(tmp_project, "[updates]\ncheck = false\n")

    _run(capsys, _argv(verb, tmp_path))

    assert release.wait_for_update_check(SETTLE_S)
    assert requests == []
    assert not _cached_answer().exists()
