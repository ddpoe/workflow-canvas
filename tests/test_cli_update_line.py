"""The terminal's one-line update notice, printed by ``cli_main``.

With a newer wfc in the update check's cached answer, a command prints one
line on stderr after its own output: ``A newer wfc is out: <version> — wfc
doctor for details``. Once a day for each offered version, until the
installed version is the offered one. It reads the cached answer and its own
record and sends nothing.

It is never printed when stderr is not a terminal, with ``--json`` or
``export --path``, by the verbs the engine runs, by a hidden verb, by ``wfc
canvas`` or ``wfc doctor``, with ``[updates] check = false``, with an invalid
``wf-canvas.toml``, or when the command raises or exits through
``SystemExit``; and a command's output is the same bytes with and without an
offer.

Each test redirects the home and writes the offer by running the real check
against the faked HTTP seam (``fakes.fake_release_http``); ``stub_terminal``
makes stderr a terminal. The installed version is the real one; the newer
release is derived from it.

One test runs a short command in an interpreter of its own, to see which
modules the command loads. That child's home is an empty folder passed in
its environment; with stderr a pipe it prints no line and sends nothing.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow
from packaging.version import Version

from tests.fixtures.conftest import project_archive_dir
from tests.fixtures.fakes import (
    fake_release_http,
    redirect_home,
    refuse_release_http,
    stub_readiness_probes,
    stub_terminal,
    stub_wall_clock,
)
from wfc import cli, layout, release
from wfc.cli import cli_main

PYPI = release.PYPI_JSON_URL
INSTALLED = release.installed_wfc_version()
_BASE = Version(INSTALLED)
#: A stable release newer than the installed one.
NEWER = f"{_BASE.major}.{_BASE.minor}.{_BASE.micro + 1}"
#: A release older than the installed one.
OLDER = "0.0.1"
#: An older install that would be offered the installed version: a stable
#: install is never offered a pre-release, so it is one itself when the
#: installed wfc is a pre-release.
UPGRADED_FROM = "0.0.1b1" if _BASE.is_prerelease else OLDER
LINE = f"A newer wfc is out: {NEWER} — wfc doctor for details\n"
#: Noon on the user's own clock, and noon the day after.
NOON = datetime(2026, 11, 24, 12).timestamp()
NEXT_NOON = datetime(2026, 11, 25, 12).timestamp()


def _pypi(*versions: str) -> tuple[int, dict]:
    files = [{"filename": "workflow_canvas.whl", "yanked": False}]
    return 200, {"releases": {version: files for version in versions}}


def _check(monkeypatch, home: Path, *versions: str, installed: str = INSTALLED) -> list[dict]:
    """Redirect the home and run the real check there, PyPI publishing *versions*.

    Returns:
        The requests the faked seam received, in order.
    """
    redirect_home(monkeypatch, home)
    requests = fake_release_http(monkeypatch, {PYPI: _pypi(*versions)})
    release.update_status(installed, check=True, prereleases=None,
                          path=layout.update_check_path(Path.home()))
    return requests


def _due() -> str | None:
    """The version a line is due for now, in the redirected home, for the installed wfc."""
    return release.update_notice_due(
        INSTALLED, check=True, prereleases=None,
        path=layout.update_check_path(Path.home()),
        notice_path=layout.update_notice_path(Path.home()))


def _run(capsys, argv: list[str], raises=None) -> tuple:
    """Run ``wfc <argv>`` and return ``(exit code or exception type, stdout, stderr)``."""
    capsys.readouterr()
    if raises is None:
        ended: object = cli_main(argv)
    else:
        with pytest.raises(raises) as raised:
            cli_main(argv)
        ended = raised.type
    captured = capsys.readouterr()
    return ended, captured.out, captured.err


def _set_updates(root, block: str) -> None:
    """Replace the project's ``[updates]`` section with *block*."""
    path = layout.marker_path(root)
    head = path.read_text(encoding="utf-8").split("# Update check.")[0]
    path.write_text(head + block, encoding="utf-8", newline="\n")


def _leave_the_project(monkeypatch, tmp_path) -> Path:
    """Put the process in an empty folder outside any project."""
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.delenv(layout.ROOT_ENV_VAR, raising=False)
    monkeypatch.chdir(empty)
    return empty


@workflow(purpose="With a newer wfc in the cached answer, a command prints "
                  "the one line on stderr after its own output, once a day "
                  "for the offered version: not again the same day, again "
                  "the next day, and never once the installed version is the "
                  "offered one")
