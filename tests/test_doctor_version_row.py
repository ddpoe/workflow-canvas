"""wfc doctor's version row: the installed wfc, and whether a newer one is out.

``wfc doctor`` prints one ``wfc version`` row first, under ``Version:``,
before the run-readiness rows. It runs the update check itself and waits for
it. The row says a newer version is out (with the pip command), up to date,
that the check is off, or that the check could not be made and why; only the
last warns, and the row never changes doctor's exit code. With ``--json`` it
is the top-level ``version`` key.

Every request goes to the faked HTTP seam (``fakes.fake_release_http``) and
the home is redirected, so the check's answer is the test's own. The
installed version is the real one; the newer release is derived from it.
"""

from __future__ import annotations

import json

import pytest
from axiom_annotations import Step, workflow
from packaging.version import Version

from tests.fixtures.fakes import fake_release_http, redirect_home, stub_readiness_probes
from wfc import layout, release
from wfc.cli import cli_main

PYPI = release.PYPI_JSON_URL
INSTALLED = release.installed_wfc_version()
_BASE = Version(INSTALLED)
#: A stable release newer than the installed one.
NEWER = f"{_BASE.major}.{_BASE.minor}.{_BASE.micro + 1}"


def _pypi(*versions: str) -> tuple[int, dict]:
    files = [{"filename": "workflow_canvas.whl", "yanked": False}]
    return 200, {"releases": {version: files for version in versions}}


def _set_updates(root, block: str) -> None:
    """Replace the project's ``[updates]`` section with *block*."""
    path = layout.marker_path(root)
    head = path.read_text(encoding="utf-8").split("# Update check.")[0]
    path.write_text(head + block, encoding="utf-8", newline="\n")


def _doctor(monkeypatch, capsys, cwd, *flags: str, docker: str = "ok") -> tuple[int, str]:
    stub_readiness_probes(monkeypatch, git="ok", dvc="ok", docker=docker, samples="ok")
    monkeypatch.chdir(cwd)
    capsys.readouterr()
    rc = cli_main(["doctor", *flags])
    return rc, capsys.readouterr().out


def _version_rows(out: str) -> list[str]:
    return [line for line in out.splitlines() if "] wfc version" in line]


@workflow(purpose="wfc doctor shows exactly one version row, first, in each "
                  "of its four states: up to date, a newer version with the "
                  "pip command, could not check with the reason (the only "
                  "warning), and the check off; the exit code is the same in "
                  "every state, failing or not")
def test_doctor_shows_one_version_row_in_each_state(tmp_project, tmp_path, monkeypatch,
                                                    capsys):
    answers: dict = {}
    requests = fake_release_http(monkeypatch, answers)

    口 = Step(step_num=1, name="Nothing newer is published",
             purpose="The row is OK and says up to date; this run's exit "
                     "code is the one the other states are held to")
    redirect_home(monkeypatch, tmp_path / "home-current")
    answers[PYPI] = _pypi(INSTALLED)
    baseline, out = _doctor(monkeypatch, capsys, tmp_project)
    assert _version_rows(out) == [f"  [  OK] wfc version  {INSTALLED} (up to date)"]
    assert out.splitlines()[0] == "Version:"
    assert out.index("] wfc version") < out.index("Run-readiness:")
    assert baseline == 0, out
    failing_baseline, _ = _doctor(monkeypatch, capsys, tmp_project, docker="fail")
    assert failing_baseline == 1

    口 = Step(step_num=2, name="A newer version is published",
             purpose="The row is OK, names the version and the pip command; "
                     "the exit code is unchanged, passing and failing")
    redirect_home(monkeypatch, tmp_path / "home-newer")
    answers[PYPI] = _pypi(INSTALLED, NEWER)
    rc, out = _doctor(monkeypatch, capsys, tmp_project)
    assert _version_rows(out) == [
        f"  [  OK] wfc version  {INSTALLED} — {NEWER} is out: "
        f"{release.install_command(NEWER)}"]
    assert rc == baseline
    rc, out = _doctor(monkeypatch, capsys, tmp_project, docker="fail")
    assert rc == failing_baseline
    assert len(_version_rows(out)) == 1

    口 = Step(step_num=3, name="PyPI cannot be reached",
             purpose="The row warns that the check could not be made and "
                     "why; doctor still exits as before")
    redirect_home(monkeypatch, tmp_path / "home-offline")
    answers[PYPI] = OSError("network unreachable")
    rc, out = _doctor(monkeypatch, capsys, tmp_project)
    assert _version_rows(out) == [
        f"  [WARN] wfc version  {INSTALLED} (could not check: PyPI could not be reached)"]
    assert rc == baseline

    口 = Step(step_num=4, name="The project turns the check off",
             purpose="The row is OK and says the check is off; nothing is "
                     "requested")
    _set_updates(tmp_project, "[updates]\ncheck = false\n")
    redirect_home(monkeypatch, tmp_path / "home-off")
    answers[PYPI] = _pypi(INSTALLED, NEWER)
    asked = len(requests)
    rc, out = _doctor(monkeypatch, capsys, tmp_project)
    assert _version_rows(out) == [f"  [  OK] wfc version  {INSTALLED} (update check is off)"]
    assert rc == baseline
    assert len(requests) == asked


