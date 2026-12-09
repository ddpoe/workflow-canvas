"""The starter notebook a ``wfc jupyter`` session writes into its notebook folder.

A session's notebook folder gets one notebook per combination it opened,
named by Layout (:func:`wfc.layout.notebook_filename`). It holds:

- a markdown top cell, found again by the mark in its cell metadata
  (:data:`TOP_CELL_MARK`), with the exact relaunch command and what was
  opened;
- the same facts in the notebook's metadata under ``wfc``, with a format
  number (:data:`SETUP_FORMAT`), which ``wfc jupyter --notebook <file>``
  reads back (:func:`read_saved_setup`);
- for a session wired to a method, a code cell ``ctx = RunContext()`` with
  one ``<slot> = ctx.input("<slot>")`` line per declared input and
  ``params = ctx.params``, written when the notebook is created only.

The same combination reuses its notebook: the top cell and the ``wfc``
metadata are rewritten, every other cell is kept as it is (a top cell the
user deleted is put back first). The file is JSON written with the standard
library, beside the notebook and renamed over it, so a reader never sees
half of it. The facts arrive as values: this module never imports
Execution.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SETUP_KEY = "wfc"
"""The notebook metadata key holding the session's setup."""

SETUP_FORMAT = 1
"""The format of the saved setup this wfc writes and reads."""

TOP_CELL_MARK = {"wfc": {"cell": "session"}}
"""The cell metadata that marks the top cell wfc rewrites."""

_FACT_LABELS = (
    ("env", "Env"),
    ("module", "Module"),
    ("method", "Method"),
    ("method_dir", "Method folder"),
    ("samples", "Samples"),
    ("params", "Params"),
    ("parent_run_ids", "Parent entries"),
    ("notebook_dir", "Notebook folder"),
)


class StarterNotebookError(ValueError):
    """A notebook cannot be read as one a ``wfc jupyter`` session made; the message says why."""


@dataclass(frozen=True)
class StarterNotebook:
    """What a session's starter notebook holds, as values.

    Attributes:
        path: The notebook file, absolute.
        facts: What was opened (env, module, method, method folder,
            samples, params, parent entries, notebook folder); saved under
            the notebook's ``wfc`` metadata with :data:`SETUP_FORMAT`.
        relaunch: The command that opens the same session again.
        input_slots: A wired session's declared inputs, in order, for the
            ``ctx`` cell; ``None`` for a session of an env alone (no cell).
    """

    path: Path
    facts: Mapping[str, Any] = field(default_factory=dict)
    relaunch: str = ""
    input_slots: tuple[str, ...] | None = None


def _lines(text: str) -> list[str]:
    r"""Split *text* into a notebook cell's source list (each line ends in ``\n`` but the last)."""
    return text.splitlines(keepends=True)


def _shown(value: Any) -> str:
    """One fact's value as the top cell shows it."""
    if value is None or value == [] or value == {}:
        return "(none)"
    if isinstance(value, list):
        return ", ".join(f"`{item}`" for item in value)
    if isinstance(value, dict):
        return f"`{json.dumps(value, sort_keys=True)}`"
    return f"`{value}`"


def top_cell_text(spec: StarterNotebook) -> str:
    """The top cell's markdown: the relaunch command and what was opened.

    Args:
        spec: The notebook's values.

    Returns:
        The markdown text.
    """
    rows = [f"| {label} | {_shown(spec.facts.get(key))} |"
            for key, label in _FACT_LABELS if key in spec.facts]
    return "\n".join([
        "# wfc session",
        "",
        "Open this session again:",
        "",
        "```",
        spec.relaunch,
        "```",
        "",
        f"or `wfc jupyter --notebook <this file>`, which reads the setup saved "
        f"in this notebook's `{SETUP_KEY}` metadata (a flag typed beside it "
        f"overrides the saved value).",
        "",
        "| Opened | |",
        "|---|---|",
        *rows,
        "",
        "wfc rewrites this cell and the notebook's `wfc` metadata at each "
        "launch of this combination; every other cell is kept.",
    ])


def _identifier(slot: str) -> str:
    """A Python name for an input slot (characters a name cannot hold become ``_``)."""
    name = re.sub(r"\W", "_", slot)
    return name if name and not name[0].isdigit() else f"_{name}"


def ctx_cell_text(input_slots: Sequence[str]) -> str:
    """The wired session's code cell: the context, each declared input, the params.

    Args:
        input_slots: The declared inputs, in order.

    Returns:
        The cell's Python source.
    """
    lines = ["from wfc_client import RunContext", "", "ctx = RunContext()"]
    lines += [f"{_identifier(slot)} = ctx.input({json.dumps(slot)})" for slot in input_slots]
    lines.append("params = ctx.params")
    return "\n".join(lines)


