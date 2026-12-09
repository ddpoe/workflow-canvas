"""Subsystem tests: live capture of a conda env on a non-Linux host.

A Windows or macOS conda env cannot be installed into a linux-64 image from
its own explicit list, so live capture records what the user asked for
instead: each requested package (``conda env export --from-history``) pinned
to the version installed (``conda list --json``), the channels the installed
packages came from, and the pip set (the ``pypi``-channel packages). The host's own
capture is kept for the env's ``host/`` folder.

Everything is driven from the files under ``tests/fixtures/conda_solve/``;
conda, pip and the host platform are faked, so the Windows branch runs on
any machine.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from axiom_annotations import workflow

from tests.fixtures.fakes import (fake_conda_list_explicit,
                                  fake_conda_solve_capture, fake_pip_freeze,
                                  stub_host_conda_platform)

FIXTURES = Path(__file__).parent / "fixtures" / "conda_solve"


def _fixture(name: str) -> str:
    """Return a fixture file's text."""
    return (FIXTURES / name).read_text(encoding="utf-8")


def _installed() -> list[dict]:
    """The fixture env's ``conda list --json`` answer."""
    return json.loads(_fixture("conda-list.json"))


def _windows_env(tmp_path: Path) -> tuple[Path, Path]:
    """A conda env prefix with a python, under a project whose [conda] root is it.

    The interpreter exists in both the Windows and the POSIX layout, so the
    env resolves on any machine.

    Returns:
        ``(project_dir, env_dir)``.
    """
    conda_root = tmp_path / "conda_root"
    env_dir = conda_root / "envs" / "imaging"
    (env_dir / "conda-meta").mkdir(parents=True)
    (env_dir / "bin").mkdir()
    (env_dir / "python.exe").write_bytes(b"")
    (env_dir / "bin" / "python").write_bytes(b"")
    project_dir = tmp_path / "project"
    (project_dir / ".wfc").mkdir(parents=True)
    (project_dir / ".wfc" / "wf-canvas.toml").write_text(
        f'[conda]\nroot = "{conda_root.as_posix()}"\n', encoding="utf-8")
    return project_dir, env_dir


@workflow(
    purpose="Live capture of conda:<env> on a Windows host solves for "
            "linux-64: the source carries each requested package pinned "
            "name=<installed version> from the channels its packages came "
            "from, a pip "
            "set of only the pypi-channel packages and no host explicit list; "
            "the host's explicit list, export, pinned spec, full pip freeze "
            "and platform/conda version/capture time are kept for host/; and "
            "the conda row's source check lets the payload through"
)
def test_a_windows_live_capture_pins_requested_packages_and_keeps_the_host_record(
        tmp_path, monkeypatch):
    from wfc import layout
    from wfc.environments.backends import backend_row
    from wfc.environments.introspect import (HOST_CAPTURE_SOURCE_KEY,
                                             SOLVE_SOURCE_KEY)
    from wfc.environments.register_steps import stage_live_env_source

    project_dir, env_dir = _windows_env(tmp_path)
    win_list = _fixture("win-64-explicit-list.txt")
    # conda on Windows writes CRLF and a prefix: line; host/ keeps it as given.
    from_history = _fixture("from-history.yml").replace("\n", "\r\n")
    host_freeze = _fixture("pip-freeze.txt")
    seen: dict = {}
    stub_host_conda_platform(monkeypatch, "win-64")
    fake_conda_list_explicit(monkeypatch, win_list)
    fake_conda_solve_capture(monkeypatch, from_history=from_history,
                             list_json=_installed(), conda_version="24.11.3",
                             seen=seen)
    fake_pip_freeze(monkeypatch, host_freeze)

    source = stage_live_env_source("conda:imaging", project_dir)

    assert seen == {"from_history": env_dir.resolve(),
                    "list_json": env_dir.resolve()}
    spec = source[SOLVE_SOURCE_KEY]
    assert spec.platform == "linux-64"
    assert spec.channels == ("conda-forge", "defaults")
    assert spec.specs == ("numpy=2.4.6", "python=3.11.16",
                          "conda-forge::scipy=1.13.1")
    # The pip set: the pypi-channel package only, never the conda-managed
    # `@ file:///` lines or pip itself.
    assert source["pip_freeze_content"] == "tifffile==2024.8.30\n"
    assert "explicit_list_content" not in source

    host = source[HOST_CAPTURE_SOURCE_KEY]
    assert set(host) == {
        layout.CAPTURE_HOST_EXPLICIT_LIST_FILENAME,
        layout.CAPTURE_HOST_FROM_HISTORY_FILENAME,
        layout.CAPTURE_HOST_PINNED_SPEC_FILENAME,
        layout.CAPTURE_HOST_PIP_FREEZE_FILENAME,
        layout.CAPTURE_HOST_INFO_FILENAME,
    }
    assert host[layout.CAPTURE_HOST_EXPLICIT_LIST_FILENAME] == win_list
    assert host[layout.CAPTURE_HOST_FROM_HISTORY_FILENAME] == from_history
    assert host[layout.CAPTURE_HOST_PINNED_SPEC_FILENAME] == spec.to_yaml()
    assert host[layout.CAPTURE_HOST_PIP_FREEZE_FILENAME] == host_freeze
    info = json.loads(host[layout.CAPTURE_HOST_INFO_FILENAME])
    assert (info["platform"], info["conda_version"]) == ("win-64", "24.11.3")
    assert datetime.fromisoformat(info["captured_at"]).tzinfo is not None

    # The tag routes the build past the linux-64 explicit-list refusal.
    backend_row("conda").validate_source(source, "imaging")


