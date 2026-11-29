"""The update notice's answers: doctor's four states, and when the terminal line is due.

Covers:
  - Tier 2: ``update_status`` runs the check in the caller's thread and
    answers one of four states: a newer version is out (with the version
    and the pip command), up to date, the check is off, or the check could
    not be made (with a short reason). A failed request with a cached offer
    answers the cached offer.
  - Tier 2: ``update_notice_due`` answers the offered version when a line is
    due: there is a cached offer newer than the installed version and no
    line was recorded for that version on the same calendar day. It reads
    two files and sends nothing. ``record_update_notice`` records the line.
  - Tier 1: Layout's path of the notice's file; the stderr terminal helper
    and its fake.

Every request goes to the faked HTTP seam (``fakes.fake_release_http``); the
home is redirected and each call is handed Layout's paths under it.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from axiom_annotations import workflow

from tests.fixtures.fakes import fake_release_http, redirect_home, stub_terminal
from wfc import confirm, layout, release

PYPI = release.PYPI_JSON_URL


def _files() -> list[dict]:
    return [{"filename": "workflow_canvas.whl", "yanked": False}]


PYPI_ANSWER = {"releases": {"0.8.0": _files(), "0.8.2": _files(), "0.9.0b1": _files()}}


def _at(day: int, hour: int, minute: int = 0) -> float:
    """A moment of the user's own clock: January *day*, 2027, local time."""
    return datetime(2027, 1, day, hour, minute).timestamp()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The test's own home directory, holding the check's answer and the notice's record."""
    return redirect_home(monkeypatch, tmp_path / "home")


def _status(home, installed="0.8.0", *, check=True, now=None):
    return release.update_status(installed, check=check, prereleases=None,
                                 path=layout.update_check_path(home), now=now)


def _due(home, installed="0.8.0", *, check=True, prereleases=None, now):
    return release.update_notice_due(installed, check=check, prereleases=prereleases,
                                     path=layout.update_check_path(home),
                                     notice_path=layout.update_notice_path(home), now=now)


@workflow(purpose="The check run in the caller's thread answers that a newer "
                  "version is out, with the version and the pip command, or "
                  "that the installed version is up to date")
@pytest.mark.parametrize("installed, expected", [
    ("0.8.0", {"state": "newer", "version": "0.8.2",
               "command": "pip install -U workflow-canvas"}),
    ("0.8.2", {"state": "current"}),
])
def test_the_status_says_newer_or_up_to_date_from_pypis_answer(home, monkeypatch,
                                                                installed, expected):
    requests = fake_release_http(monkeypatch, {
        PYPI: (200, PYPI_ANSWER),
        release.public_changelog_url(): (200, "## [0.8.2] — 2026-11-20\n\n### Fixed\n- A fix.\n"),
    })

    status = _status(home, installed, now=_at(15, 9))

    assert status == expected
    assert [sent["url"] for sent in requests][:1] == [PYPI]
    # Within the day the same answer comes from the cached file, with no request.
    asked = len(requests)
    assert _status(home, installed, now=_at(15, 10)) == expected
    assert len(requests) == asked


@workflow(purpose="With the check off the status says so: nothing is "
                  "requested and no file is read or written")
def test_the_status_says_the_check_is_off_and_sends_nothing(home, monkeypatch):
    requests = fake_release_http(monkeypatch, {PYPI: (200, PYPI_ANSWER)})

    status = _status(home, check=False, now=_at(15, 9))

    assert status == {"state": "off"}
    assert requests == []
    assert not layout.update_check_path(home).exists()


@workflow(purpose="A request that fails is told apart from up to date: the "
                  "status says the check could not be made and why")
@pytest.mark.parametrize("pypi_answer, reason", [
    (OSError("network unreachable"), "PyPI could not be reached"),
    (TimeoutError("timed out"), "PyPI could not be reached"),
    ((503, "Service Unavailable"), "PyPI answered HTTP 503"),
    ((200, "<html>not json</html>"), "PyPI's answer could not be read"),
], ids=["offline", "timeout", "non-200", "not-json"])
def test_the_status_says_could_not_check_when_the_request_fails(home, monkeypatch,
                                                                pypi_answer, reason):
    fake_release_http(monkeypatch, {PYPI: pypi_answer})

    status = _status(home, now=_at(15, 9))

    assert status == {"state": "unknown", "reason": reason}
    assert not layout.update_check_path(home).exists()


