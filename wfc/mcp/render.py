"""How the tools write their results: tables of rows, the cut footer and the multi-tab line.

Every tool renders through these, so a table, a result that was cut and
a Builder read with other tabs open read the same in every tool.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: The most characters one table cell shows.
CELL_LIMIT = 60


def cell(value: Any) -> str:
    """One value as a table cell: ``-`` for nothing, one line, at most :data:`CELL_LIMIT` characters."""
    if value is None or value == "":
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        text = ", ".join(str(v) for v in value) or "-"
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= CELL_LIMIT else text[:CELL_LIMIT - 3] + "..."


def table(columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    """Rows as an aligned plain-text table with a header line.

    Args:
        columns: The column names.
        rows: Each row's values, in column order.

    Returns:
        The table, columns separated by two spaces.
    """
    cells = [[cell(v) for v in row] for row in rows]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]

    def line(values: Sequence[str]) -> str:
        return "  ".join(v.ljust(w) for v, w in zip(values, widths, strict=True)).rstrip()

    return "\n".join([line(list(columns)), *(line(r) for r in cells)])


def cut_footer(left_out: str, how: str | None = None) -> str:
    """The footer a result that was cut ends with: what was left out, and how to see it.

    Args:
        left_out: What the result does not show, e.g. ``"12 more runs"``.
        how: How to see it, e.g. ``"raise limit"``; None when there is no way.

    Returns:
        ``(cut: <left_out>; <how>.)``.
    """
    return f"(cut: {left_out}; {how}.)" if how else f"(cut: {left_out}.)"


def with_footer(body: str, footers: Iterable[str]) -> str:
    """*body* with each footer on its own line after a blank line."""
    footers = [f for f in footers if f]
    return "\n\n".join([body, "\n".join(footers)]) if footers else body


def fields(pairs: Iterable[tuple[str, Any]]) -> str:
    """``Label: value`` lines, leaving out each pair whose value is None or empty."""
    return "\n".join(f"{label}: {cell(value) if not isinstance(value, str) else value}"
                     for label, value in pairs
                     if value is not None and value != "" and value != [] and value != {})


def tabs_line(body: Mapping[str, Any]) -> str:
    """The multi-tab line of a result that read or wrote the Builder, or ``""``.

    Read from the tab list the Builder's route returned with the result
    (``tabId``, ``name``, ``tabCount``, ``otherTabs``), so naming the tab
    costs no second request.

    Args:
        body: The route's answer.

    Returns:
        With more than one tab open, the line saying so and naming the tab
        used and the others; ``""`` with one tab open.
    """
    count = body.get("tabCount") or 0
    if count <= 1:
        return ""
    others = "; ".join(_tab_name(t) for t in body.get("otherTabs") or [])
    return (f"{count} canvas tabs are open. This used tab {_tab_name(body)}. "
            f"The others: {others or 'none listed'}. Name the tab to the user, and "
            f"ask which one they mean when you are not sure.")


def _tab_name(tab: Mapping[str, Any]) -> str:
    """A tab as the multi-tab line names it: its id and its pipeline's name."""
    name = tab.get("name")
    return f"{tab.get('tabId')} ({name!r})" if name else f"{tab.get('tabId')} (unnamed pipeline)"


def json_block(value: Any) -> str:
    """A JSON value, indented, as a result carries a document."""
    return json.dumps(value, indent=2, ensure_ascii=False)