def test_the_pinned_spec_pins_each_requested_package_to_its_installed_version():
    """The spec keeps the export's channels and order when the packages came
    from them, and any ``channel::`` prefix, and replaces each request's
    constraint with ``=<installed version>`` (no build string)."""
    from wfc.environments.introspect import pinned_spec

    spec = pinned_spec(_fixture("from-history.yml").replace("\n", "\r\n"),
                       _installed())

    assert spec.to_yaml() == (
        "channels:\n"
        "  - conda-forge\n"
        "  - defaults\n"
        "dependencies:\n"
        "  - numpy=2.4.6\n"
        "  - python=3.11.16\n"
        "  - conda-forge::scipy=1.13.1\n"
    )


@workflow(
    purpose="Live capture of a Windows conda env made from conda-forge with "
            "--override-channels, whose history lists only the configured "
            "defaults channel, solves from conda-forge: the spec's channels "
            "are the ones the installed packages came from, and each request "
            "is pinned to conda-forge"
)
def test_a_capture_whose_packages_came_from_conda_forge_solves_them_there(
        tmp_path, monkeypatch):
    from wfc.environments.introspect import SOLVE_SOURCE_KEY
    from wfc.environments.register_steps import stage_live_env_source

    project_dir, _ = _windows_env(tmp_path)
    stub_host_conda_platform(monkeypatch, "win-64")
    fake_conda_list_explicit(monkeypatch, _fixture("win-64-explicit-list.txt"))
    fake_conda_solve_capture(
        monkeypatch,
        from_history=_fixture("conda-forge-only/from-history.yml")
        .replace("\n", "\r\n"),
        list_json=json.loads(_fixture("conda-forge-only/conda-list.json")))
    fake_pip_freeze(monkeypatch, "")

    spec = stage_live_env_source("conda:imaging", project_dir)[SOLVE_SOURCE_KEY]

    assert spec.channels == ("conda-forge",)
    assert spec.specs == ("conda-forge::python=3.12.16",
                          "conda-forge::pyfiglet=1.0.4")


@pytest.mark.parametrize(("listed", "channels", "specs"), [
    (["defaults"], ("defaults", "conda-forge"),
     ("numpy=2.4.6", "conda-forge::scipy=1.13.1")),
    # A history channel given as a URL is the channel of the packages whose
    # base_url it is.
    (["https://conda.anaconda.org/conda-forge", "defaults"],
     ("https://conda.anaconda.org/conda-forge", "defaults"),
     ("numpy=2.4.6", "https://conda.anaconda.org/conda-forge::scipy=1.13.1")),
    # A history channel that ends a package's base_url is that package's.
    (["pkgs/main"], ("pkgs/main", "conda-forge"),
     ("pkgs/main::numpy=2.4.6", "conda-forge::scipy=1.13.1")),
])
def test_each_requested_package_is_pinned_to_the_channel_it_was_installed_from(
        listed, channels, specs):
    """In an env mixing channels, a request installed from a channel the
    history does not list is pinned to that channel and the channel is
    added after the history's; a request from Anaconda's own channels is
    solved from ``defaults``. A history channel named by URL or by the end
    of a package's ``base_url`` is that package's channel."""
    from wfc.environments.introspect import pinned_spec

    from_history = ("channels:\n" + "".join(f"  - {c}\n" for c in listed)
                    + "dependencies:\n  - numpy\n  - scipy\n")
    installed = [p for p in _installed() if p["name"] in {"numpy", "scipy"}]

    spec = pinned_spec(from_history, installed)

    assert spec.channels == channels
    assert spec.specs == specs