def test_a_command_prints_the_update_line_once_a_day_until_the_upgrade(
        tmp_project, tmp_path, monkeypatch, capsys):
    stub_terminal(monkeypatch, False, stderr=True)
    stub_wall_clock(monkeypatch, NOON)

    口 = Step(step_num=1, name="A newer wfc is published and the check has run",
             purpose="The command's output comes first and the line is the "
                     "last thing printed, once")
    _check(monkeypatch, tmp_path / "home", INSTALLED, NEWER)
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
        assert cli_main(["list-samples"]) == 0
    capsys.readouterr()

    口 = Step(step_num=2, name="The same command again that day",
             purpose="Its output is unchanged and no line follows it")
    rc, listing, err = _run(capsys, ["list-samples"])
    assert (rc, err) == (0, "")
    assert listing.strip()
    assert printed.getvalue() == listing + LINE

    口 = Step(step_num=3, name="The next day",
             purpose="The line is printed again, once for that day")
    stub_wall_clock(monkeypatch, NEXT_NOON)
    assert _run(capsys, ["list-samples"]) == (0, listing, LINE)
    assert _run(capsys, ["list-samples"]) == (0, listing, "")

    口 = Step(step_num=4, name="The installed wfc is the offered one",
             purpose="A cached answer that offered this version to an older "
                     "install prints nothing here, on a day with no line yet")
    _check(monkeypatch, tmp_path / "home-upgraded", UPGRADED_FROM, INSTALLED,
           installed=UPGRADED_FROM)
    assert release.update_notice_due(
        UPGRADED_FROM, check=True, prereleases=None,
        path=layout.update_check_path(Path.home()),
        notice_path=layout.update_notice_path(Path.home())) == INSTALLED
    assert _run(capsys, ["list-samples"]) == (0, listing, "")


def _not_a_terminal(monkeypatch, project, tmp_path):
    stub_terminal(monkeypatch, False, stderr=False)
    return ["list-samples"]


def _run_step(monkeypatch, project, tmp_path):
    stub_readiness_probes(monkeypatch, git=None, docker="fail")
    return ["run-step", "--node-id", "n1", "--sample", "s1"]


def _canvas(monkeypatch, project, tmp_path):
    # Named a folder that is no project, wfc canvas returns 1 before it
    # binds a port; the working directory is still the project, so its
    # settings leave the check on.
    not_a_project = tmp_path / "not-a-project"
    not_a_project.mkdir()
    return ["canvas", "--project-root", str(not_a_project)]


def _restore_sample(monkeypatch, project, tmp_path):
    source = tmp_path / "reads.txt"
    source.write_text("ACGT\n", encoding="utf-8", newline="\n")
    assert cli_main(["register-sample", "--name", "s1", "--source", str(source)]) == 0
    return ["restore-sample", "--name", "s1"]


def _doctor(monkeypatch, project, tmp_path):
    stub_readiness_probes(monkeypatch, git="ok", dvc="ok", docker="ok", samples="ok")
    return ["doctor"]


def _check_off(monkeypatch, project, tmp_path):
    _set_updates(project, "[updates]\ncheck = false\n")
    return ["list-samples"]


def _invalid_config(monkeypatch, project, tmp_path):
    _set_updates(project, '[updates]\ncheck = "sometimes"\n')
    return ["list-samples"]


#: name -> (argv or a setup returning it, the exception the command ends in).
NEVER_PRINTED = {
    "stderr is not a terminal": (_not_a_terminal, None),
    "--json": (["list-samples", "--json"], None),
    "export --path": (["export", "--run", "999999", "--slot", "out", "--path"], None),
    "cache pull": (["cache", "pull", "--sample", "no-such-sample"], None),
    "run-step": (_run_step, None),
    "restore-sample": (_restore_sample, None),
    "fail_pipeline": (["fail_pipeline", "--pipeline-id", "no-such-pipeline"], None),
    "wfc canvas": (_canvas, None),
    "wfc doctor": (_doctor, None),
    "pipeline-summary (hidden)": (["pipeline-summary", "--pipeline-id", "no-such"], None),
    "seed (hidden)": (["seed"], None),
    "[updates] check = false": (_check_off, None),
    "an invalid wf-canvas.toml": (_invalid_config, None),
    "the command raises": (
        ["register-module", "--name", "m", "--contracts", "{not json"], ValueError),
    "the command exits through SystemExit": (["list-samples", "--no-such-flag"], SystemExit),
}


@workflow(purpose="The update line is never printed where it would be in the "
                  "way: stderr not a terminal, --json or export --path, the "
                  "verbs the engine runs, the hidden verbs, wfc canvas, wfc "
                  "doctor, the check turned off, an invalid wf-canvas.toml, "
                  "a command that raises or exits through SystemExit; and "
                  "the command's exit code, stdout and stderr are the same "
                  "with and without an offer")
