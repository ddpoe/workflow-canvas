"""A uv project as an env source: the export and the refusals before Docker.

The capture and the refusals. The projects come from
``tests.fixtures.uv_projects`` (a real uv lock; each case adds one package
to it). No uv is needed: ``shutil.which`` and the ``uv export`` subprocess
are faked at their boundary.
"""

from __future__ import annotations

import subprocess
import sys

import pytest
from axiom_annotations import workflow

from tests.fixtures.fakes import (fake_subprocess_run, refusing_process,
                                  stub_binary_lookup)
from tests.fixtures.uv_projects import (EXPORTED, UV_ON_PATH, lock_with,
                                        recording_export, uv_project)
from wfc.environments import uv, verbs

pytestmark = pytest.mark.usefixtures("quiet_update_check")

LOCAL = {
    "editable": '[[package]]\nname = "mylib"\nversion = "0.1.0"\n'
                'source = { editable = "../mylib" }\n',
    "directory": '[[package]]\nname = "mylib"\nversion = "0.1.0"\n'
                 'source = { directory = "../mylib" }\n',
    "path": '[[package]]\nname = "mylib"\nversion = "0.1.0"\n'
            'source = { path = "../mylib-0.1.0.tar.gz" }\n',
}
GIT = ('[[package]]\nname = "gitpkg"\nversion = "1.0.0"\n'
       'source = { git = "https://github.com/example/gitpkg?rev=main'
       '#0123456789abcdef0123456789abcdef01234567" }\n')
URL_NO_HASH = ('[[package]]\nname = "urlpkg"\nversion = "1.0.0"\n'
               'source = { url = "https://example.com/urlpkg-1.0.0.tar.gz" }\n'
               'sdist = { url = "https://example.com/urlpkg-1.0.0.tar.gz" }\n')
NO_LINUX_WHEEL = (
    '[[package]]\nname = "maconly"\nversion = "2.0"\n'
    'source = { registry = "https://pypi.org/simple" }\n'
    'wheels = [\n'
    '    { url = "https://files.example/maconly-2.0-cp312-cp312-macosx_11_0_arm64.whl", '
    'hash = "sha256:aa", size = 1 },\n'
    '    { url = "https://files.example/maconly-2.0-cp312-cp312-musllinux_1_1_x86_64.whl", '
    'hash = "sha256:bb", size = 1 },\n'
    ']\n')
SDIST_ONLY = ('[[package]]\nname = "sdistonly"\nversion = "1.0"\n'
              'source = { registry = "https://pypi.org/simple" }\n'
              'sdist = { url = "https://files.example/sdistonly-1.0.tar.gz", '
              'hash = "sha256:cc", size = 1 }\n')
ABI3_WHEEL = (
    '[[package]]\nname = "abi3pkg"\nversion = "1.0"\n'
    'source = { registry = "https://pypi.org/simple" }\n'
    'wheels = [\n'
    '    { url = "https://files.example/abi3pkg-1.0-cp38-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl", '
    'hash = "sha256:dd", size = 1 },\n'
    ']\n')


@workflow(purpose="A uv project's capture runs `uv export --frozen --no-dev "
                  "--no-default-groups` in the project with each --group and "
                  "--extra; its stdout is the staged requirements and the "
                  "groups, extras and Python minor go into the source payload")