def _cell_id() -> str:
    return uuid.uuid4().hex[:12]


def _top_cell(spec: StarterNotebook) -> dict:
    return {"cell_type": "markdown", "id": _cell_id(),
            "metadata": json.loads(json.dumps(TOP_CELL_MARK)),
            "source": _lines(top_cell_text(spec))}


def _setup(spec: StarterNotebook) -> dict:
    return {"format": SETUP_FORMAT, **{key: spec.facts[key] for key in spec.facts}}


def _is_top_cell(cell: Any) -> bool:
    if not isinstance(cell, dict):
        return False
    meta = cell.get("metadata")
    return isinstance(meta, dict) and meta.get("wfc") == TOP_CELL_MARK["wfc"]


def _new_notebook(spec: StarterNotebook) -> dict:
    cells = [_top_cell(spec)]
    if spec.input_slots is not None:
        cells.append({"cell_type": "code", "execution_count": None, "id": _cell_id(),
                      "metadata": {}, "outputs": [],
                      "source": _lines(ctx_cell_text(spec.input_slots))})
    return {
        "cells": cells,
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python",
                           "name": "python3"},
            "language_info": {"name": "python"},
            SETUP_KEY: _setup(spec),
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def _refreshed(notebook: dict, spec: StarterNotebook) -> dict:
    """Rewrite *notebook*'s top cell and setup; keep every other cell."""
    cells = notebook.get("cells")
    if not isinstance(cells, list):
        cells = []
    top = _top_cell(spec)
    for index, cell in enumerate(cells):
        if _is_top_cell(cell):
            top["id"] = cell.get("id", top["id"])
            cells[index] = top
            break
    else:
        cells.insert(0, top)
    notebook["cells"] = cells
    metadata = notebook.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    metadata[SETUP_KEY] = _setup(spec)
    notebook["metadata"] = metadata
    return notebook


def _write_whole(path: Path, notebook: dict) -> None:
    """Write *notebook* beside *path* and rename it over, so no reader sees half."""
    text = json.dumps(notebook, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    partial = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        partial.write_text(text, encoding="utf-8", newline="\n")
        os.replace(partial, path)
    finally:
        if partial.exists():
            partial.unlink()


def _load(path: Path) -> dict:
    """Read a notebook's JSON, refusing a file that is not a notebook."""
    try:
        notebook = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise StarterNotebookError(f"{path} cannot be read: {exc}") from exc
    except ValueError as exc:
        raise StarterNotebookError(f"{path} is not a notebook (not JSON): {exc}") from exc
    if not isinstance(notebook, dict):
        raise StarterNotebookError(f"{path} is not a notebook (not a JSON object).")
    return notebook


def write_starter_notebook(spec: StarterNotebook) -> str:
    """Create the session's notebook, or refresh the one this combination made.

    A new notebook gets the top cell, the saved setup and, for a wired
    session, the ``ctx`` cell. An existing one gets its marked top cell
    rewritten (put back first when the user deleted it) and its setup
    replaced; every other cell is kept as it is.

    Args:
        spec: The notebook's values.

    Returns:
        ``"created"`` or ``"refreshed"``.

    Raises:
        StarterNotebookError: The existing file is not a notebook, or the
            file cannot be written (named).
    """
    path = Path(spec.path)
    if path.exists():
        notebook, done = _refreshed(_load(path), spec), "refreshed"
    else:
        notebook, done = _new_notebook(spec), "created"
    try:
        _write_whole(path, notebook)
    except OSError as exc:
        raise StarterNotebookError(f"{path} cannot be written: {exc}") from exc
    return done


def read_saved_setup(path: str | Path) -> dict[str, Any]:
    """Read the setup a session saved in a notebook's ``wfc`` metadata.

    Args:
        path: The notebook file.

    Returns:
        The saved facts, without the format number.

    Raises:
        StarterNotebookError: The file cannot be read, is not a notebook,
            holds no ``wfc`` metadata, or holds a format this wfc does not
            know (named).
    """
    path = Path(path)
    notebook = _load(path)
    metadata = notebook.get("metadata")
    saved = metadata.get(SETUP_KEY) if isinstance(metadata, dict) else None
    if not isinstance(saved, dict):
        raise StarterNotebookError(
            f"{path} has no `{SETUP_KEY}` metadata: it is not a notebook a "
            f"`wfc jupyter` session made, so there is no setup to relaunch.")
    fmt = saved.get("format")
    if fmt != SETUP_FORMAT:
        raise StarterNotebookError(
            f"{path} saves its setup in format {fmt!r}; this wfc reads format "
            f"{SETUP_FORMAT}. Open it with the wfc that made it, or start the "
            f"session with its flags.")
    return {key: value for key, value in saved.items() if key != "format"}