@pytest.mark.parametrize("case", list(NEVER_PRINTED), ids=list(NEVER_PRINTED))
def test_the_update_line_is_never_printed(case, tmp_project, tmp_path, monkeypatch, capsys):
    stub_terminal(monkeypatch, False, stderr=True)
    setup, raises = NEVER_PRINTED[case]
    # A case's setup may run a command of its own (restore-sample registers
    # its sample), and with stderr a terminal that command reads the cached
    # answer: the home is the test's own before it does.
    redirect_home(monkeypatch, tmp_path / "home-setup")
    argv = setup(monkeypatch, tmp_project, tmp_path) if callable(setup) else setup

    _check(monkeypatch, tmp_path / "home-plain", INSTALLED)
    assert _due() is None
    plain = _run(capsys, argv, raises)
    _check(monkeypatch, tmp_path / "home-offer", INSTALLED, NEWER)
    offered = _run(capsys, argv, raises)

    assert "A newer wfc is out" not in plain[2] + offered[2]
    if case == "wfc doctor":
        # Doctor's own row names the newer version on stdout; that is its job.
        assert offered[0] == plain[0] and offered[2] == plain[2]
    else:
        assert offered == plain
    # The offer was there to print, and no line was recorded for it.
    assert _due() == NEWER


@workflow(purpose="The update line reads only the cached answer: with every "
                  "request refused, a short command sends none and still "
                  "prints the line")
def test_the_update_line_sends_no_request(tmp_project, tmp_path, monkeypatch, capsys):
    stub_terminal(monkeypatch, False, stderr=True)
    asked = _check(monkeypatch, tmp_path / "home", INSTALLED, NEWER)
    sent = len(asked)
    refused = refuse_release_http(monkeypatch)

    rc, _out, err = _run(capsys, ["list-samples"])

    assert (rc, err) == (0, LINE)
    assert refused == [] and len(asked) == sent


@workflow(purpose="Outside a project there is no setting to read, so the "
                  "check counts as on: a command run in an empty folder "
                  "prints the update line after its own error, and wfc init "
                  "prints it after scaffolding a new project")
def test_the_update_line_is_printed_outside_a_project(tmp_path, monkeypatch, capsys):
    stub_terminal(monkeypatch, False, stderr=True)
    stub_readiness_probes(monkeypatch, git="ok", dvc="ok", docker="ok", samples="ok")
    _leave_the_project(monkeypatch, tmp_path)
    _check(monkeypatch, tmp_path / "home", INSTALLED, NEWER)

    rc, _out, err = _run(capsys, ["list-samples"])
    assert rc != 0
    assert err.endswith(LINE) and err.count("A newer wfc is out") == 1

    stub_wall_clock(monkeypatch, NEXT_NOON + 86400 * 400)
    root = tmp_path / "fresh"
    rc, out, err = _run(capsys, ["init", "--dir", str(root),
                                 "--archive", str(project_archive_dir(root)), "--yes"])
    assert rc == 0, out + err
    assert layout.marker_path(root).exists()
    assert err.endswith(LINE) and err.count("A newer wfc is out") == 1


#: Run a short command and say which of wfc's modules the interpreter holds.
_SHORT_COMMAND = (
    "import json, sys\n"
    "from wfc.cli import cli_main\n"
    "code = cli_main(['list-samples'])\n"
    "print(json.dumps({'exit': code, 'loaded': sorted(\n"
    "    name for name in sys.modules if name.startswith('wfc'))}))\n"
)


@workflow(purpose="A short command whose stderr is not a terminal has no "
                  "line to print, so it does not load the notice's code: in "
                  "a fresh interpreter the notice module is absent after the "
                  "command, and nothing is written to the home")
def test_a_short_command_off_a_terminal_does_not_load_the_notice(tmp_path):
    home, empty = tmp_path / "home", tmp_path / "empty"
    home.mkdir()
    empty.mkdir()
    # The child reads its home from the environment, which the test's own
    # redirect of Path.home() does not reach.
    env = os.environ.copy()
    env["USERPROFILE" if os.name == "nt" else "HOME"] = str(home)
    env.pop(layout.ROOT_ENV_VAR, None)

    # Captured, the child's stderr is a pipe.
    ran = subprocess.run([sys.executable, "-c", _SHORT_COMMAND], cwd=empty, env=env,
                         capture_output=True, text=True, encoding="utf-8")

    assert ran.stdout.strip(), ran.stderr
    report = json.loads(ran.stdout.strip().splitlines()[-1])
    # The command ran to its own answer: outside a project it says so and returns 1.
    assert report["exit"] == 1 and "wfc.cli" in report["loaded"]
    assert "wfc.cli_notice" not in report["loaded"]
    assert "A newer wfc is out" not in ran.stderr
    assert list(home.iterdir()) == []


def test_every_hidden_verb_is_among_the_commands_that_never_print_the_line():
    sub = next(action for action in cli.build_parser()._actions
               if isinstance(action, argparse._SubParsersAction))
    hidden = {choice.dest for choice in sub._choices_actions
              if choice.help is argparse.SUPPRESS}
    assert hidden and hidden <= cli.NO_UPDATE_LINE
    assert {"canvas", "doctor"} <= cli.NO_UPDATE_LINE
