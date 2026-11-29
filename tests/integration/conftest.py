"""Conftest for Tier 3 integration tests (Docker-dependent).

Provides:
    repo_root: path to the worktree root (contains pyproject.toml, wfc/, etc.)
    minimal_image: session-scoped fixture that builds the minimal wfc image
        from tests/fixtures/Dockerfile.minimal and returns its digest
        (sha256 hex, without the ``sha256:`` prefix). Shared across all
        integration test files in a single session so the image build cost
        is paid exactly once.
    client_image: session-scoped fixture that builds the wfc-client image
        from tests/fixtures/Dockerfile.client.
    subprocess_home, environ_with_home, turn_update_check_off: what a test
        that runs ``wfc run-pipeline``, ``register-env``, ``try`` or
        ``doctor`` in a subprocess uses to keep that process away from PyPI
        and from the developer's ``~/.wfc/``. No in-process fake reaches a
        subprocess, so the home is moved through the environment the test
        passes and the check is turned off in the test's project.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from wfc import layout


@pytest.fixture
def subprocess_home(tmp_path_factory) -> Path:
    """A directory of the test's own, outside its project, to be a subprocess's home."""
    return make_subprocess_home(tmp_path_factory.mktemp("subprocess-home"))


def make_subprocess_home(home: Path) -> Path:
    """Make *home* fit to be a subprocess's home and return it.

    It is left empty, except on Windows, where it gets the two ``AppData``
    folders of a user profile: Snakemake asks Windows for its per-user
    config folder as it starts, and Windows refuses a profile without them
    ("The system cannot find the path specified").

    Args:
        home: A directory outside the test's project; created when missing.
    """
    home.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        (home / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
        (home / "AppData" / "Roaming").mkdir(parents=True, exist_ok=True)
    return home


def environ_with_home(home: Path) -> dict[str, str]:
    """Return a copy of this process's environment whose home is *home*.

    ``Path.home()`` in a subprocess given this environment answers *home*:
    it reads ``USERPROFILE`` on Windows and ``HOME`` elsewhere. Call it after
    any ``monkeypatch.setenv`` the subprocess should see.

    Args:
        home: The directory the subprocess takes for its home.
    """
    env = os.environ.copy()
    env["USERPROFILE" if os.name == "nt" else "HOME"] = str(home)
    return env


def turn_update_check_off(project: Path) -> None:
    """Set ``[updates] check = false`` in the config ``wfc init`` wrote for *project*.

    Call it before the test's last commit: the config is a tracked file.

    Args:
        project: A project root holding init's ``wf-canvas.toml``.
    """
    path = layout.marker_path(project)
    text = path.read_text(encoding="utf-8")
    on, off = "[updates]\ncheck = true\n", "[updates]\ncheck = false\n"
    assert text.count(on) == 1, f"{path} has no `[updates] check = true` to turn off"
    path.write_text(text.replace(on, off), encoding="utf-8", newline="\n")


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Resolve the repository root (the worktree dir containing pyproject.toml).

    tests/integration/conftest.py lives two directories below the repo root.
    """
    return Path(__file__).resolve().parent.parent.parent


@pytest.fixture(scope="session")
def minimal_image(fixture_container_image: str) -> str:
    """Digest of the minimal wfc image (sha256 hex, no ``sha256:`` prefix).

    Delegates to the single session-scoped builder
    ``tests.conftest.fixture_container_image``. Both fixtures build the same
    ``local/wfc-test-minimal:latest`` tag from ``tests/fixtures/Dockerfile.minimal``;
    sharing one builder avoids a second ``docker build`` that would retag the
    image and leave the first build's captured ``.Id`` digest dangling (Docker
    then can't resolve ``local/wfc-test-minimal@sha256:<stale-id>`` and
    ``docker run`` fails with "Unable to find image" mid-session).
    """
    return fixture_container_image


# Tier-1 image: host wfc + the pure-stdlib wfc-client. Built from
# tests/fixtures/Dockerfile.client. Used by the Tier-1 end-to-end test, where
# a user method does `import wfc_client as wfc`. The Tier-2 parity test
# deliberately uses minimal_image (no wfc-client) instead.
CLIENT_IMAGE_TAG = "local/wfc-test-client:latest"


@pytest.fixture(scope="session")
def client_image(repo_root: Path) -> str:
    """Build the Tier-1 wfc-client image once per session; return its digest.

    Builds ``tests/fixtures/Dockerfile.client`` (host ``wfc`` + the
    standalone ``wfc-client`` package) so a Tier-1 ``@wfc.method`` user
    script can ``import wfc_client as wfc`` inside the container. The digest
    is captured via ``docker image inspect`` so the env manifest can pin an
    immutable ``image@sha256:...`` ref.

    Returns:
        The image digest as a bare sha256 hex string (no ``sha256:`` prefix).
    """
    dockerfile = repo_root / "tests" / "fixtures" / "Dockerfile.client"
    assert dockerfile.exists(), f"Missing Tier-1 client Dockerfile: {dockerfile}"

    build = subprocess.run(
        ["docker", "build", "-t", CLIENT_IMAGE_TAG,
         "-f", str(dockerfile), str(repo_root)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=600,
    )
    if build.returncode != 0:
        pytest.fail(
            "docker build of Tier-1 client image failed:\n"
            f"STDOUT:\n{build.stdout}\nSTDERR:\n{build.stderr}"
        )

    inspect = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", CLIENT_IMAGE_TAG],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    )
    if inspect.returncode != 0:
        pytest.fail(
            "docker image inspect failed for Tier-1 client image:\n"
            f"STDOUT:\n{inspect.stdout}\nSTDERR:\n{inspect.stderr}"
        )

    image_id = inspect.stdout.strip()
    return image_id[len("sha256:"):] if image_id.startswith("sha256:") else image_id
