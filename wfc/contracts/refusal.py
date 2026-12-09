"""A refusal's words, carrying the nodes they are about as data.

Every door that refuses a pipeline document gives the refusal as a line of
text: ``wfc check-pipeline`` prints it, the canvas's Validate lists it. A
refusal about one node also names that node, so a reader that places the
refusal on the node (the canvas) needs the node's id. ``Refusal`` is the
text itself, a ``str`` in every way (equal to its words, printed and
serialised as them), with the node id beside it, so the words never change
and no reader has to read the id back out of them.

The canvas names nodes by their labels, never their ids. So a refusal also
carries its words as the canvas shows them after the node's label: its
``parts``, the words without the node's opening (``Node 'x' (m.m): ``), each
other node they name kept as a ``Mention`` of that node rather than its id.
A link refusal names the link's other end as data too (``other_node_id``).

The module imports nothing from ``wfc`` and nothing outside the stdlib, so
every builder of a refusal (Contracts, Graph, Execution) can use it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple


class Mention(NamedTuple):
    """A node named inside a refusal's words.

    Its text is the node's id as the words spell it (quoted, or bare in a
    list); the canvas shows the node's label in its place.

    Attributes:
        node_id: The node's document id.
        quoted: Whether the words quote the id (``'x'``).
    """

    node_id: str
    quoted: bool = True

    def __str__(self) -> str:
        """The id as the refusal's words spell it."""
        return f"'{self.node_id}'" if self.quoted else self.node_id


#: One piece of a refusal's words: text, or a node the words name.
Part = str | Mention


def mention(node_id: object, *, quoted: bool = True) -> Mention:
    """Name a node inside a refusal's words.

    Args:
        node_id: The node's document id.
        quoted: Whether the words quote the id; a list of ids does not.

    Returns:
        The ``Mention``.
    """
    return Mention(str(node_id), quoted)


def mention_list(node_ids: Iterable[object], separator: str = ", ", *,
                 quoted: bool = False) -> list[Part]:
    """Name several nodes, as the words list them (comma-separated).

    Args:
        node_ids: The nodes' document ids, in the order the words give them.
        separator: The text between two ids.
        quoted: Whether the words quote each id; by default they do not.

    Returns:
        The parts: each id a ``Mention``, the separators text.
    """
    parts: list[Part] = []
    for i, node_id in enumerate(node_ids):
        if i:
            parts.append(separator)
        parts.append(mention(node_id, quoted=quoted))
    return parts


class Refusal(str):
    """The words of one refusal, with the nodes it is about.

    Attributes:
        node_id: The document id of the node the refusal is about, or
            ``None`` for a refusal of the document as a whole.
        other_node_id: For a refusal of a link, the node at the link's
            other end, when that end is a node; else ``None``.
        parts: The words as the canvas shows them after the node's label:
            without the node's opening, each other node named a
            ``Mention``. For a refusal about no node, the whole words.
    """

    node_id: str | None
    other_node_id: str | None
    parts: tuple[Part, ...]

    def __new__(cls, text: str, node_id: object | None = None, *,
                parts: Iterable[Part] | None = None,
                other_node_id: object | None = None) -> Refusal:
        """Make the refusal.

        Args:
            text: The refusal's words, exactly as every door shows them.
            node_id: The node the refusal is about; ``None`` for none.
            parts: The words without the node's opening (see the class);
                the whole ``text`` when not given.
            other_node_id: A link refusal's other end, when it is a node.

        Returns:
            The refusal: a ``str`` equal to ``text``.
        """
        refusal = super().__new__(cls, text)
        refusal.node_id = None if node_id is None else str(node_id)
        refusal.other_node_id = None if other_node_id is None else str(other_node_id)
        refusal.parts = (text,) if parts is None else tuple(parts)
        return refusal