@pytest.mark.parametrize("local_channel", [
    {"channel": "local",
     "base_url": "file:///C:/Users/someone/anaconda3/conda-bld"},
    {"channel": "file:///C:/Users/someone/builds",
     "base_url": "file:///C:/Users/someone/builds"},
    {"channel": "<unknown>"},
])
def test_a_package_from_a_local_build_is_solved_from_the_other_channels(
        local_channel):
    """A package installed from a local build or tarball (``local``,
    ``<unknown>`` or a ``file:`` channel) comes from a channel the linux
    image cannot reach: the channel is left out of the solve, and a request
    from it is pinned with no ``channel::`` prefix."""
    from wfc.environments.introspect import pinned_spec

    from_history = _fixture("conda-forge-only/from-history.yml").replace(
        "  - pyfiglet\n", "  - pyfiglet\n  - mytool\n")
    installed = json.loads(_fixture("conda-forge-only/conda-list.json")) + [
        {**local_channel, "name": name, "version": version,
         "build_string": "0", "platform": "win-64"}
        for name, version in [("libmytool", "0.3"), ("mytool", "1.0")]]

    spec = pinned_spec(from_history, installed)

    assert spec.channels == ("conda-forge",)
    assert spec.specs == ("conda-forge::python=3.12.16",
                          "conda-forge::pyfiglet=1.0.4", "mytool=1.0")


# A clone's history: conda wrote every package of the source env as a request
# for that exact build from the platform's own channel folder.
CLONE_FROM_HISTORY = (
    "name: imaging-copy\n"
    "channels:\n"
    "  - defaults\n"
    "dependencies:\n"
    "  - defaults/win-64::numpy==2.4.6=py311h9606935_0\n"
    "  - defaults/win-64::python==3.11.16=hb00fc5c_0\n"
    "  - conda-forge/win-64::scipy==1.13.1=py311hd4686c6_0\n"
    "  - defaults/noarch::pip==26.2.1=pyhc872135_0\n"
    "prefix: C:\\Users\\someone\\anaconda3\\envs\\imaging-copy\n"
)
CLONE_HISTORY_FILE = (
    "==> 2026-10-02 11:20:31 <==\n"
    "# cmd: C:\\Users\\someone\\anaconda3\\Scripts\\conda-script.py create "
    "-n imaging-copy --clone imaging-src\n"
    "# conda version: 24.11.3\n"
    "+defaults/win-64::numpy-2.4.6-py311h9606935_0\n"
    "# update specs: ['defaults/win-64::numpy==2.4.6=py311h9606935_0']\n"
)


def _fake_windows_capture(monkeypatch, from_history: str,
                          seen: dict | None = None) -> None:
    """Fake a Windows host's conda and pip answers for the fixture env."""
    stub_host_conda_platform(monkeypatch, "win-64")
    fake_conda_list_explicit(monkeypatch, _fixture("win-64-explicit-list.txt"))
    fake_conda_solve_capture(monkeypatch, from_history=from_history,
                             list_json=_installed(), seen=seen)
    fake_pip_freeze(monkeypatch, _fixture("pip-freeze.txt"))