@workflow(purpose="wfc doctor --json carries the version row as a top-level "
                  "version key with a check item's four fields; ok, checks "
                  "and env_images do not hold it")
def test_doctor_json_carries_the_version_row(tmp_project, tmp_path, monkeypatch, capsys):
    redirect_home(monkeypatch, tmp_path / "home")
    fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED, NEWER)})

    rc, out = _doctor(monkeypatch, capsys, tmp_project, "--json")

    report = json.loads(out)
    assert report["version"] == {
        "name": "wfc version", "status": "ok",
        "message": f"{INSTALLED} — {NEWER} is out: {release.install_command(NEWER)}",
        "fix_hint": None}
    assert rc == 0 and report["ok"] is True
    names = [item["name"] for item in report["checks"] + report["env_images"]]
    assert "wfc version" not in names


@workflow(purpose="Outside a project wfc doctor still shows the version row: "
                  "there is no setting to read, so the check is on and PyPI "
                  "is asked")
def test_doctor_outside_a_project_checks_and_shows_the_row(tmp_path, monkeypatch, capsys):
    redirect_home(monkeypatch, tmp_path / "home")
    requests = fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED, NEWER)})
    empty = tmp_path / "empty"
    empty.mkdir()

    _rc, out = _doctor(monkeypatch, capsys, empty)

    assert _version_rows(out) == [
        f"  [  OK] wfc version  {INSTALLED} — {NEWER} is out: "
        f"{release.install_command(NEWER)}"]
    assert [sent["url"] for sent in requests][:1] == [PYPI]


@workflow(purpose="With an invalid wf-canvas.toml the version row warns that "
                  "the check could not be made, giving the config's own "
                  "refusal, and nothing is requested")
def test_doctor_with_an_invalid_config_says_why_it_could_not_check(tmp_project, tmp_path,
                                                                   monkeypatch, capsys):
    from wfc.persistence import read_config

    redirect_home(monkeypatch, tmp_path / "home")
    requests = fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED, NEWER)})
    _set_updates(tmp_project, '[updates]\ncheck = "sometimes"\n')
    with pytest.raises(ValueError) as refusal:
        read_config(tmp_project)

    _rc, out = _doctor(monkeypatch, capsys, tmp_project)

    assert _version_rows(out) == [
        f"  [WARN] wfc version  {INSTALLED} (could not check: {refusal.value})"]
    assert requests == []


@workflow(purpose="With a wf-canvas.toml that cannot be opened, doctor's "
                  "version row is built all the same: it warns that the "
                  "check could not be made because the file could not be "
                  "read, it is not a failing row, and nothing is requested")
def test_the_version_row_with_an_unreadable_config_says_it_could_not_be_read(
        tmp_project, tmp_path, monkeypatch):
    from wfc.cli_notice import version_row

    redirect_home(monkeypatch, tmp_path / "home")
    requests = fake_release_http(monkeypatch, {PYPI: _pypi(INSTALLED, NEWER)})
    # A folder where the file should be: it exists and opening it is refused,
    # on every platform and for every user.
    config = layout.marker_path(tmp_project)
    config.unlink()
    config.mkdir()

    row = version_row(tmp_project)

    assert (row.name, row.status, row.message) == (
        "wfc version", "warn",
        f"{INSTALLED} (could not check: wf-canvas.toml could not be read)")
    assert requests == []