def node_words(node_id: object, *, noun: str = "Node", method: str | None = None,
               version: str | None = None, variant: object | None = None) -> str:
    """How a refusal's words name its node: the one place that spells it.

    ``Node 'x'``, then `` variant 'v'`` for a variant, then the method in
    parentheses with its version when given: ``Node 'x' variant 'v' (m.fit
    v2)``.

    Args:
        node_id: The node's document id.
        noun: What the node is called: ``Node`` unless the words say
            ``Method node``, ``Input selector`` or (mid-sentence) ``node``.
        method: The method reference shown in parentheses, e.g. ``m.fit``.
        version: The version label shown after the method, e.g. ``v2``.
        variant: The ``param_sets`` variant the words are about.

    Returns:
        The words naming the node, with no trailing separator.
    """
    words = f"{noun} '{node_id}'"
    if variant is not None:
        words += f" variant '{variant}'"
    if method is not None:
        words += f" ({method} {version})" if version else f" ({method})"
    return words


def refusal_about(node_id: object | None, *parts: Part, noun: str = "Node",
                  method: str | None = None, version: str | None = None,
                  variant: object | None = None, as_subject: bool = False,
                  other_node_id: object | None = None) -> Refusal:
    """A refusal about one node whose words open by naming it.

    The words open with the node as ``node_words`` names it, then ``: ``
    (or a space, when the node is the subject of the sentence: ``Method
    node 'x' has ...``), then ``parts``. The canvas shows the node's label
    in place of the opening; a variant stays named (``variant 'v': ...``).

    Args:
        node_id: The node the refusal is about.
        *parts: The rest of the words; a node they name is a ``Mention``.
        noun: What the node is called (see ``node_words``).
        method: The method reference shown after the node.
        version: The version label shown after the method.
        variant: The ``param_sets`` variant the refusal is about.
        as_subject: Whether the node is the sentence's subject (a space,
            not ``: ``, follows the opening).
        other_node_id: A link refusal's other end, when it is a node.

    Returns:
        The ``Refusal``.
    """
    opening = node_words(node_id, noun=noun, method=method, version=version,
                         variant=variant) + (" " if as_subject else ": ")
    canvas: tuple[Part, ...] = parts
    if variant is not None:
        canvas = (f"variant '{variant}': ", *parts)
    text = opening + "".join(str(part) for part in parts)
    return Refusal(text, node_id, parts=canvas, other_node_id=other_node_id)


def refused_node(text: str) -> str | None:
    """The node a refusal is about, from its data.

    Args:
        text: A refusal; a plain ``str`` is about no node.

    Returns:
        The node's document id, or ``None``.
    """
    return getattr(text, "node_id", None)


def message_parts(text: str) -> list[dict[str, str | None]]:
    """A refusal's canvas words as data, one ``{"text", "nodeId"}`` per piece.

    A piece is text (``nodeId`` ``None``) or a node the words name (``text``
    ``None``). Adjacent text pieces are joined; empty ones are left out.

    Args:
        text: A refusal; a plain ``str`` is one piece of text.

    Returns:
        The pieces in order.
    """
    out: list[dict[str, str | None]] = []
    for part in getattr(text, "parts", (text,)):
        if isinstance(part, Mention):
            out.append({"text": None, "nodeId": part.node_id})
        elif part:
            if out and out[-1]["text"] is not None:
                out[-1] = {"text": f"{out[-1]['text']}{part}", "nodeId": None}
            else:
                out.append({"text": str(part), "nodeId": None})
    return out


def refusal_entry(text: str) -> dict[str, Any]:
    """One refusal as the doors list it: its words, its nodes and its canvas words.

    Args:
        text: A refusal; a plain ``str`` is about no node.

    Returns:
        ``{"message", "nodeId", "otherNodeId", "messageParts"}``.
    """
    return {"message": str(text), "nodeId": refused_node(text),
            "otherNodeId": getattr(text, "other_node_id", None),
            "messageParts": message_parts(text)}
