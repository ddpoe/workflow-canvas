"""The user's agent settings for the canvas, in ``~/.wfc/settings.toml``.

Three flat booleans, per user (Layout's ``user_settings_path``):

- ``load_without_asking``: a drawing from an agent loads without the bar.
- ``always_allow``: an agent's drawing may overwrite unsaved Builder changes.
- ``tidy_after_draw``: the Builder tidies the layout after an agent draws.

The file is read with ``tomllib`` and edited by hand, so no TOML writer is
needed: a write changes only the ``key = true|false`` lines of the settings
whose value changes (adding one the file lacks before its first table) and
keeps every other line as it is, comments, other keys and tables alike, so a
default the user never set is never pinned. A write that changes no setting
leaves the file alone (and creates none).
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

#: Each setting and the value it has when the file does not set it.
DEFAULTS: dict[str, bool] = {
    "load_without_asking": False,
    "always_allow": False,
    "tidy_after_draw": True,
}

#: A table header line: the file's top-level keys end before the first.
_TABLE_HEADER = re.compile(r"^\s*\[")


class SettingsUnreadable(ValueError):
    """The settings file is not TOML, or holds a value that is not a flat boolean."""


def _read_file(path: Path) -> dict:
    """The file's TOML; empty when there is no file.

    Raises:
        SettingsUnreadable: The file is not TOML, or a setting's value is
            not ``true`` or ``false``.
    """
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as exc:
        raise SettingsUnreadable(f"{path} cannot be read as TOML: {exc}") from exc
    wrong = sorted(key for key in DEFAULTS if key in data and not isinstance(data[key], bool))
    if wrong:
        raise SettingsUnreadable(
            f"{path} sets {', '.join(wrong)} to something other than true or false")
    return data


def read_settings(path: Path) -> dict[str, bool]:
    """The user's agent settings, each at its default unless the file sets it.

    Args:
        path: The settings file (``layout.user_settings_path``).

    Returns:
        ``{setting: value}`` for every setting in :data:`DEFAULTS`.

    Raises:
        SettingsUnreadable: The file is not TOML, or sets one of them to a
            value that is not a boolean.
    """
    stored = _read_file(path)
    return {key: stored.get(key, default) for key, default in DEFAULTS.items()}


def _with_settings(text: str, values: dict[str, bool]) -> str:
    """*text* with each setting's line set to its value, every other line kept.

    A setting's top-level line keeps its spacing and any trailing comment;
    a setting the file lacks is added after the last top-level line, before
    the first table.
    """
    lines = text.splitlines()
    end = next((i for i, line in enumerate(lines) if _TABLE_HEADER.match(line)), len(lines))
    missing = []
    for key, value in values.items():
        literal = "true" if value else "false"
        pattern = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*)(true|false)\b(.*)$")
        for i in range(end):
            found = pattern.match(lines[i])
            if found:
                lines[i] = found.group(1) + literal + found.group(3)
                break
        else:
            missing.append(f"{key} = {literal}")
    at = end
    while at > 0 and not lines[at - 1].strip():
        at -= 1
    lines[at:at] = missing
    return "\n".join(lines) + "\n"


def write_settings(path: Path, changes: dict[str, bool]) -> dict[str, bool]:
    """Set some of the user's agent settings, keeping the rest of the file.

    Only the lines of the settings whose value changes are written (see the
    module docstring): a setting sent at the value it already reads is left
    as the file has it, so a default the user never set stays unset. A
    change that leaves every setting as it reads already writes nothing. The
    file is replaced through a temporary file beside it.

    Args:
        path: The settings file (``layout.user_settings_path``).
        changes: The settings to set; each key is one of :data:`DEFAULTS`.

    Returns:
        Every setting after the write, as :func:`read_settings` gives them.

    Raises:
        SettingsUnreadable: The file already there cannot be read, or the
            settings cannot be set without touching lines they do not own
            (e.g. one is spelled as a quoted key).
        KeyError: A key of *changes* is not a setting.
    """
    unknown = sorted(set(changes) - set(DEFAULTS))
    if unknown:
        raise KeyError(", ".join(unknown))
    current = read_settings(path)
    changed = {key: value for key, value in changes.items() if current[key] != value}
    if not changed:
        return current
    before = path.read_text(encoding="utf-8") if path.is_file() else ""
    after = _with_settings(before, changed)
    try:
        written = tomllib.loads(after)
    except tomllib.TOMLDecodeError:
        written = None
    if written is None or {key: written.get(key, default)
                           for key, default in DEFAULTS.items()} != {**current, **changed}:
        raise SettingsUnreadable(
            f"{path} cannot be changed without rewriting lines the canvas does not "
            f"own; set {', '.join(f'{k} = {str(v).lower()}' for k, v in changed.items())} "
            f"in it by hand")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(after, encoding="utf-8", newline="\n")
    os.replace(temp, path)
    return read_settings(path)
