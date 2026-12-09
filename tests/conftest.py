"""
Suite-wide pytest fixtures and skip-guards.

Fixtures include tmp_project (a project root with DB, config and fixture
methods) and cli (the in-process CLI runner); the tool skip-guards are the
``requires_*`` marks; ``WFC_TEST_SHARD`` runs one shard of the suite. Pipeline fixtures are re-exported from
tests/fixtures/conftest.py; production-path builders live in the
tests/fixtures/routes/ package.
"""

import functools
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from sqlmodel import SQLModel, Session, create_engine

# Re-export pipeline-fixture infrastructure so tests at any depth can use
# register_fixture_methods / pipeline_factory without having to live under
# tests/e2e/.  The fixtures themselves live in tests/fixtures/conftest.py;
# the production-path builders live in the tests/fixtures/routes/ package.
from tests.fixtures.conftest import (  # noqa: F401
    FIXTURE_ENV_NAME,
    register_fixture_methods,
    pipeline_factory,
    register_imaging_methods,
    imaging_pipeline_factory,
    processes,
    stub_readiness_probes,
)
from tests.fixtures.fakes import (  # noqa: F401
    fixture_env_record as _write_fixture_env_record,
    make_marker_project,
    seed_sample_row,
    stub_bind_probe,
    stub_docker_bridge_gateway,
    write_wfc_marker as _make_wfc_marker,
)
from tests.fixtures import routes
from tests.fixtures.routes import (  # noqa: F401
    create_sample_csv,
    init_test_project,
    project_archive_dir,
    register_sample_row,
    register_test_method,
    run_cli,
    sample_source_dir,
    write_env_record,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# =============================================================================
# One shard of the suite, for CI's split Windows job
# =============================================================================

#: ``i/n`` (1-based): run only shard *i* of *n*. CI's Windows job sets it on
#: each of its parallel runners (``.github/workflows/ci.yml``).
SHARD_ENV_VAR = "WFC_TEST_SHARD"


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Keep one shard of the selected tests when ``WFC_TEST_SHARD`` is ``i/n``.

    Runs after the marker selection, so the shards split the tests that run.
    Shard *i* keeps every *n*-th test in node-id order, starting at the
    *i*-th: the shards are disjoint, together they are the whole run, and
    each holds about the same number of tests. Unset, nothing is deselected.
    """
    spec = os.environ.get(SHARD_ENV_VAR, "").strip()
    if not spec:
        return
    try:
        index, count = (int(part) for part in spec.split("/"))
    except ValueError:
        raise pytest.UsageError(f"{SHARD_ENV_VAR} must be i/n, such as 2/3, not {spec!r}") from None
    if not 1 <= index <= count:
        raise pytest.UsageError(f"{SHARD_ENV_VAR}={spec!r}: the shard must be between 1 and {count}")
    order = sorted(range(len(items)), key=lambda k: items[k].nodeid)
    kept = {k for rank, k in enumerate(order) if rank % count == index - 1}
    deselected = [item for k, item in enumerate(items) if k not in kept]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for k, item in enumerate(items) if k in kept]


# =============================================================================
# No background git maintenance in any test repository
# =============================================================================

@pytest.fixture(scope="session", autouse=True)
def _no_git_auto_maintenance():
    """Turn off git's automatic maintenance for every git the suite runs.

    ``git commit`` starts ``git maintenance run --auto --detach``; git 2.5x's
    geometric repack can fire in a tiny repository (its loose-object estimate
    is one fan-out directory times 256) and pack it, in the background, under
    a test that reads its loose objects. The keys go through
    ``GIT_CONFIG_COUNT``, so they reach the repositories production code
    makes and runs git in too, not only the fixtures'.
    """
    import os

    base = int(os.environ.get("GIT_CONFIG_COUNT", "0") or 0)
    for i, (key, value) in enumerate((("maintenance.auto", "false"), ("gc.auto", "0")),
                                     start=base):
        os.environ[f"GIT_CONFIG_KEY_{i}"] = key
        os.environ[f"GIT_CONFIG_VALUE_{i}"] = value
    os.environ["GIT_CONFIG_COUNT"] = str(base + 2)
    yield


# =============================================================================
# DVC's console log handlers write to the session's streams
# =============================================================================

@pytest.fixture(scope="session", autouse=True)
def _dvc_logs_to_the_session_streams():
    """Import DVC once per test process, before any test captures output.

    ``import dvc`` runs ``dvc.logger.setup()``, which builds DVC's console
    handlers around the ``sys.stdout`` and ``sys.stderr`` of that moment and
    never looks them up again. When the first import happens inside a test
    that captures output (``capsys``, ``capfd``, ``run_cli``'s redirect), the
    handlers keep that test's capture stream, which is closed when the test
    ends; the next DVC log record in the same process (``Repo.init`` logs one)
    then raises ``LoggingException``. Importing DVC here, while the streams
    are the session's, keeps the handlers on streams that stay open for the
    whole run, whichever test imports DVC first in the process or xdist
    worker.
    """
    if _dvc_available():
        import dvc  # noqa: F401
    yield


# =============================================================================
# Suite invariant: nothing lands in the developer's ~/.wfc/archives/
# =============================================================================

@pytest.fixture(scope="session", autouse=True)
def _home_archive_leak_guard():
    """Fail the session if it created a DVC archive in the real home directory.

    ``init_project`` defaults its archive to ``~/.wfc/archives/<project>`` and
    ``init_dvc`` pre-creates it, so a test that does not name one writes
    outside every temp root pytest cleans up. The leak went unnoticed for the
    life of the suite and was only ever fixed one call site at a time.

    A runtime snapshot rather than a scan of the source: it is route-agnostic,
    so it catches a leak through any path — a CLI invocation, the demo
    scaffold, a helper that never writes the token ``init_project`` — where a
    static scan only catches the calls it can see. It is autouse and
    session-scoped, so it is active in the default suite and under
    ``-m integration`` alike, which matters because the leak only manifests in
    the latter.

    Sorted listings are compared rather than counts, and the failure names the
    directories that appeared: the absolute count has been misreported more
    than once, and a number tells the next person nothing about what to delete.

    **New names are not the whole leak.** The directory the default archive
    resolves to is named after the project directory, and those names are
    deterministic pytest ``tmp_path`` basenames — ``proj``, ``engine0``,
    ``canvas_run_project0``. Once a leak has happened under one of them the
    name is already present, so a name-only comparison goes green on every
    re-leak through the same route, and a leak that only adds bytes to an
    existing directory was never visible at all. The guard therefore also
    records when the session started and fails on any archive directory whose
    tree holds an entry written after that, whatever it is named.

    The one shape it still cannot see is a bare ``mkdir(exist_ok=True)`` on an
    existing empty directory that writes nothing: there is no observable on
    disk. Everything that puts bytes in ~ is covered.

    The update check's answer, ``~/.wfc/update-check.json``, is held to the
    same rule: the session fails when it appeared or was written during the
    run. So is the record of the last update line the CLI printed,
    ``~/.wfc/update-notice.json``.

    ``Path.home()`` does not reach the developer's home in a test:
    ``_a_home_of_its_own`` points it at an empty directory for every test.
    This guard is the backstop for the routes that fixture does not cover:
    a subprocess, which reads the home from its environment, and a lookup
    of the environment itself (``expanduser``). It reads the real home
    here, at session start, before any test's redirect.

    The full rule and the suite's other invariants are in
    ``tests/test_suite_invariants.py``.
    """
    archives = Path.home() / ".wfc" / "archives"
    update_files = {
        "update-check answer": Path.home() / ".wfc" / "update-check.json",
        "update-line record": Path.home() / ".wfc" / "update-notice.json",
    }

    def update_file_mtimes() -> dict[str, float | None]:
        mtimes: dict[str, float | None] = {}
        for label, path in update_files.items():
            try:
                mtimes[label] = path.stat().st_mtime
            except OSError:
                mtimes[label] = None
        return mtimes

    def listing() -> list[str]:
        if not archives.is_dir():
            return []
        return sorted(entry.name for entry in archives.iterdir())

    def written_since(root: Path, cutoff: float) -> str | None:
        """Return the first path under *root* written at or after *cutoff*."""
        for candidate in [root, *root.rglob("*")]:
            try:
                if candidate.stat().st_mtime >= cutoff:
                    return str(candidate)
            except OSError:
                continue
        return None

    before = set(listing())
    files_before = update_file_mtimes()
    started = time.time()
    yield
    for label, after_mtime in update_file_mtimes().items():
        if (after_mtime is not None and after_mtime != files_before[label]
                and after_mtime >= started):
            raise AssertionError(
                f"SUITE INVARIANT 4 — this run wrote wfc's {label} in "
                f"the developer's home: {update_files[label]}. Path.home() is "
                "redirected for every test, so this came another way: a test "
                "that runs wfc in a subprocess must pass an environment with "
                "the home redirected (USERPROFILE on Windows, HOME on POSIX) "
                "and turn the check off in its project ([updates] check = "
                "false). Delete the file once the test is fixed."
            )
    after = listing()
    added = [name for name in after if name not in before]
    grew = []
    for name in after:
        if name in added:
            continue
        witness = written_since(archives / name, started)
        if witness is not None:
            grew.append((name, witness))

    if added or grew:
        lines = []
        if added:
            lines.append(
                f"this run created {len(added)} archive director(y/ies) in "
                "the developer's home:"
            )
            lines += [f"  {archives / name}" for name in added]
        if grew:
            lines.append(
                f"this run wrote into {len(grew)} archive director(y/ies) "
                "that already existed in the developer's home:"
            )
            lines += [f"  {archives / name} (e.g. {witness})"
                      for name, witness in grew]
        raise AssertionError(
            "SUITE INVARIANT 4 — " + "\n".join(lines)
            + "\n\ninit_project resolves ~/.wfc/archives/<project> when no "
            "archive= is given, and init_dvc pre-creates it, so nothing here "
            "is cleaned up by pytest. The directory name comes from the "
            "project directory, so a repeat leak reuses a name that is "
            "already there — which is why growth counts too. Pass "
            "archive=str(project_archive_dir(project_dir)) — or go through "
            "tests.fixtures.conftest.init_test_project, which does it for you. "
            "Delete the directories listed above once the call site is fixed."
        )


#: The one sentence the guard below fails with; ``{what}`` names what was
#: reached.
REACHED_BEFORE_A_TEST = (
    "SUITE INVARIANT 4 — {what} was reached before a test's own home was set: "
    "a fixture wider than one test runs before it, so give that fixture a "
    "home of its own (redirect_home) or make it function-scoped."
)


@pytest.fixture(scope="session", autouse=True)
def _no_real_home_or_network_before_a_test():
    """Fail a fixture wider than one test that reaches the real ``~/.wfc/`` or the network.

    Each test's own home and network guard (``_a_home_of_its_own``,
    ``_no_unfaked_update_check_requests``) are function-scoped, so a module-
    or session-scoped fixture runs before them, with ``Path.home()`` still
    the developer's and the update check's request still real. This guard
    covers that window, from session start: the registered fakes
    ``refuse_real_home_derivations`` and ``refuse_release_http_outside_a_test``
    stand at wfc's derivations of ``~/.wfc/`` and at the check's request,
    and a call that reaches either fails at once with one sentence
    (``REACHED_BEFORE_A_TEST``). Inside a test nothing changes: the home is
    redirected, so the derivations go through, and the per-test network
    guard patches over this one.

    The home it guards is the one of session start. Only wfc's own folder
    is guarded: git's global identity, Docker's and conda's config are read
    from the real home as before.

    A call on another thread (the about route's background check) cannot
    fail its fixture, so it is recorded and fails the session at its end.
    """
    import threading

    from tests.fixtures.fakes import (
        refuse_real_home_derivations,
        refuse_release_http_outside_a_test,
    )
    from wfc import release

    off_the_main_thread: list[str] = []

    def reached(what: str) -> None:
        sentence = REACHED_BEFORE_A_TEST.format(what=what)
        if threading.current_thread() is not threading.main_thread():
            off_the_main_thread.append(sentence)
        pytest.fail(sentence, pytrace=False)

    guard = pytest.MonkeyPatch()
    refuse_real_home_derivations(guard, Path.home(), reached)
    refuse_release_http_outside_a_test(guard, reached)
    try:
        yield
        release.wait_for_update_check(UPDATE_CHECK_SETTLE_S)
    finally:
        guard.undo()
    if off_the_main_thread:
        pytest.fail("\n".join(dict.fromkeys(off_the_main_thread)), pytrace=False)


# =============================================================================
# Suite invariant: no push worker outlives the test that started it
# =============================================================================

#: How long the guard waits for a push worker that was told to stop to finish
#: its last tick (seconds). A cancel's stop waits only
#: ``PUSH_WORKER_STOP_SECONDS`` and leaves a longer last push to end on its
#: own; on a loaded runner a push of a few files can take longer than that.
PUSH_WORKER_LAST_TICK_GRACE_S = 60.0


def _settle_push_workers(threads, *, grace: float = PUSH_WORKER_LAST_TICK_GRACE_S):
    """End the push-worker threads a test left running; return the ones that leaked.

    A worker whose stop event is already set was stopped by its pipeline and
    is finishing its last tick, which a cancel does not wait for: it gets
    *grace* seconds to end, and only one still running after them leaked. A
    worker no one stopped leaked: its stop event is set here and it gets ten
    seconds to end. Every thread is ended or given up on before this returns,
    so the next test starts clean.

    Args:
        threads: The push-worker threads still alive after the test.
        grace: Seconds a stopped worker gets to finish its last tick.

    Returns:
        The threads that leaked, in the order given.
    """
    import threading

    leaked = []
    for thread in threads:
        events = [arg for arg in getattr(thread, "_args", ()) if isinstance(arg, threading.Event)]
        if events and all(event.is_set() for event in events):
            thread.join(timeout=grace)
            if thread.is_alive():
                leaked.append(thread)
            continue
        for event in events:
            event.set()
        thread.join(timeout=10)
        leaked.append(thread)
    return leaked


@pytest.fixture(autouse=True)
def _push_worker_leak_guard():
    """Fail the test that leaves a push-worker thread running.

    ``run_pipeline`` starts a push worker on a daemon thread, and the worker
    ticks on the process engine until it is told to stop. One left running
    outlives its test, and once the next test rebinds the process engine it
    writes push state into that test's database: rows marked pushed or held
    in flight, a fresh database bootstrapped under ``init_project``. The
    failures it causes land in whichever test runs next, far from the leak.

    So the test that leaks is the one that fails, naming the thread. The
    guard ends the thread first (``_settle_push_workers``; its stop event is
    the second argument the thread was started with), so the leak ends here
    and the next test starts clean. A worker its pipeline stopped that is
    still finishing its last push, which a cancel leaves to end on its own,
    is waited for, not failed. A worker already running when the test
    started is not this test's.
    """
    import threading

    from wfc.execution.lifecycle import PUSH_WORKER_THREAD_NAME

    def running() -> list[threading.Thread]:
        return [t for t in threading.enumerate()
                if t.name == PUSH_WORKER_THREAD_NAME and t.is_alive()]

    before = set(running())
    yield
    leaked = _settle_push_workers([t for t in running() if t not in before])
    if not leaked:
        return
    pytest.fail(
        f"this test left {len(leaked)} push-worker thread(s) running "
        f"({', '.join(t.name + ' ' + str(t.ident) for t in leaked)}); the guard "
        "stopped and joined them. A push worker ticks on the process engine "
        "until it is stopped, so one that outlives its pipeline writes push "
        "state into the next test's database. Whatever starts one stops it "
        "before it returns (run_pipeline does, on every ending)."
    )


# =============================================================================
# The launch's bind check sees the project, unless a test says otherwise
# =============================================================================

@pytest.fixture(autouse=True)
def _bind_probe_sees_the_project(request, monkeypatch):
    """Answer the launch's bind-check container with "visible" in every unit test.

    Every ``run_pipeline`` and ``wfc try`` launch starts one short container
    to check that a step's binds show the project and the cache. Left real,
    that is a ``docker run`` per launch in tests that never meant to reach
    Docker: it depends on the machine, and on a host without the image it
    leaves a could-not-run note on stderr. The registered fake
    ``stub_bind_probe`` stands at that docker edge (the check's own verdict
    and Execution's gate stay real), armed "visible" here so a passing launch
    makes no extra call and prints nothing.

    A test that wants another answer calls ``stub_bind_probe(monkeypatch,
    "empty" | ...)`` itself; the later patch wins. A test marked
    ``integration`` runs the real probe.
    """
    if request.node.get_closest_marker("integration") is None:
        stub_bind_probe(monkeypatch, "visible")


@pytest.fixture(autouse=True)
def _bridge_gateway_is_loopback(request, monkeypatch):
    """Answer Docker's bridge-gateway question with ``127.0.0.1`` in every unit test.

    A dev-loop session on a Linux host asks Docker where its read service
    listens (``docker network inspect bridge``); Docker Desktop hosts never
    ask. Left real, a session test on Linux CI would reach Docker, and with
    no Docker start without the service. The registered fake
    ``stub_docker_bridge_gateway`` answers loopback here, so a session test
    sees the same service on every platform. A test that wants another
    answer calls the entry itself; a test marked ``integration`` asks Docker.
    """
    if request.node.get_closest_marker("integration") is None:
        stub_docker_bridge_gateway(monkeypatch, "127.0.0.1")


@pytest.fixture(autouse=True)
def _no_browser_opens(monkeypatch):
    """Record every browser open instead of opening one, in every test.

    ``wfc jupyter``, ``wfc canvas`` and ``wfc demo`` open the user's browser
    on their link once the server answers. Left real, a test that runs one
    of them would open a browser window on the machine running the suite.
    The registered spy ``stub_browser_open`` stands at ``webbrowser.open`` in
    every test, integration included, answering that a browser was opened.
    A test that reads the links, or wants no browser to open, calls the
    entry itself; the later patch wins.

    Returns:
        The links asked for, in order.
    """
    from tests.fixtures.fakes import stub_browser_open

    opened: list[str] = []
    stub_browser_open(monkeypatch, opened=opened)
    return opened


@pytest.fixture(autouse=True)
def _no_labelled_containers_running(request, monkeypatch):
    """Answer every listing of wfc's containers with none in every unit test.

    A cancel and an interrupted launch ask Environments to stop the
    containers carrying a pipeline's or a run's labels. Left real, that is a
    Docker call per cancel in tests that never meant to reach Docker. The
    registered fake ``fake_container_daemon`` stands at that docker edge (the
    stop's own logic and every caller's handling stay real), armed here with
    no containers running.

    A test that wants to see the calls, or start containers, calls
    ``fake_container_daemon(monkeypatch)`` itself; the later patch wins. A
    test marked ``integration`` reaches the real daemon.

    The daemon armed is ``fake_leftover_daemon``'s, a ``ContainerDaemon``
    that also answers the leftovers search (no images, an empty build
    cache), so a ``list-envs`` footer or a doctor row asking for the
    leftover counts never reaches Docker either. The process side of that
    search is armed empty beside it (``fake_build_processes``): no unit test
    reads the real process table or signals a real build client.
    """
    if request.node.get_closest_marker("integration") is None:
        from tests.fixtures.fakes import fake_build_processes, fake_leftover_daemon

        fake_leftover_daemon(monkeypatch)
        fake_build_processes(monkeypatch)


#: How long the network guard waits for an update check a test started to end
#: (seconds). A faked or refused request answers at once.
UPDATE_CHECK_SETTLE_S = 10.0


@pytest.fixture(autouse=True)
def _a_home_of_its_own(monkeypatch, tmp_path_factory):
    """Point ``Path.home()`` at an empty directory of the test's own, in every test.

    wfc keeps per-user state under the home: the update check's answer and
    the update line's record (``~/.wfc/update-check.json``,
    ``update-notice.json``) and init's default archive. Left real, a test
    that runs a wfc command reads the developer's own files, so the same
    test passes on a machine whose cached answer is fresh and fails on one
    without, and can write there. The registered fake ``redirect_home``
    stands at ``pathlib.Path.home`` in every test, integration included: the
    home is empty when the test starts, so no cached answer exists and what
    the network guard below catches is the same on every machine.

    Only ``Path.home()`` in the test process moves. No environment variable
    is set, so git, Docker, conda and every subprocess see the real home; a
    test that runs wfc in a subprocess redirects the home in the environment
    it passes. A test that wants a home it can name calls
    ``redirect_home(monkeypatch, ...)`` itself; the later patch wins.

    Returns:
        The directory ``Path.home()`` answers.
    """
    from tests.fixtures.fakes import redirect_home

    return redirect_home(monkeypatch, tmp_path_factory.mktemp("home"))


@pytest.fixture(autouse=True)
def _no_unfaked_update_check_requests(monkeypatch, _a_home_of_its_own):
    """Fail the test that lets the update check reach the network.

    ``wfc.release``'s update check is the one place wfc sends a request on
    its own (PyPI's JSON, the public changelog). The canvas's about route
    starts it on a background thread, ``wfc doctor`` runs it, and ``wfc
    run-pipeline``, ``wfc register-env`` and ``wfc try`` start it. Left
    real, a test opening the canvas or running one of those commands would
    reach PyPI. The registered fake ``refuse_release_http`` stands at that
    seam in every test, integration included: a request it refuses raises
    as an offline machine does, so the check's own handling stays real, and
    the test that made it fails here, naming the URL.

    Every test's home is empty when it starts (``_a_home_of_its_own``), so
    a check that runs never finds a cached answer: it always sends its
    request and is refused, on every machine.

    A test that wants answers calls ``fake_release_http(monkeypatch, ...)``
    itself; the later patch wins. A test about something else that runs one
    of the commands allowed to ask takes the ``quiet_update_check`` fixture.
    The check a test started is waited for before the patches are undone, so
    no thread outlives its test and reaches the real seam or the real home.
    """
    from tests.fixtures.fakes import refuse_release_http
    from wfc import release

    refused = refuse_release_http(monkeypatch)
    yield
    release.wait_for_update_check(UPDATE_CHECK_SETTLE_S)
    if refused:
        pytest.fail(
            "this test let wfc's update check send a request it did not fake: "
            + ", ".join(refused)
            + ". Arm tests.fixtures.fakes.fake_release_http(monkeypatch, "
            "answers) with the answers the test needs, take the "
            "quiet_update_check fixture when the test is about something "
            "else, or turn the check off ([updates] check = false).",
            pytrace=False,
        )


@pytest.fixture
def quiet_update_check(_no_unfaked_update_check_requests, monkeypatch):
    """Let a command's update check find nothing newer.

    For a test about something else that runs a command allowed to ask PyPI:
    ``wfc doctor`` (it runs the check) and ``wfc run-pipeline``, ``wfc
    register-env`` and ``wfc try`` (they start it). The registered fake
    ``default_update_check`` answers PyPI's JSON with "no release exists",
    over the suite's refusal: every other request still fails the test. The
    check keeps its answer where production's own path puts it, under the
    home every test already has to itself (``_a_home_of_its_own``).

    Asked for at the narrowest scope: ``pytestmark =
    pytest.mark.usefixtures("quiet_update_check")`` in a module about one of
    those commands, the same mark on the test when a few tests of a larger
    file run one. It is not armed for every test: a command that is not
    allowed to ask must still fail the guard above.

    Returns:
        The requests answered, in order: ``{"url", "timeout", "headers"}``
        each.
    """
    from tests.fixtures.fakes import default_update_check

    return default_update_check(monkeypatch)


# =============================================================================
# Temporary project directory
# =============================================================================

@pytest.fixture
def git_project(tmp_path):
    """A temp directory initialised as a git repo with one initial commit.

    Used by tmp_project (for registration/cache tests) and wfc_root
    (for Snakefile-generation tests) so that git operations in production
    code never hit a non-repo path.
    """
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "wfc@wfc"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "wfc"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".gitkeep").write_text("")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)
    # resolve(): pytest builds tmp_path from getpass.getuser(), whose casing can
    # disagree with the on-disk basetemp dir on Windows (case-insensitive FS).
    # project_root() resolves paths, so unresolved fixture paths break string
    # comparisons against resolver output.
    return tmp_path.resolve()


def pin_project_root(monkeypatch, project_dir: Path) -> None:
    """Point the canonical resolver at ``project_dir`` for the test's duration.

    The canvas server resolves its project through ``wfc.persistence.project_root``
    — ``WFC_PROJECT_ROOT`` validated against ``.wfc/wf-canvas.toml`` — so a
    test that serves a temp directory gives it the marker, sets the override,
    and drops the per-process cache so the next resolution sees both.

    Args:
        monkeypatch: The test's monkeypatch fixture.
        project_dir: The directory to serve as the project root.
    """
    from wfc.persistence import reset_engine

    _make_wfc_marker(project_dir)
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(project_dir))
    reset_engine()


@pytest.fixture
def wfc_root(git_project, monkeypatch):
    """Real git-repo path to pass as project_root to generate_snakefile().

    The composer's load (and run_pipeline) needs a reachable database, so we
    set up a .wfc/ marker, point WFC_PROJECT_ROOT at this tmp project and
    give it an empty SQLite database; the emitter itself reads nothing.

    cwd is pinned to the same root, as ``tmp_project`` and the fixture-method
    roots do, so anything a test does relative to the working directory
    (a generated Snakefile's preamble executed in-process makes its log
    directory at a cwd-relative path) lands in the temp project rather
    than wherever pytest was launched.
    """
    monkeypatch.chdir(git_project)
    _make_wfc_marker(git_project)
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(git_project))
    db_path = git_project / ".wfc" / "wfc.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    from wfc.persistence import reset_engine
    reset_engine()
    yield str(git_project)
    reset_engine()


@pytest.fixture
def tmp_project(git_project, monkeypatch):
    """A project ``wfc init`` would have produced, in a temp directory.

    Built by production ``init_project`` (through ``init_test_project``), so
    it carries everything a real project does — the full config including the
    ``[dvc]`` section, the database schema, ``.gitignore``, ``.dvc/`` and a
    remote named ``default`` pointing at an archive outside the tree. A test
    on this fixture can call ``register_sample`` and run a real restore.

    - already a git repo (via git_project fixture)
    - WFC_PROJECT_ROOT pinned to this dir (subprocess-safe)
    - cwd set to git_project
    - DATABASE_URL points to in-process SQLite
    - fixture method sources copied into ``methods/`` (a directory init does
      not create; the copy makes it)
    """
    monkeypatch.chdir(git_project)
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(git_project))

    db_path = git_project / ".wfc" / "wfc.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    # Drop any process engine still bound to an earlier test's database
    # before anything below writes a row: the fixture env record goes
    # through the process engine.
    from wfc.persistence import reset_engine
    reset_engine()

    init_test_project(git_project)

    # Fixture methods declare env: fixture-env; write the placeholder
    # env record so registration's container-env validation passes Docker-free.
    _write_fixture_env_record(git_project)

    # Copy lightweight fixture method sources into the tmp project.
    fixture_methods = PROJECT_ROOT / "tests" / "fixtures" / "methods"
    if fixture_methods.exists():
        shutil.copytree(fixture_methods, git_project / "methods",
                        ignore=shutil.ignore_patterns("__pycache__", "__init__.py"),
                        dirs_exist_ok=True)

    reset_engine()

    yield git_project

    reset_engine()


# =============================================================================
# Canvas API route tests
# =============================================================================

@pytest.fixture
def canvas_db(tmp_project):
    """An empty database with every table built, in a pinned temp project.

    Route tests over the canvas app seed their rows through the models into
    this engine; the app's own sessions reach the same file through the
    ``DATABASE_URL`` that ``tmp_project`` pins.

    Yields:
        The engine over the project's ``.wfc/wfc.db``.
    """
    import wfc.persistence  # noqa: F401  (registers every table on the metadata)

    engine = create_engine(f"sqlite:///{tmp_project / '.wfc' / 'wfc.db'}")
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def canvas_client(canvas_db, tmp_project, monkeypatch):
    """The route's client (:func:`tests.fixtures.routes.canvas_client`) bound over ``canvas_db``."""
    return routes.canvas_client(tmp_project, monkeypatch)


# =============================================================================
# Run-readiness pre-flight
# =============================================================================
#
# The ``run-step`` and ``register-env`` branches of ``cli_main`` — and the
# canvas run-submission gate — probe ``check_docker`` / ``check_git`` before
# doing any work, and reframe a "fail" result into the one-door not-runnable
# message.  A test that exercises POST-gate logic (argument validation, input
# wiring, output collection) therefore reports the gate's message instead of
# its own error whenever the container daemon happens to be stopped.
#
# ``ready_preflight`` (below) is the one opt-in fixture over the one fake,
# ``tests.fixtures.conftest.stub_readiness_probes``; a test that needs a
# probe at another status, or one probe left real, calls the fake itself.
#
# This is NOT a substitute for the container markers: a test that genuinely
# needs a running daemon stays ``integration`` + ``requires_docker``.


@pytest.fixture
def ready_preflight(monkeypatch):
    """Default the run-readiness pre-flight to healthy for one test.

    Opt in with ``@pytest.mark.usefixtures("ready_preflight")`` (or by
    naming the fixture) on tests that exercise post-gate logic. A test that
    drives the reject path overrides the probes itself afterwards.
    """
    stub_readiness_probes(monkeypatch)


# =============================================================================
# CLI runner
# =============================================================================

@pytest.fixture
def cli(tmp_project):
    """The in-process ``wfc`` runner, bound to ``tmp_project``.

    Returns :func:`run_cli`: each call is one invocation
    (``cli("register-sample", "--name", ...)``) and returns a
    :class:`CliResult` with ``returncode``, ``stdout`` and ``stderr``. The
    fixture exists to pin the project -- every invocation resolves
    ``tmp_project`` through the cwd and ``WFC_PROJECT_ROOT`` it set.
    """
    return run_cli


# =============================================================================
# Docker availability skip marker
# =============================================================================
#
# Container build/run tests must skip cleanly when Docker isn't reachable so CI
# on bare runners (and dev machines without a daemon) stays green.
#
# Usage:
#     pytestmark = [pytest.mark.integration, requires_docker]   # whole module
#     @requires_docker                                          # single test


@functools.lru_cache(maxsize=None)
def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            timeout=10,
        )
        return result.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


requires_docker = pytest.mark.skipif(
    not _docker_available(),
    reason="docker not reachable (required for container build/run tests)",
)

#: The Docker CLI alone, daemon up or down: a test that points the CLI at a
#: dead endpoint to drive the stopped-daemon answer needs the binary, not a
#: running daemon.
requires_docker_cli = pytest.mark.skipif(
    shutil.which("docker") is None,
    reason="docker CLI not on PATH (required to drive the daemon probe "
           "against a dead endpoint)",
)


# =============================================================================
# Host-tool skip markers: conda, pip, DVC
# =============================================================================
#
# Built like ``requires_docker``: a cached probe that never raises, evaluated
# when the using module is imported, and a ``skipif`` whose reason names the
# missing tool. A test that drives a registry fake's real boundary takes the
# guard for the tool that boundary needs, so a machine without the tool
# skips it visibly instead of failing.
#
# Usage:
#     pytestmark = requires_conda                  # whole module
#     @requires_dvc                                # single test


def _answers(argv: list[str]) -> bool:
    """Say whether a command runs and exits 0, never raising.

    Args:
        argv: The command, spelled exactly as production spells it (no
            shell), so a tool reachable only through a shell shim reads as
            absent here just as it would to the production call.

    Returns:
        ``True`` when the command ran and exited 0.
    """
    try:
        result = subprocess.run(argv, capture_output=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return False
    return result.returncode == 0


@functools.lru_cache(maxsize=None)
def _conda_available() -> bool:
    """Say whether ``conda`` answers on PATH the way the live capture calls it."""
    return shutil.which("conda") is not None and _answers(["conda", "--version"])


@functools.lru_cache(maxsize=None)
def _pip_available() -> bool:
    """Say whether ``pip`` runs under this interpreter."""
    import sys

    return _answers([sys.executable, "-m", "pip", "--version"])


@functools.lru_cache(maxsize=None)
def _dvc_available() -> bool:
    """Say whether the DVC package imports on this interpreter."""
    import importlib.util

    try:
        return importlib.util.find_spec("dvc") is not None
    except (ImportError, ValueError):
        return False


requires_conda = pytest.mark.skipif(
    not _conda_available(),
    reason="conda not reachable on PATH (required to list a real conda env)",
)

requires_conda_lock = pytest.mark.skipif(
    shutil.which("conda-lock") is None,
    reason="conda-lock not on PATH (a separate install, not a wfc "
           "dependency; required to solve a conda spec for linux-64)",
)

requires_uv = pytest.mark.skipif(
    shutil.which("uv") is None,
    reason="uv not on PATH (not a wfc dependency; required on the host to "
           "lock and export a uv project for --backend uv)",
)

requires_pip = pytest.mark.skipif(
    not _pip_available(),
    reason="pip not runnable under this interpreter (required for pip freeze)",
)

requires_dvc = pytest.mark.skipif(
    not _dvc_available(),
    reason="dvc not importable (required for DVC probe and remote tests)",
)


# =============================================================================
# Fixture-method container image
# =============================================================================
#
# Execution is container-only: every method runs inside a built container
# image. The lightweight fixture methods (transform/merge/faulty/...) need a
# real image to execute end-to-end, so ``register_fixture_methods`` references
# a session-scoped image built once from ``tests/fixtures/Dockerfile.minimal``
# (the same image the tests/integration/ suite uses). The build only fires for
# Docker-gated ``integration`` tests — the default suite deselects them via the
# ``-m "not slow and not integration"`` addopts, so no build is triggered there.

_FIXTURE_IMAGE_TAG = "local/wfc-test-minimal:latest"


@pytest.fixture(scope="session")
def fixture_container_image() -> str:
    """Build the minimal wfc image once per session; return its sha256 digest.

    Reuses ``tests/fixtures/Dockerfile.minimal`` (wfc + its runtime deps), the
    same image the ``tests/integration/`` suite builds. The digest is captured
    via ``docker image inspect`` so the env manifest can reference an immutable
    ``image@sha256:...`` ref (the shape ``wfc.contracts.validate_container_ref``
    enforces).

    Returns:
        The image digest as a bare sha256 hex string (no ``sha256:`` prefix).
    """
    dockerfile = PROJECT_ROOT / "tests" / "fixtures" / "Dockerfile.minimal"
    assert dockerfile.exists(), f"Missing fixture Dockerfile: {dockerfile}"

    build = subprocess.run(
        ["docker", "build", "-t", _FIXTURE_IMAGE_TAG,
         "-f", str(dockerfile), str(PROJECT_ROOT)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=600,
    )
    if build.returncode != 0:
        pytest.fail(
            "docker build of fixture image failed:\n"
            f"STDOUT:\n{build.stdout}\nSTDERR:\n{build.stderr}"
        )

    inspect = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", _FIXTURE_IMAGE_TAG],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    )
    if inspect.returncode != 0:
        pytest.fail(
            "docker image inspect failed:\n"
            f"STDOUT:\n{inspect.stdout}\nSTDERR:\n{inspect.stderr}"
        )

    # Tag the built image under the env-name repository so the manifest's
    # digest-pinned ref (docker://local/fixture-env@sha256:<id>) resolves at
    # `docker run` time — the same repo/tag pairing production's local-build
    # path creates (`local/<env>:_wfc-build`).
    tag = subprocess.run(
        ["docker", "tag", _FIXTURE_IMAGE_TAG, "local/fixture-env:_wfc-build"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    )
    if tag.returncode != 0:
        pytest.fail(
            "docker tag of fixture image failed:\n"
            f"STDOUT:\n{tag.stdout}\nSTDERR:\n{tag.stderr}"
        )

    image_id = inspect.stdout.strip()
    return image_id[len("sha256:"):] if image_id.startswith("sha256:") else image_id
