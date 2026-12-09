"""What an agent reads first: the connect instructions and the ``guide`` text.

Both are built from one map, :data:`TOOL_GROUPS`, which puts every tool
wfc-mcp has in one group. The instructions name each group and its tools;
``guide`` repeats the instructions, then gives the topics and one line per
registered tool, by group, from the first line of the tool's docstring.

The topics are the markdown files beside this module (:data:`TOPICS`).
``concepts.md`` is a copy of the using-wfc skill's "The model", written by
``tools/gen_mcp_guide.py``; edit the skill, then run the tool.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

#: The folder holding the topic files.
GUIDE_DIR = Path(__file__).resolve().parent

#: The most characters the connect instructions may have (Claude Code cuts
#: longer ones).
INSTRUCTIONS_LIMIT = 2048

#: The most characters the first line of a tool's docstring may have: it is
#: the tool's one line in ``guide``.
FIRST_LINE_LIMIT = 100


@dataclass(frozen=True)
class ToolGroup:
    """A group of tools, as the instructions and ``guide`` show it.

    Attributes:
        title: The group's name.
        use: What the group's tools are for, completing "Tools to ...".
        tools: Its tools' names, in the order shown.
    """

    title: str
    use: str
    tools: tuple[str, ...]


#: Every tool wfc-mcp has, each in exactly one group.
TOOL_GROUPS: tuple[ToolGroup, ...] = (
    ToolGroup("Start", "learn the tools, see where you are and start the canvas",
              ("guide", "info", "start_canvas")),
    ToolGroup("Look up", "read what the project holds and what ran",
              ("list", "method", "status", "show_run", "view", "logs")),
    ToolGroup("The Builder", "read, check and draw the pipeline open in the canvas",
              ("builder", "check", "draw", "return_lineage", "reopen_lineage")),
    ToolGroup("Run", "run a pipeline, stop it, and keep or export its results",
              ("run", "cancel", "annotate_run", "export")),
    ToolGroup("Register", "register modules, methods, samples and envs",
              ("register_module", "register_method", "register_sample", "register_env")),
    ToolGroup("Drafts", "try a method folder before it is registered",
              ("draft_add", "draft_update", "draft_check", "draft_run", "draft_remove")),
)


@dataclass(frozen=True)
class Topic:
    """One topic of ``guide``.

    Attributes:
        title: Its heading.
        file: Its markdown file, in :data:`GUIDE_DIR`.
    """

    title: str
    file: str


#: The guide's topics, in order.
TOPICS: tuple[Topic, ...] = (
    Topic("Concepts", "concepts.md"),
    Topic("Editing the Builder", "builder.md"),
    Topic("Reading a run", "runs.md"),
    Topic("When a call fails", "failures.md"),
    Topic("More than one canvas tab", "tabs.md"),
)

_OPENING = """\
wfc (Workflow Canvas) runs analysis pipelines reproducibly: each step runs in a \
container, its result is cached by everything that went into it, and every run records \
the code, data and env that made it. These tools work on one wfc project through its \
canvas, the web page where the user builds, runs and watches pipelines.

Call guide first. It explains wfc's terms, how to edit the Builder (the canvas's \
pipeline editor), how to read a run and what to do when a call fails, with one line \
per tool.

The canvas has to be running. When a call says it is not, call start_canvas.

The order of work: draft a method and try it, then register it, then run the pipeline. \
The user shares the project with the wfc command line (wfc share).

Read the Builder before you draw: call builder, change the document it returns, and \
give draw the whole document with the stamp builder gave you. draw replaces the \
Builder's whole pipeline, and the canvas may ask the user first.
"""


def instructions() -> str:
    """The instructions sent on connect: what wfc is, the order of work, and the groups.

    Returns:
        The text, at most :data:`INSTRUCTIONS_LIMIT` characters.
    """
    groups = [f"- {group.title}, to {group.use}: {', '.join(group.tools)}"
              for group in TOOL_GROUPS]
    return "\n".join([_OPENING, "Tools:", *groups])


def first_line(description: str | None) -> str:
    """The first line of a tool's description, trimmed; empty when it has none."""
    lines = (description or "").strip().splitlines()
    return lines[0].strip() if lines else ""


def topic_text(topic: Topic) -> str:
    """A topic file's text, without the generated-file note a first line may carry."""
    text = (GUIDE_DIR / topic.file).read_text(encoding="utf-8")
    if text.startswith("<!--"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
    return text.strip()


def render_guide(descriptions: Mapping[str, str | None]) -> str:
    """The ``guide`` tool's text.

    Args:
        descriptions: Each registered tool's name and description.

    Returns:
        The instructions, each topic under its heading, then one line per
        registered tool (``- name: first line``), by group. A group's tools
        that are not registered are left out.
    """
    parts = [instructions()]
    for topic in TOPICS:
        parts.append(f"# {topic.title}\n\n{topic_text(topic)}")
    tools = ["# Tools"]
    for group in TOOL_GROUPS:
        lines = [f"- {name}: {first_line(descriptions[name])}"
                 for name in group.tools if name in descriptions]
        if lines:
            tools.append(f"\n## {group.title}\n" + "\n".join(lines))
    parts.append("\n".join(tools))
    return "\n\n".join(parts) + "\n"
