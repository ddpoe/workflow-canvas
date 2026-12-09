"""The two spellings of a link's ends, read as one.

A link names the output it leaves as ``source_slot`` and the input it feeds
as ``target_slot``. A document may spell the same two names ``sourceHandle``
and ``targetHandle``; ``links_named_by_slot`` rewrites those to the slot
keys, so every reader past it reads the slot keys alone. A link that gives
both spellings of one end with different values cannot be rewritten:
``link_name_errors`` refuses it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ..contracts.refusal import mention, refusal_about

# (the key wfc writes, the other spelling of the same end)
_ENDS = (("source_slot", "sourceHandle"), ("target_slot", "targetHandle"))


def _named_by_slot(link: Any) -> Any:
    """One link with each end named by its slot key.

    Args:
        link: One link of a pipeline document.

    Returns:
        The link itself when it carries no handle key (or is not a mapping);
        otherwise a copy whose handle keys are gone, each value moved to its
        slot key when the link did not already name that end. An end named
        twice and differently keeps both keys.
    """
    if not isinstance(link, Mapping) or not any(h in link for _, h in _ENDS):
        return link
    named = dict(link)
    for slot_key, handle_key in _ENDS:
        if handle_key not in named:
            continue
        handle, slot = named[handle_key], named.get(slot_key)
        if handle and slot and handle != slot:
            continue
        del named[handle_key]
        if handle and not slot:
            named[slot_key] = handle
    return named


def links_named_by_slot(document: Mapping[str, Any]) -> dict[str, Any]:
    """A pipeline document with every link end named by its slot key.

    Each link's ``sourceHandle`` becomes ``source_slot`` and its
    ``targetHandle`` becomes ``target_slot``. A handle key that is ``None``
    or empty is dropped. A link that carries both keys for one end with the
    same value keeps the slot key alone. A link that carries both with
    different values is left as written, for ``link_name_errors`` to refuse.
    Pure, and a document already named by slot comes back equal.

    Args:
        document: A pipeline document, in any form.

    Returns:
        The document with its links rewritten; the input is not mutated.
    """
    links = document.get("links")
    if not isinstance(links, list):
        return dict(document)
    return {**document, "links": [_named_by_slot(link) for link in links]}


def link_name_errors(links: Iterable[Any]) -> list[str]:
    """The rule against a link end named twice and differently.

    Read over the links ``links_named_by_slot`` returns: the only handle
    key left on one is beside a slot key that names something else.

    Args:
        links: A document's links.

    Returns:
        One message per contradicted end, the output end before the input
        end, naming the node, the other end's node, both values and the key
        to keep.
    """
    errors: list[str] = []
    for link in links:
        if not isinstance(link, Mapping):
            continue
        source, target = str(link.get("source")), str(link.get("target"))
        out_slot, out_handle = link.get("source_slot"), link.get("sourceHandle")
        if out_slot and out_handle and out_slot != out_handle:
            errors.append(refusal_about(
                source, "the link to ", mention(target),
                f" names its output twice and differently (source_slot "
                f"'{out_slot}', sourceHandle '{out_handle}'). Keep "
                f"\"source_slot\" and remove \"sourceHandle\".",
                other_node_id=target))
        in_slot, in_handle = link.get("target_slot"), link.get("targetHandle")
        if in_slot and in_handle and in_slot != in_handle:
            errors.append(refusal_about(
                target, "the link from ", mention(source),
                f" names its input twice and differently (target_slot "
                f"'{in_slot}', targetHandle '{in_handle}'). Keep "
                f"\"target_slot\" and remove \"targetHandle\".",
                other_node_id=source))
    return errors