@workflow(
    purpose="Live capture of a Windows conda env whose history requests a "
            "package from a channel written with a platform suffix "
            "(conda-forge/win-64::scipy) solves it from the channel itself: "
            "the pinned spec names conda-forge::scipy, and the host's export "
            "is kept as conda wrote it"
)
def test_a_request_from_a_channel_with_a_platform_suffix_is_solved_from_the_channel(
        tmp_path, monkeypatch):
    from wfc import layout
    from wfc.environments.introspect import (HOST_CAPTURE_SOURCE_KEY,
                                             SOLVE_SOURCE_KEY)
    from wfc.environments.register_steps import stage_live_env_source

    project_dir, _ = _windows_env(tmp_path)
    from_history = _fixture("from-history.yml").replace(
        "conda-forge::scipy>=1.10", "conda-forge/win-64::scipy>=1.10")
    assert "conda-forge/win-64::scipy" in from_history
    _fake_windows_capture(monkeypatch, from_history)

    source = stage_live_env_source("conda:imaging", project_dir)

    spec = source[SOLVE_SOURCE_KEY]
    assert spec.channels == ("conda-forge", "defaults")
    assert spec.specs == ("numpy=2.4.6", "python=3.11.16",
                          "conda-forge::scipy=1.13.1")
    host = source[HOST_CAPTURE_SOURCE_KEY]
    assert host[layout.CAPTURE_HOST_FROM_HISTORY_FILENAME] == from_history
    assert "win-64" not in host[layout.CAPTURE_HOST_PINNED_SPEC_FILENAME]


@pytest.mark.parametrize(("request_channel", "spec_channel"), [
    ("defaults/win-64", "defaults"),
    ("conda-forge/osx-arm64", "conda-forge"),
    ("conda-forge/noarch", "conda-forge"),
    ("https://conda.anaconda.org/conda-forge/win-64",
     "https://conda.anaconda.org/conda-forge"),
    # A path segment that is not a conda platform belongs to the channel.
    ("https://example.org/lab/tools", "https://example.org/lab/tools"),
    ("pkgs/main", "pkgs/main"),
])
def test_only_a_trailing_conda_platform_comes_off_a_requests_channel(
        request_channel, spec_channel):
    """The suffix dropped is a conda platform folder, never any other path
    segment, so a channel URL keeps its path."""
    from wfc.environments.introspect import pinned_spec

    from_history = ("channels:\n  - defaults\ndependencies:\n"
                    f"  - {request_channel}::scipy\n  - numpy\n")
    installed = [p for p in _installed() if p["name"] in {"numpy", "scipy"}]

    spec = pinned_spec(from_history, installed)

    assert spec.specs[0] == f"{spec_channel}::scipy=1.13.1"


@workflow(
    purpose="register-env of a cloned conda env on a Windows host is refused "
            "during the capture, before any image build: the error names the "
            "env it was cloned from (read from the `# cmd:` line of the env's "
            "conda-meta/history), says to register that env or re-create the "
            "copy from its requested packages, ends with the log's path, is "
            "kept in the log, and nothing is recorded"
)
def test_a_cloned_env_is_refused_before_any_build_naming_its_source(
        tmp_project, monkeypatch, capsys, tmp_path_factory):
    from tests.fixtures.fakes import (canned_process, fake_subprocess_run,
                                      real_subprocess_run, stub_docker_build)
    from wfc import layout
    from wfc.environments import verbs

    conda_root = tmp_path_factory.mktemp("host") / "conda"
    meta = conda_root / "envs" / "imaging-copy" / "conda-meta"
    meta.mkdir(parents=True)
    (meta / "history").write_text(CLONE_HISTORY_FILE, encoding="utf-8")

    def host(cmd, *args, **kwargs):
        if cmd[:3] == ["conda", "info", "--base"]:
            return canned_process(stdout=f"{conda_root}\n")(cmd)
        if cmd[0] in ("conda", "docker"):
            raise AssertionError(f"unexpected call {cmd}")
        return real_subprocess_run(cmd, *args, **kwargs)

    fake_subprocess_run(monkeypatch, host)
    seen: dict = {}
    _fake_windows_capture(monkeypatch, CLONE_FROM_HISTORY, seen)
    builds: list = []
    stub_docker_build(monkeypatch, lambda *a, **k: builds.append(a))

    rc = verbs.register_env("copy", spec="conda:imaging-copy",
                            docker_gate=lambda: None)

    err = capsys.readouterr().err
    assert rc == 1
    assert builds == []
    assert ("ERROR: conda env imaging-copy was cloned from imaging-src. A "
            "clone's history asks for every package as a win-64 build, so it "
            "cannot be solved for Linux. Register imaging-src instead, or "
            "create the copy from its requested packages pinned to their "
            "versions.") in err
    (log,) = sorted(layout.register_env_log_dir(tmp_project).glob("copy-*.log"))
    assert err.rstrip().splitlines()[-1] == f"Log: {log}"
    assert "was cloned from imaging-src" in log.read_text(encoding="utf-8")
    assert "docker " not in err
    # Refused on the history alone: the installed packages were never listed.
    assert "list_json" not in seen
    manifest = layout.env_manifest_path(tmp_project)
    assert not manifest.exists() or "copy" not in json.loads(
        manifest.read_text(encoding="utf-8")).get("envs", {})
    assert not layout.env_captures_dir(tmp_project, "copy").exists()