@workflow(purpose="A failed request a day after an answer that made an offer "
                  "still reports that offer; one after an answer with no "
                  "offer says the check could not be made")
@pytest.mark.parametrize("installed, expected", [
    ("0.8.0", {"state": "newer", "version": "0.8.2",
               "command": "pip install -U workflow-canvas"}),
    ("0.8.2", {"state": "unknown", "reason": "PyPI could not be reached"}),
])
def test_a_failed_request_reports_the_cached_offer(home, monkeypatch, installed, expected):
    answers = {PYPI: (200, PYPI_ANSWER)}
    fake_release_http(monkeypatch, answers)
    _status(home, installed, now=_at(15, 9))

    answers[PYPI] = OSError("network unreachable")
    status = _status(home, installed, now=_at(17, 9))

    assert status == expected


@workflow(purpose="The terminal line is due once per calendar day for an "
                  "offered version: due until it is recorded, not again that "
                  "day, due again the next day, and nothing is ever requested")
def test_the_line_is_due_once_a_day_for_an_offered_version(home, monkeypatch):
    requests = fake_release_http(monkeypatch, {PYPI: (200, PYPI_ANSWER)})

    # No answer cached yet: nothing to say, and the line does not ask.
    assert _due(home, now=_at(15, 9)) is None
    assert requests == []

    _status(home, now=_at(15, 9))
    asked = len(requests)

    assert _due(home, now=_at(15, 9)) == "0.8.2"
    # Asking does not record: it stays due until the line is printed.
    assert _due(home, now=_at(15, 10)) == "0.8.2"
    release.record_update_notice("0.8.2", notice_path=layout.update_notice_path(home),
                                 now=_at(15, 10))
    assert _due(home, now=_at(15, 23)) is None
    # Ninety minutes later it is the next day; the cached answer is not asked again.
    assert _due(home, now=_at(16, 0, 30)) == "0.8.2"
    assert _due(home, now=_at(18, 12)) == "0.8.2"
    assert len(requests) == asked
    # The record is the notice's own file; the check's answer is untouched by it.
    assert layout.update_notice_path(home).is_file()
    assert _status(home, now=_at(15, 11))["state"] == "newer"


@workflow(purpose="A recorded line is for one version: after the upgrade "
                  "nothing is due, a different offered version is due the "
                  "same day, and with the check off nothing is due")
def test_the_line_follows_the_installed_and_the_offered_version(home, monkeypatch):
    fake_release_http(monkeypatch, {PYPI: (200, PYPI_ANSWER)})
    _status(home, now=_at(15, 9))
    release.record_update_notice("0.8.2", notice_path=layout.update_notice_path(home),
                                 now=_at(15, 9))

    assert _due(home, "0.8.0", now=_at(15, 10)) is None
    assert _due(home, "0.8.0", prereleases=True, now=_at(15, 10)) == "0.9.0b1"
    assert _due(home, "0.8.2", now=_at(16, 10)) is None
    assert _due(home, "0.8.0", check=False, now=_at(16, 10)) is None


def test_the_notice_file_sits_beside_the_update_check_answer(tmp_path):
    """Layout derives the notice's file from the home handed in and creates nothing."""
    path = layout.update_notice_path(tmp_path)

    assert path == tmp_path / ".wfc" / "update-notice.json"
    assert path.parent == layout.update_check_path(tmp_path).parent
    assert not path.parent.exists()


def test_stderr_is_no_terminal_under_capture_and_the_fake_makes_it_one(capfd, monkeypatch):
    """Captured stderr is not a terminal; ``stub_terminal`` answers for it when asked."""
    assert confirm.stderr_is_terminal() is False

    stub_terminal(monkeypatch, False, stderr=True)

    assert confirm.stderr_is_terminal() is True
    assert confirm.stdin_is_interactive() is False