def test_the_export_carries_no_dev_the_groups_and_the_extras(tmp_path, monkeypatch):
    project = uv_project(tmp_path, lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    calls: list = []
    fake_subprocess_run(monkeypatch, recording_export(calls), only="uv")

    capture = uv.capture_project(project / "uv.lock", groups=["docs"],
                                 extras=["plot"])

    assert calls == [{
        "argv": ["uv", "export", "--frozen", "--format", "requirements-txt",
                 "--no-emit-project", "--no-emit-workspace", "--no-dev",
                 "--no-default-groups", "--group", "docs", "--extra", "plot"],
        "cwd": project,
    }]
    assert capture.source == {
        uv.REQUIREMENTS_SOURCE_KEY: EXPORTED,
        "pip_freeze_content": "",
        uv.PYTHON_MINOR_SOURCE_KEY: "3.12",
        uv.GROUPS_SOURCE_KEY: ["docs"],
        uv.EXTRAS_SOURCE_KEY: ["plot"],
    }
    assert capture.warnings == ()

    # The project directory names the same project as its uv.lock.
    assert uv.capture_project(project, groups=["docs"],
                              extras=["plot"]).source == capture.source
    assert calls[1]["cwd"] == project


_REFUSALS = [
    pytest.param({"uv": None}, lock_with(), "3.12\n",
                 ["uv is not on PATH"], id="uv-not-on-path"),
    pytest.param({}, lock_with(), None,
                 [".python-version", "uv python pin 3.X"], id="no-python-version"),
    pytest.param({}, lock_with(), "3.9\n",
                 ["Python 3.9", "3.10, 3.11, 3.12, 3.13", "uv python pin"],
                 id="python-3.9"),
    pytest.param({}, lock_with(), "pypy3.10\n",
                 ["pypy3.10", "CPython 3.10-3.13", "uv python pin"], id="pypy"),
    pytest.param({}, lock_with(), "3.13t\n",
                 ["3.13t", "CPython 3.10-3.13", "uv python pin"],
                 id="free-threaded"),
    pytest.param({}, lock_with(), "cpython-3.13.0+freethreaded-linux-x86_64-gnu\n",
                 ["freethreaded", "CPython 3.10-3.13"], id="free-threaded-long"),
    pytest.param({}, lock_with(), {".python-version": "a directory"},
                 ["cannot read", ".python-version"], id="python-version-unreadable"),
    pytest.param({}, lock_with(), {"uv.lock": "a directory"},
                 ["cannot read", "uv.lock"], id="lock-unreadable"),
    pytest.param({}, lock_with(LOCAL["editable"], name="mylib"), "3.12\n",
                 ["mylib 0.1.0", "local editable", "../mylib"], id="editable"),
    pytest.param({}, lock_with(LOCAL["directory"], name="mylib"), "3.12\n",
                 ["mylib 0.1.0", "local directory"], id="directory"),
    pytest.param({}, lock_with(LOCAL["path"], name="mylib"), "3.12\n",
                 ["mylib 0.1.0", "local path"], id="path"),
    pytest.param({}, lock_with(GIT, name="gitpkg"), "3.12\n",
                 ["gitpkg 1.0.0", "no hash", "--require-hashes"], id="git"),
    pytest.param({}, lock_with(URL_NO_HASH, name="urlpkg"), "3.12\n",
                 ["urlpkg 1.0.0", "no hash"], id="url-without-hash"),
    pytest.param({}, lock_with(NO_LINUX_WHEEL, name="maconly"), "3.12\n",
                 ["maconly 2.0", "no wheel for Linux x86_64 with CPython 3.12",
                  "no sdist"], id="no-linux-wheel-no-sdist"),
]


@pytest.mark.parametrize("pin", ["3.12", "cp3.12", "cpython3.12", "cpython@3.12",
                                 "cpython-3.12"])
def test_python_minor_reads_uv_cpython_shorthands_as_cpython(tmp_path, pin):
    """uv's CPython spellings of a pin (``cp3.12``, ``cpython3.12``,
    ``cpython@3.12``) are read as CPython 3.12."""
    (tmp_path / uv.PYTHON_VERSION_FILENAME).write_text(pin + "\n", encoding="utf-8")

    assert uv.python_minor(tmp_path) == "3.12"


@pytest.mark.parametrize("pin", ["pypy3.10", "graalpy3.11", "pp3.10"])
def test_python_minor_still_refuses_other_implementations(tmp_path, pin):
    """A pin naming any implementation other than CPython is refused."""
    (tmp_path / uv.PYTHON_VERSION_FILENAME).write_text(pin + "\n", encoding="utf-8")

    with pytest.raises(uv.UvRefusal, match="CPython 3.10-3.13"):
        uv.python_minor(tmp_path)


@workflow(purpose="register-env --backend uv refuses before any Docker work and "
                  "before uv export: uv not on PATH, no .python-version (naming "
                  "`uv python pin 3.X`), a minor outside 3.10-3.13, a local, "
                  "editable or directory source, a hashless git or URL source, "
                  "and a package with no Linux wheel and no sdist, each named")
@pytest.mark.parametrize("binaries,lock,python_version,expected", _REFUSALS)
def test_a_uv_project_is_refused_before_docker(tmp_project, tmp_path, monkeypatch,
                                               capsys, binaries, lock,
                                               python_version, expected):
    project = uv_project(tmp_path / "src", lock, python_version)
    stub_binary_lookup(monkeypatch, **{"uv": UV_ON_PATH, **binaries})
    fake_subprocess_run(monkeypatch, refusing_process("uv export ran"), only="uv")
    asked: list = []

    rc = verbs.register_env("uvenv", backend="uv", from_path=str(project),
                            docker_gate=lambda: asked.append(1),
                            groups=["docs"], extras=["plot"])

    err = capsys.readouterr().err
    assert rc == 1
    for text in expected:
        assert text in err, err
    assert asked == [], "Docker was asked before the refusal"
    assert "uvenv" not in (tmp_project / ".wfc" / "envs.json").read_text(
        encoding="utf-8")


@workflow(purpose="An sdist-only package (no Linux wheel) is a warning printed "
                  "before Docker is asked, naming it and the missing compiler; "
                  "staging goes on")
def test_an_sdist_only_package_warns_before_docker(tmp_project, tmp_path,
                                                   monkeypatch, capsys):
    project = uv_project(tmp_path / "src", lock_with(SDIST_ONLY, name="sdistonly"))
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    calls: list = []
    fake_subprocess_run(monkeypatch, recording_export(calls), only="uv")

    rc = verbs.register_env("uvenv", backend="uv", from_path=str(project),
                            docker_gate=lambda: "Docker is not running")

    err = capsys.readouterr().err
    assert rc == 1
    warning, _, rest = err.partition("Docker is not running")
    assert "WARNING: sdistonly 1.0 has no wheel for Linux x86_64" in warning
    assert "no compiler" in warning
    assert len(calls) == 1, "the export ran before the Docker gate"


@workflow(purpose="The CLI refuses --group (or --extra) without --backend uv")
def test_group_without_backend_uv_is_refused(tmp_project, monkeypatch, capsys):
    from wfc.cli import cli_main

    fake_subprocess_run(monkeypatch, refusing_process("nothing runs"), only="docker")
    rc = cli_main(["register-env", "pixienv", "--from", "pixi.lock",
                   "--backend", "pixi", "--group", "docs"])

    err = capsys.readouterr().err
    assert rc == 1
    assert "--group and --extra" in err
    assert "--backend uv" in err


def test_extra_goes_through_the_cli_to_the_export_with_backend_uv_only(
        tmp_project, tmp_path, monkeypatch, capsys):
    """`--extra` is refused without --backend uv and reaches `uv export` with it."""
    from wfc.cli import cli_main

    fake_subprocess_run(monkeypatch, refusing_process("nothing runs"), only="docker")
    assert cli_main(["register-env", "pixienv", "--from", "pixi.lock",
                     "--backend", "pixi", "--extra", "plot"]) == 1
    assert "--group and --extra" in capsys.readouterr().err

    project = uv_project(tmp_path / "src", lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    calls: list = []
    fake_subprocess_run(monkeypatch, recording_export(calls), only="uv")
    rc = cli_main(["register-env", "uvenv", "--backend", "uv", "--from",
                   str(project), "--extra", "plot", "--dry-run"])

    assert rc == 0, capsys.readouterr().err
    assert len(calls) == 1
    assert calls[0]["argv"][-2:] == ["--extra", "plot"]


@workflow(purpose="register-env --backend uv --group dev is refused before any "
                  "Docker work or uv export, naming --no-dev, which drops the "
                  "dev group even when it is named")
def test_group_dev_is_refused_naming_no_dev(tmp_project, tmp_path, monkeypatch,
                                            capsys):
    project = uv_project(tmp_path / "src", lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    fake_subprocess_run(monkeypatch, refusing_process("uv export ran"), only="uv")
    asked: list = []

    rc = verbs.register_env("uvenv", backend="uv", from_path=str(project),
                            docker_gate=lambda: asked.append(1),
                            groups=["docs", "dev"])

    err = capsys.readouterr().err
    assert rc == 1
    assert "--group dev" in err and "--no-dev" in err, err
    assert asked == []


@workflow(purpose="A uv project whose pyproject.toml makes groups other than dev "
                  "default is warned before Docker, naming each such group and "
                  "--group <name>; the image installs only the named groups, so "
                  "image.json records none and the lock walk skips a default "
                  "group's packages")
def test_default_groups_other_than_dev_are_warned_and_not_installed(
        tmp_project, tmp_path, monkeypatch, capsys):
    from tests.fixtures.fakes import (stub_docker_build, stub_docker_image_content,
                                      stub_docker_image_inspect)
    from wfc import layout
    from wfc.environments import manifest
    from wfc.environments.captures import ImageInfo

    # A package with no Linux wheel, reached only from the docs group: the
    # image does not install docs, so the guard must not refuse it.
    project = uv_project(tmp_path / "src",
                          lock_with(NO_LINUX_WHEEL, name="maconly", where="docs"))
    with (project / "pyproject.toml").open("a", encoding="utf-8") as fh:
        fh.write('\n[tool.uv]\ndefault-groups = ["dev", "docs"]\n')
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    calls: list = []
    fake_subprocess_run(monkeypatch, recording_export(calls), only="uv")
    stub_docker_build(monkeypatch, lambda path, tag, **kwargs: None)
    stub_docker_image_inspect(monkeypatch, "sha256:" + "c" * 64)
    stub_docker_image_content(monkeypatch)

    def gate():
        print("DOCKER ASKED", file=sys.stderr)
        return None

    rc = verbs.register_env("uvenv", backend="uv", from_path=str(project),
                            docker_gate=gate)

    err = capsys.readouterr().err
    assert rc == 0, err
    before_docker = err.partition("DOCKER ASKED")[0]
    assert "'docs'" in before_docker and "--group docs" in before_docker, err
    assert "'dev'" not in before_docker
    assert "--no-default-groups" in calls[0]["argv"]
    record = manifest.get("uvenv", tmp_project)
    capture = layout.env_capture_dir(tmp_project, "uvenv", record.env_fingerprint)
    info = ImageInfo.from_json(
        (capture / layout.CAPTURE_IMAGE_FILENAME).read_text(encoding="utf-8"))
    assert info.groups == ()


# ---- Tier 1: the lock walk evaluates one target --------------------------------

def test_the_lock_walk_follows_markers_groups_and_extras_for_one_target():
    """Only edges that hold on Linux x86_64 CPython 3.X, in the chosen groups
    and extras, reach the guard; an abi3 manylinux wheel installs."""
    # A darwin-only package with no Linux wheel is never installed.
    assert uv.check_lock(lock_with(NO_LINUX_WHEEL, name="maconly",
                                    marker="sys_platform == 'darwin'"), "3.12") == ()
    # --no-dev: a git package in the dev group is not installed.
    assert uv.check_lock(lock_with(GIT, name="gitpkg", where="dev"), "3.12") == ()
    # A group or an extra is walked only when chosen.
    in_docs = lock_with(GIT, name="gitpkg", where="docs")
    assert uv.check_lock(in_docs, "3.12") == ()
    with pytest.raises(uv.UvRefusal, match="gitpkg"):
        uv.check_lock(in_docs, "3.12", groups=["docs"])
    in_plot = lock_with(GIT, name="gitpkg", where="plot")
    assert uv.check_lock(in_plot, "3.12") == ()
    with pytest.raises(uv.UvRefusal, match="gitpkg"):
        uv.check_lock(in_plot, "3.12", extras=["plot"])
    # An abi3 wheel for an older CPython installs on 3.12.
    assert uv.check_lock(lock_with(ABI3_WHEEL, name="abi3pkg"), "3.12") == ()
    # markupsafe 2.1.5 ships cp312 wheels only: on 3.13 it is sdist-only.
    warnings = uv.check_lock(lock_with(), "3.13")
    assert len(warnings) == 1 and warnings[0].startswith("markupsafe 2.1.5")


def _hanging_process(cmd, *args, **kwargs):
    """A process that never ends: it stops only at the caller's timeout."""
    assert kwargs.get("timeout"), f"{cmd!r} ran with no timeout and would hang"
    raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])


def test_a_uv_export_that_hangs_is_refused_naming_the_command(tmp_project, tmp_path,
                                                             monkeypatch, capsys):
    """`uv export` runs under a timeout; on expiry register-env refuses,
    naming the command, before Docker is asked."""
    project = uv_project(tmp_path / "src", lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    fake_subprocess_run(monkeypatch, _hanging_process, only="uv")
    asked: list = []

    rc = verbs.register_env("uvenv", backend="uv", from_path=str(project),
                            docker_gate=lambda: asked.append(1))

    err = capsys.readouterr().err
    assert rc == 1
    assert "uv export --frozen" in err and "did not finish" in err, err
    assert asked == []


def test_an_export_line_without_a_hash_is_refused(tmp_path, monkeypatch):
    """A requirement the export emits with no hash (here a git source) is refused.

    The image installs with --require-hashes, so such a line would fail the
    build; the refusal names it before any Docker work.
    """
    project = uv_project(tmp_path, lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    exported = EXPORTED + "gitpkg @ git+https://github.com/example/gitpkg@0123\n"
    fake_subprocess_run(monkeypatch, recording_export([], exported), only="uv")

    with pytest.raises(uv.UvRefusal, match="gitpkg"):
        uv.capture_project(project)


@workflow(purpose="register-env --backend uv builds on the pinned base of the "
                  "project's Python minor and records the venv interpreter; "
                  "the captures folder holds requirements.txt as packages.lock "
                  "and image.json the groups, extras and minor; the Registry's "
                  "package view lists only the lines whose markers hold for "
                  "that minor on Linux")
def test_a_uv_env_records_requirements_groups_extras_and_the_venv_interpreter(
        tmp_project, tmp_path, monkeypatch):
    from tests.fixtures.fakes import (stub_docker_build, stub_docker_image_content,
                                      stub_docker_image_inspect)
    from tests.fixtures.routes import canvas_client
    from wfc import layout
    from wfc.environments import manifest
    from wfc.environments.captures import ImageInfo
    from wfc.environments.dockerfiles.bases import PYTHON_BASES
    from wfc.environments.packages import PIP_FREEZE_DELIMITER

    # A Windows-only line and a name the export forks by Python version.
    exported = EXPORTED + (
        "colorama==0.4.6 ; sys_platform == 'win32' \\\n    --hash=sha256:0869\n"
        "numpy==1.26.4 ; python_full_version < '3.12' \\\n    --hash=sha256:aaaa\n"
        "numpy==2.1.0 ; python_full_version >= '3.12' \\\n    --hash=sha256:bbbb\n"
    )
    project = uv_project(tmp_path / "src", lock_with())
    stub_binary_lookup(monkeypatch, uv=UV_ON_PATH)
    fake_subprocess_run(monkeypatch, recording_export([], exported), only="uv")
    builds: list = []
    stub_docker_build(monkeypatch, lambda path, tag, **kwargs: builds.append(path))
    stub_docker_image_inspect(monkeypatch, "sha256:" + "c" * 64)
    stub_docker_image_content(monkeypatch)

    rc = verbs.register_env("uvenv", backend="uv", from_path=str(project),
                            docker_gate=lambda: None,
                            groups=["docs"], extras=["plot"])

    assert rc == 0
    record = manifest.get("uvenv", tmp_project)
    assert record.backend == "uv"
    assert record.python == "/opt/venv/bin/python"
    build_dir = layout.env_build_dir(tmp_project, "uvenv")
    assert (build_dir / "requirements.txt").read_text(encoding="utf-8") == exported
    dockerfile = (build_dir / "Dockerfile").read_text(encoding="utf-8")
    assert f"FROM {PYTHON_BASES['3.12']}" in dockerfile
    assert len(builds) == 1

    capture = layout.env_capture_dir(tmp_project, "uvenv", record.env_fingerprint)
    packages = (capture / layout.CAPTURE_PACKAGES_FILENAME).read_text(encoding="utf-8")
    assert packages == exported + PIP_FREEZE_DELIMITER
    info = ImageInfo.from_json(
        (capture / layout.CAPTURE_IMAGE_FILENAME).read_text(encoding="utf-8"))
    assert (info.backend, info.interpreter) == ("uv", "/opt/venv/bin/python")
    assert info.base_image == PYTHON_BASES["3.12"]
    assert (info.groups, info.extras) == (("docs",), ("plot",))
    assert info.python_minor == "3.12"

    # The Registry lists what the image installed: no Windows-only line, and
    # the 3.12 side of the fork.
    listed = canvas_client(tmp_project, monkeypatch).get(
        "/api/registry/envs/uvenv/packages")
    assert listed.status_code == 200
    assert {(p["name"], p["version"]) for p in listed.json()["packages"]} == {
        ("certifi", "2024.2.2"), ("idna", "3.7"), ("markupsafe", "2.1.5"),
        ("six", "1.16.0"), ("numpy", "2.1.0")}