@workflow(
    purpose="Live capture of a Windows conda env whose history has no "
            "`# cmd:` line naming a clone, but whose every request names a "
            "platform's channel folder and an exact build, is refused as "
            "looking cloned, with the same remedy; an env whose history was "
            "written by an older conda (no `# cmd:` lines) and whose requests "
            "are ordinary is captured"
)
def test_an_env_whose_every_request_is_an_exact_platform_build_is_refused_as_cloned(
        tmp_path, monkeypatch):
    from wfc.environments.introspect import SOLVE_SOURCE_KEY
    from wfc.environments.register_steps import stage_live_env_source

    project_dir, env_dir = _windows_env(tmp_path)
    # An older conda's history: the transactions, no `# cmd:` lines at all.
    (env_dir / "conda-meta" / "history").write_text(
        "==> 2019-03-02 11:20:31 <==\n"
        "+defaults/win-64::numpy-2.4.6-py311h9606935_0\n", encoding="utf-8")
    _fake_windows_capture(monkeypatch, CLONE_FROM_HISTORY)

    with pytest.raises(ValueError) as refused:
        stage_live_env_source("conda:imaging", project_dir)

    assert str(refused.value) == (
        "conda env imaging looks cloned: its history asks for every package "
        "as a win-64 build, so it cannot be solved for Linux. Register the "
        "env it was copied from instead, or create the copy from its "
        "requested packages pinned to their versions.")

    _fake_windows_capture(monkeypatch, _fixture("from-history.yml"))
    source = stage_live_env_source("conda:imaging", project_dir)
    assert source[SOLVE_SOURCE_KEY].specs[0] == "numpy=2.4.6"


def test_a_cloned_env_on_linux_registers_from_its_own_list(tmp_path, monkeypatch):
    """On linux-64 the env's own explicit list builds the image, so a clone
    is captured as any env is: its history is not asked for."""
    from wfc.environments.register_steps import stage_live_env_source

    project_dir, env_dir = _windows_env(tmp_path)
    (env_dir / "conda-meta" / "history").write_text(CLONE_HISTORY_FILE,
                                                    encoding="utf-8")
    linux_list = ("@EXPLICIT\nhttps://conda.anaconda.org/conda-forge/linux-64/"
                  "python-3.11.0-h.conda#0a\n")
    seen: dict = {}
    stub_host_conda_platform(monkeypatch, "linux-64")
    fake_conda_list_explicit(monkeypatch, linux_list)
    fake_conda_solve_capture(monkeypatch, from_history=CLONE_FROM_HISTORY,
                             list_json=_installed(), seen=seen)
    fake_pip_freeze(monkeypatch, "")

    source = stage_live_env_source("conda:imaging", project_dir)

    assert source["explicit_list_content"] == linux_list
    assert seen == {}


