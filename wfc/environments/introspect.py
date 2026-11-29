"""Helpers for capturing a live host env's package list.

Live capture (``wfc register-env <name> <spec>``) stages their output into
the image build context:

  conda_list_explicit(env_path) -> str
      Shell out to ``conda list --explicit --md5 --prefix <env_path>`` and
      return stdout.  Install-based (actuality).

  pip_freeze_best_effort(env_python) -> str
      Shell out to ``<env_python> -m pip freeze --disable-pip-version-check``
      and return stdout, or :data:`PIP_MISSING_SENTINEL` when the env has no
      pip.  Any other failure raises.

A conda env captured on a host that is not linux-64 (Windows, macOS) cannot
install its own explicit list into the image, so it is solved for linux-64
instead, from what the user asked for:

  conda_env_export_from_history(env_path) -> str
      ``conda env export --from-history``: the requested packages and the
      channels.
  conda_list_json(env_path) -> list[dict]
      ``conda list --json``: every installed package, with its version and
      channel (``pypi`` for a pip-installed one).
  conda_version() -> str
      The host's conda version.
  solve_capture_source(...) -> dict
      The register source payload of a solved env (:class:`SolveSpec`, the
      pip set and the host's capture), built from those answers.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .. import layout
from . import progress
from .host import IMAGE_CONDA_PLATFORM

# =============================================================================
# conda list --explicit
# =============================================================================

def conda_list_explicit(env_path: str | Path) -> str:
    """Return the output of ``conda list --explicit --md5 --prefix <env_path>``.

    Install-based (actuality) fingerprint.  The ``--md5`` flag includes the
    content MD5 of each installed package, yielding a strong identity string
    that does not depend on lock files.

    Args:
        env_path: Absolute path to a conda environment prefix
            (the directory containing ``conda-meta/``).

    Returns:
        Raw stdout of ``conda list --explicit --md5``.

    Raises:
        FileNotFoundError: If ``conda`` is not on PATH.
        RuntimeError: If conda exits nonzero.
    """
    env_path = Path(env_path)
    argv = ["conda", "list", "--explicit", "--md5", "--prefix", str(env_path)]
    try:
        with progress.host_call("conda list --explicit", argv):
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
    except FileNotFoundError as e:
        raise FileNotFoundError(
            "conda executable not found on PATH — cannot fingerprint "
            f"env at {env_path}"
        ) from e

    if result.returncode != 0:
        raise RuntimeError(
            f"conda list --explicit --md5 --prefix {env_path} failed "
            f"(exit {result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


# =============================================================================
# pip freeze
# =============================================================================

# Sentinel emitted in place of `pip freeze` output when pip is provably
# absent from the target interpreter (pixi/conda envs assembled entirely
# from conda-forge, say). The sentinel must be distinct from any real pip
# freeze output and from an empty-pip-freeze-with-pip-present result so
# the env_fingerprint still encodes the fact that pip was missing.
PIP_MISSING_SENTINEL = "pip-freeze: unavailable (pip not installed)\n"


def freeze_has_packages(pip_freeze_content: str | None) -> bool:
    """Say whether a captured pip freeze names anything to install.

    The Dockerfile generators omit their pip stage when it does not, so an
    env with no Python or no pip (an R-only env, say) builds.

    Args:
        pip_freeze_content: The captured freeze or pip set.

    Returns:
        ``False`` when it is empty, only whitespace, or
        :data:`PIP_MISSING_SENTINEL`; ``True`` otherwise.
    """
    stripped = (pip_freeze_content or "").strip()
    return bool(stripped) and stripped != PIP_MISSING_SENTINEL.strip()


def pip_freeze_best_effort(env_python: str | Path) -> str:
    """Return ``<env_python> -m pip freeze`` output, tolerating a missing pip.

    Returns :data:`PIP_MISSING_SENTINEL` when `<env_python> -m pip` fails
    specifically because pip is not installed in the target env. All
    other failures (nonzero exit with a different error, missing
    interpreter, etc.) still raise — those are not "pip is absent" and
    silently swallowing them would hide real env problems.

    Intended for pixi/conda backends where the lock (pixi.lock) or
    explicit install list (conda list --explicit) is already the
    authoritative fingerprint and pip freeze only catches pip-installed
    drift on top.
    """
    env_python = Path(env_python)
    argv = [str(env_python), "-m", "pip", "freeze", "--disable-pip-version-check"]
    try:
        with progress.host_call("pip freeze", argv):
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
    except FileNotFoundError as e:
        raise FileNotFoundError(
            f"Python interpreter not found at {env_python} — cannot run pip freeze"
        ) from e

    if result.returncode == 0:
        return result.stdout

    # `python -m pip` with pip absent prints `No module named pip` to
    # stderr and exits nonzero. That signature is specific enough to
    # distinguish missing-pip from "pip crashed for some other reason";
    # the latter must still raise.
    if "No module named pip" in (result.stderr or ""):
        return PIP_MISSING_SENTINEL

    raise RuntimeError(
        f"'{env_python} -m pip freeze' failed "
        f"(exit {result.returncode}): {result.stderr.strip()}"
    )


# =============================================================================
# Solve capture: a conda env from a host that is not linux-64
# =============================================================================

#: The register source key whose presence marks a conda payload to be solved
#: for linux-64; its value is the :class:`SolveSpec`.
SOLVE_SOURCE_KEY = "conda_solve"
#: The register source key holding the host's own capture, by file name inside
#: the captures folder's ``host/`` directory.
HOST_CAPTURE_SOURCE_KEY = "host_capture"

#: The channel ``conda list --json`` names for a pip-installed package.
_PYPI_CHANNEL = "pypi"

# A --from-history request: an optional `channel::` prefix, then the name;
# whatever follows (`=3.11`, `>=1.10`, `[version=...]`) is the constraint.
_REQUEST = re.compile(r"^(?:(?P<channel>.+?)::)?(?P<name>[A-Za-z0-9_][A-Za-z0-9_.\-]*)")

#: conda's platform folders (subdirs). A request's channel may end in one
#: (``defaults/win-64``); any other trailing path segment is the channel's own.
CONDA_SUBDIRS = frozenset({
    "noarch",
    "linux-32", "linux-64", "linux-aarch64", "linux-armv6l", "linux-armv7l",
    "linux-ppc64", "linux-ppc64le", "linux-riscv64", "linux-s390x",
    "osx-64", "osx-arm64",
    "win-32", "win-64", "win-arm64",
    "emscripten-wasm32", "wasi-wasm32", "freebsd-64", "zos-z",
})

# A request's constraint that names one build: `==2.4.6=py311h9606935_0`.
_EXACT_BUILD = re.compile(r"^={1,2}[^=\s,\[]+=[^=\s,\[]+$")

# `--clone <env>` or `--clone=<env>` on a history `# cmd:` line. The source is
# a quoted string, or (conda writes its argv joined by spaces, unquoted, so a
# prefix path may hold spaces) everything up to the next option or the line's
# end.
_CLONE_ARG = re.compile(
    r"""(?:^|\s)--clone(?:=|\s+)
        (?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<bare>\S.*?))
        (?=\s+-|\s*$)""", re.VERBOSE)

#: A conda env's own record of the commands that changed it, under its prefix.
_HISTORY_RELPATH = Path("conda-meta") / "history"


def _split_subdir(channel: str) -> tuple[str, str | None]:
    """Split a trailing conda platform folder off a request's channel.

    Args:
        channel: The channel as a request names it, e.g. ``defaults/win-64``.

    Returns:
        ``(channel, subdir)``: the channel without the folder and the folder
        (``("defaults", "win-64")``), or the channel as given and ``None``
        when it ends in no conda platform (a channel URL keeps its path).
    """
    head, sep, last = channel.rstrip("/").rpartition("/")
    if sep and head and last in CONDA_SUBDIRS:
        return head, last
    return channel, None


def clone_source(env_path: str | Path) -> str | None:
    """Return the env a conda env was cloned from, as its history names it.

    Reads ``conda-meta/history`` for a ``# cmd:`` line carrying ``--clone``;
    nothing else in the file is read.

    Args:
        env_path: The conda env prefix.

    Returns:
        The ``--clone`` argument (an env name or a prefix path, whole when
        it holds spaces, without its quotes), or ``None``
        when no ``# cmd:`` line names one: the env was not cloned, the
        history was written by an older conda (which wrote no ``# cmd:``
        lines), or the file is missing or unreadable.
    """
    try:
        text = (Path(env_path) / _HISTORY_RELPATH).read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if not line.startswith("# cmd:"):
            continue
        match = _CLONE_ARG.search(line)
        if match is not None:
            source = match["double"] or match["single"] or match["bare"] or ""
            return source.strip("'\"") or None
    return None


def _request_subdirs(from_history: str) -> list[tuple[str | None, bool]]:
    """Read each request's platform folder and whether it names one build.

    Args:
        from_history: ``conda env export --from-history`` text.

    Returns:
        ``(subdir or None, names an exact build)`` per request, in order;
        empty when the text cannot be read.
    """
    import yaml

    try:
        doc = yaml.safe_load(from_history.replace("\r\n", "\n")) or {}
    except yaml.YAMLError:
        return []
    if not isinstance(doc, dict):
        return []
    found: list[tuple[str | None, bool]] = []
    for entry in doc.get("dependencies") or []:
        if not isinstance(entry, str):
            continue
        match = _REQUEST.match(entry.strip())
        if match is None:
            continue
        subdir = _split_subdir(match["channel"])[1] if match["channel"] else None
        constraint = entry.strip()[match.end():].strip()
        found.append((subdir, _EXACT_BUILD.match(constraint) is not None))
    return found


def looks_cloned(from_history: str) -> bool:
    """Whether every request names a platform's channel folder and an exact build.

    ``conda create --clone`` writes the source env's whole package set into
    the copy's history that way; a user's own requests do not look like it.

    Args:
        from_history: ``conda env export --from-history`` text.

    Returns:
        ``True`` when there is at least one request and all of them do.
    """
    requests = _request_subdirs(from_history)
    return bool(requests) and all(subdir is not None and exact
                                  for subdir, exact in requests)


def clone_refusal(*, env_name: str, env_path: str | Path, from_history: str,
                  platform: str) -> str | None:
    """Return why a cloned conda env cannot be solved for Linux, or ``None``.

    An env is a clone when its history's ``# cmd:`` line says so
    (:func:`clone_source`) or when its requests look like a clone's
    (:func:`looks_cloned`). A clone's requests are another platform's exact
    builds, which no linux-64 solve can satisfy.

    Args:
        env_name: The env's name, for the message.
        env_path: The conda env prefix.
        from_history: The env's ``conda env export --from-history`` text.
        platform: The platform to name when no request carries one (the
            host's, or the one the env's explicit list was captured for).

    Returns:
        The refusal, naming the source env when the history gives it, or
        ``None`` for an env that is not a clone.
    """
    source = clone_source(env_path)
    if source is None and not looks_cloned(from_history):
        return None
    named = [subdir for subdir, _ in _request_subdirs(from_history)
             if subdir is not None and subdir != "noarch"]
    built_for = named[0] if named else platform
    remedy = ("or create the copy from its requested packages pinned to "
              "their versions.")
    if source is None:
        return (f"conda env {env_name} looks cloned: its history asks for "
                f"every package as a {built_for} build, so it cannot be "
                f"solved for Linux. Register the env it was copied from "
                f"instead, {remedy}")
    return (f"conda env {env_name} was cloned from {source}. A clone's "
            f"history asks for every package as a {built_for} build, so it "
            f"cannot be solved for Linux. Register {source} instead, {remedy}")


#: Seconds each conda call of a solve capture may take before it is stopped.
CONDA_TIMEOUT_S = 300.0


def _run_conda(args: list[str], what: str) -> str:
    """Run ``conda <args>`` and return its stdout.

    Args:
        args: The arguments after ``conda``.
        what: The capture being made, for the error messages.

    Raises:
        FileNotFoundError: If ``conda`` is not on PATH.
        RuntimeError: If conda exits nonzero, or does not finish within
            :data:`CONDA_TIMEOUT_S`.
    """
    argv = ["conda", *args]
    # The phase is named by the subcommand and its flags, not the prefix path.
    label = " ".join(["conda", *(a for a in args[:3] if a != "--prefix")][:3])
    try:
        with progress.host_call(label, argv):
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=CONDA_TIMEOUT_S,
            )
    except FileNotFoundError as e:
        raise FileNotFoundError(
            f"conda executable not found on PATH — cannot read {what}"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            f"`conda {' '.join(args)}` did not finish within "
            f"{CONDA_TIMEOUT_S:g} s; cannot read {what}"
        ) from e
    if result.returncode != 0:
        raise RuntimeError(
            f"conda {' '.join(args)} failed (exit {result.returncode}): "
            f"{result.stderr.strip()}"
        )
    return result.stdout


def conda_env_export_from_history(env_path: str | Path) -> str:
    """Return ``conda env export --from-history`` for the env at *env_path*.

    The packages the user asked for, with the constraints they gave, and the
    env's channels. On Windows the text may carry a ``prefix:`` line.

    Args:
        env_path: The conda env prefix.

    Returns:
        The export's environment.yml text.

    Raises:
        FileNotFoundError: If ``conda`` is not on PATH.
        RuntimeError: If conda exits nonzero.
    """
    return _run_conda(
        ["env", "export", "--from-history", "--prefix", str(env_path)],
        f"the requested packages of the env at {env_path}")


def conda_list_json(env_path: str | Path) -> list[dict]:
    """Return ``conda list --json`` for the env at *env_path*.

    Args:
        env_path: The conda env prefix.

    Returns:
        One dict per installed package, with at least ``name``, ``version``
        and ``channel`` (``pypi`` for a pip-installed package).

    Raises:
        FileNotFoundError: If ``conda`` is not on PATH.
        RuntimeError: If conda exits nonzero.
        ValueError: If the output is not a JSON list.
    """
    text = _run_conda(["list", "--json", "--prefix", str(env_path)],
                      f"the packages of the env at {env_path}")
    packages = json.loads(text)
    if not isinstance(packages, list):
        raise ValueError(f"conda list --json for {env_path} is not a list")
    return packages


def conda_version() -> str:
    """Return the host's conda version, e.g. ``"24.11.3"``.

    Raises:
        FileNotFoundError: If ``conda`` is not on PATH.
        RuntimeError: If conda exits nonzero.
    """
    out = _run_conda(["--version"], "the conda version").strip()
    return out.removeprefix("conda").strip()


@dataclass(frozen=True)
class SolveSpec:
    """The spec a solved conda env is installed from.

    Attributes:
        channels: The channels, in order, the env's packages came from
            (Anaconda's own channels as ``defaults``).
        specs: Each requested package as ``[channel::]name=<version>``, the
            version the host has installed, with no build string.
        platform: The platform it is solved for.
    """

    channels: tuple[str, ...]
    specs: tuple[str, ...]
    platform: str = IMAGE_CONDA_PLATFORM

    def to_yaml(self) -> str:
        """Return the spec as environment.yml text (channels, dependencies), LF."""
        lines = ["channels:", *(f"  - {c}" for c in self.channels),
                 "dependencies:", *(f"  - {s}" for s in self.specs)]
        return "\n".join(lines) + "\n"


def _conda_packages(installed: list[dict]) -> list[dict]:
    """The conda-installed (not pip-installed) entries of a ``conda list --json``."""
    return [p for p in installed if p.get("channel") != _PYPI_CHANNEL]


def _channel_of(package: dict) -> str:
    """The channel name to solve from for an installed conda package."""
    channel = str(package.get("channel") or "")
    # Anaconda's own channels (pkgs/main, pkgs/r, pkgs/msys2) are `defaults`.
    return "defaults" if channel.startswith("pkgs/") else channel


# What conda reports for a package from a local build or a tarball install.
_LOCAL_CHANNELS = frozenset({"local", "<unknown>"})


def _reachable(channel: str) -> bool:
    """Whether the linux image's solve can reach *channel* (or ``base_url``).

    A local build or a tarball install (``local``, ``<unknown>``, a
    ``file:`` URL) lives only on the host.
    """
    return channel not in _LOCAL_CHANNELS and not channel.startswith("file:")


def _names_package_channel(channel: str, package: dict) -> bool:
    """Whether a channel the export lists is the one *package* came from.

    The export may name a channel as conda does (``conda-forge``,
    ``defaults``) or by URL; the package carries its channel name and its
    ``base_url``.
    """
    channel = channel.rstrip("/")
    base_url = str(package.get("base_url") or "").rstrip("/")
    return (channel == _channel_of(package) or channel == base_url
            or (bool(base_url) and base_url.endswith(f"/{channel}")))


def _solve_channels(listed: list[str], requested: list[dict],
                    installed: list[dict]) -> dict[str, str]:
    """Map each installed conda package to the channel it is solved from.

    A package is solved from the first listed channel it came from, else
    from its own channel.

    Args:
        listed: The export's channels, in order.
        requested: The requested packages' entries, in the export's order.
        installed: Every conda-installed package's entry.

    Returns:
        ``{package name (lower case): channel}``, requested packages first,
        then the rest in list order; a package with no channel, or from one
        the image cannot reach (a local build or tarball), is left out.
    """
    by_package: dict[str, str] = {}
    for package in [*requested, *installed]:
        name = str(package.get("name", "")).lower()
        if name in by_package or not _reachable(str(package.get("base_url") or "")):
            continue
        channel = next((c for c in listed if _names_package_channel(c, package)),
                       _channel_of(package))
        if channel and _reachable(channel):
            by_package[name] = channel
    return by_package


def pinned_spec(from_history: str, installed: list[dict]) -> SolveSpec:
    """Pin each requested package to the version and channel it was installed from.

    The export's channels are the host's configured ones, which need not be
    where the packages came from (an env made with ``-c conda-forge
    --override-channels`` exports ``defaults``), so the solve's channels are
    the ones the installed packages came from.

    Args:
        from_history: ``conda env export --from-history`` text (CRLF and a
            ``prefix:`` line are fine).
        installed: ``conda list --json`` for the same env.

    Returns:
        The :class:`SolveSpec`. Its channels are those the env's conda
        packages came from: the ones the export lists, in its order, then
        the others, the requested packages' first; an exported channel no
        package came from is left out, and when no package names a channel
        the export's channels are used. A channel the image cannot reach (a
        local build or tarball: ``local``, ``<unknown>``, a ``file:`` URL)
        is never one of them; its packages are solved from the rest. Its
        specs are one ``[channel::]name=<installed version>`` per request,
        in the export's order: a request with no ``channel::`` of its own is
        pinned to the channel it came from, unless that is Anaconda's
        ``defaults`` or one the image cannot reach. A request's own channel
        loses a trailing conda platform folder (``conda-forge/win-64::pkg``
        is pinned as ``conda-forge::pkg``).

    Raises:
        ValueError: The export cannot be read, or a requested package is not
            installed; the message names it.
    """
    import yaml

    doc = yaml.safe_load(from_history.replace("\r\n", "\n")) or {}
    if not isinstance(doc, dict):
        raise ValueError("conda env export --from-history did not return a "
                         "YAML mapping")
    by_name = {str(p.get("name", "")).lower(): p for p in _conda_packages(installed)}

    requests: list[tuple[str, str | None, dict]] = []
    seen: set[str] = set()
    for entry in doc.get("dependencies") or []:
        if not isinstance(entry, str):
            continue  # a pip: section; --from-history writes none
        match = _REQUEST.match(entry.strip())
        if match is None:
            raise ValueError(f"cannot read the requested package {entry!r}")
        name = match["name"].lower()
        if name in seen:
            continue
        seen.add(name)
        package = by_name.get(name)
        if package is None:
            raise ValueError(
                f"The env's history requests {entry!r}, but no {name!r} "
                f"package is installed in it, so there is no version to pin. "
                f"Install it again, or remove it from the env, then register."
            )
        # `conda-forge/win-64::pkg` asks the channel's win-64 folder; the
        # linux-64 solve asks the channel itself.
        own_channel = (_split_subdir(match["channel"])[0]
                       if match["channel"] else None)
        requests.append((name, own_channel, package))

    listed = [str(c) for c in doc.get("channels") or []]
    solve_from = _solve_channels(listed, [p for _, _, p in requests],
                                 list(by_name.values()))
    specs: list[str] = []
    for name, own_channel, package in requests:
        channel = own_channel or solve_from.get(name)
        prefix = (f"{channel}::" if channel and (own_channel or channel != "defaults")
                  else "")
        specs.append(f"{prefix}{name}={package['version']}")

    used = list(dict.fromkeys(solve_from.values()))
    channels = ([c for c in listed if c in used]
                + [c for c in used if c not in listed]
                or [c for c in listed if _reachable(c)])
    return SolveSpec(channels=tuple(channels), specs=tuple(specs))


def pypi_pip_set(installed: list[dict]) -> str:
    """Return the pip set: the pip-installed packages, pinned, one per line.

    Only the ``pypi``-channel entries of ``conda list --json``; packages
    conda installed (which ``pip freeze`` shows as ``@ file:///`` lines)
    come from the solve instead.

    Args:
        installed: ``conda list --json`` for the env.

    Returns:
        ``name==version`` lines sorted by name, LF, or ``""`` when nothing
        was pip-installed.
    """
    pins = sorted(f"{p['name']}=={p['version']}" for p in installed
                  if p.get("channel") == _PYPI_CHANNEL)
    return "".join(f"{pin}\n" for pin in pins)


def solve_capture_source(*, explicit_list: str, from_history: str,
                         installed: list[dict], pip_freeze: str,
                         host_platform: str, conda_version: str,
                         captured_at: str) -> dict:
    """Return the register source payload of a conda env solved for linux-64.

    Args:
        explicit_list: The host's ``conda list --explicit --md5``.
        from_history: The host's ``conda env export --from-history``.
        installed: The host's ``conda list --json``.
        pip_freeze: The host's full ``pip freeze``, or
            :data:`PIP_MISSING_SENTINEL` for an env without python.
        host_platform: The host's conda platform, e.g. ``"win-64"``.
        conda_version: The host's conda version.
        captured_at: The capture time, ISO 8601 with a UTC offset.

    Returns:
        ``{SOLVE_SOURCE_KEY: SolveSpec, "pip_freeze_content": <pip set>,
        HOST_CAPTURE_SOURCE_KEY: {<host/ file name>: <text>}}``. There is no
        ``explicit_list_content``: the image's own linux-64 list is read back
        after the build. The host's texts are kept as given.

    Raises:
        ValueError: As :func:`pinned_spec` raises.
    """
    spec = pinned_spec(from_history, installed)
    pip_set = (PIP_MISSING_SENTINEL if pip_freeze == PIP_MISSING_SENTINEL
               else pypi_pip_set(installed))
    host_info = json.dumps({"platform": host_platform,
                            "conda_version": conda_version,
                            "captured_at": captured_at},
                           indent=2, sort_keys=True) + "\n"
    return {
        SOLVE_SOURCE_KEY: spec,
        "pip_freeze_content": pip_set,
        HOST_CAPTURE_SOURCE_KEY: {
            layout.CAPTURE_HOST_EXPLICIT_LIST_FILENAME: explicit_list,
            layout.CAPTURE_HOST_FROM_HISTORY_FILENAME: from_history,
            layout.CAPTURE_HOST_PINNED_SPEC_FILENAME: spec.to_yaml(),
            layout.CAPTURE_HOST_PIP_FREEZE_FILENAME: pip_freeze,
            layout.CAPTURE_HOST_INFO_FILENAME: host_info,
        },
    }