@pytest.mark.parametrize(("history", "source"), [
    (CLONE_HISTORY_FILE, "imaging-src"),
    ("# cmd: /opt/conda/bin/conda create --name copy --clone=base-env\n",
     "base-env"),
    ("# cmd: conda create -n copy --clone 'imaging-src'\n", "imaging-src"),
    # A prefix path with spaces is read whole: quoted, or as conda writes
    # its argv (joined by spaces, unquoted) up to the next option.
    ('# cmd: conda create --clone "C:\\Users\\Doe Jane\\my -envs\\src" -n copy\n',
     "C:\\Users\\Doe Jane\\my -envs\\src"),
    ("# cmd: conda create --clone C:\\Users\\Doe Jane\\envs\\src -n copy\n",
     "C:\\Users\\Doe Jane\\envs\\src"),
    ("# cmd: conda create -p /tmp/copy --clone /home/doe jane/envs/src\n",
     "/home/doe jane/envs/src"),
    # A later command does not hide the clone.
    (CLONE_HISTORY_FILE + "==> 2026-10-03 09:00:00 <==\n"
     "# cmd: C:\\conda\\Scripts\\conda-script.py install -n imaging-copy tqdm\n",
     "imaging-src"),
    ("# cmd: conda create -n imaging python=3.11\n", None),
    ("+defaults/win-64::numpy-2.4.6-py311h9606935_0\n", None),
], ids=["clone", "clone-equals", "clone-quoted", "clone-quoted-spaced-path",
        "clone-spaced-path-then-option", "clone-spaced-path-at-end",
        "clone-then-install", "not-a-clone", "no-cmd-lines"])
def test_the_clone_source_is_read_from_the_historys_cmd_line(
        tmp_path, history, source):
    """``--clone <env>`` on a ``# cmd:`` line names the source; a history
    with no such line (or no ``# cmd:`` lines, as an older conda writes)
    names none, and so does an env with no history file."""
    from wfc.environments.introspect import clone_source

    assert clone_source(tmp_path) is None
    (tmp_path / "conda-meta").mkdir()
    (tmp_path / "conda-meta" / "history").write_text(history, encoding="utf-8")

    assert clone_source(tmp_path) == source


def test_a_clone_of_a_path_with_spaces_is_refused_naming_the_whole_path(tmp_path):
    """The refusal names the source twice (what it was cloned from, what to
    register instead); a prefix path with a space is named whole in both."""
    from wfc.environments.introspect import clone_refusal

    spaced = "C:\\Users\\Doe Jane\\envs\\imaging-src"
    (tmp_path / "conda-meta").mkdir()
    (tmp_path / "conda-meta" / "history").write_text(
        f'# cmd: C:\\conda\\Scripts\\conda-script.py create -n imaging-copy '
        f'--clone "{spaced}"\n', encoding="utf-8")

    refusal = clone_refusal(env_name="imaging-copy", env_path=tmp_path,
                            from_history=CLONE_FROM_HISTORY, platform="win-64")

    assert refusal is not None
    assert f"was cloned from {spaced}. " in refusal
    assert f"Register {spaced} instead, " in refusal


def test_a_requested_package_that_is_not_installed_is_refused_by_name():
    """A request the env no longer holds cannot be pinned; the error names it."""
    from wfc.environments.introspect import pinned_spec

    installed = [p for p in _installed() if p["name"] != "scipy"]

    with pytest.raises(ValueError, match=r"conda-forge::scipy>=1\.10"):
        pinned_spec(_fixture("from-history.yml"), installed)


def test_the_pip_set_is_only_the_pypi_channel_packages_pinned():
    """``conda list --json``'s pypi entries become ``name==version`` lines."""
    from wfc.environments.introspect import pypi_pip_set

    installed = _installed() + [{
        "base_url": "https://pypi.org/", "build_number": 0,
        "build_string": "pypi_0", "channel": "pypi",
        "dist_name": "aicsimageio-4.14.0-pypi_0", "name": "aicsimageio",
        "platform": "pypi", "version": "4.14.0",
    }]

    assert pypi_pip_set(installed) == ("aicsimageio==4.14.0\n"
                                       "tifffile==2024.8.30\n")
    assert pypi_pip_set([p for p in installed if p["channel"] != "pypi"]) == ""


def test_a_conda_call_that_hangs_is_refused_naming_the_command(monkeypatch):
    """Each conda call of a solve capture runs under a timeout; on expiry it
    raises naming the command (register-env reports it as a refusal)."""
    import subprocess

    from tests.fixtures.fakes import fake_subprocess_run
    from wfc.environments.introspect import conda_version

    def hang(cmd, *args, **kwargs):
        assert kwargs.get("timeout"), f"{cmd!r} ran with no timeout and would hang"
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    fake_subprocess_run(monkeypatch, hang, only="conda")

    with pytest.raises(RuntimeError, match=r"`conda --version` did not finish"):
        conda_version()
