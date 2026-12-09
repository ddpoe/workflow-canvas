"""Every refusal text wfc-mcp writes itself, in one place.

Each says what failed and what to do next. The agent reads each one after
the SDK's prefix, ``Error executing tool <name>: `` (the unknown-argument
refusal, which the SDK never sees, writes the same prefix itself). A
refusal the canvas sends (its ``message``, ``reasons``, per-node
``refusals`` and ``hint``) passes through as the canvas wrote it:
:func:`canvas_refused`.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

#: The tool that starts the canvas, named by every canvas-down refusal.
START_TOOL = "start_canvas"


def no_project(reason: str) -> str:
    """No wfc project was found where wfc-mcp was started."""
    return (f"wfc-mcp has no project to work in: {reason} "
            f"Start `wfc mcp` with --project-root <your wfc project folder> "
            f"(run `wfc init` there first if it is not a project yet).")


# A failure that ends a request wfc-mcp names itself (the canvas down or not
# this project's, no answer, a dropped connection, an unexplained error, a
# passed deadline) has a fact, what failed, and the text the agent reads on
# its own: the fact, then what to do. Some have a first step too, what must
# be done before the canvas can answer again (start it; or, when something
# else answers at its address, the user's step: :func:`_users_step`). A
# start's or a wait's refusal (start_unanswered, wait_failed) writes its own
# advice after the fact: that first step, then status (:func:`_first_then`).

#: Where the user changes the canvas address. wfc-mcp reads WFC_CANVAS_URL
#: from its own environment, set in its MCP configuration and read when it
#: starts, so only the user can change it, and wfc-mcp must restart.
_URL_IN_CONFIG = "WFC_CANVAS_URL in wfc-mcp's MCP configuration"


def _on_its_own(fact: str, first: str, *, retry: bool) -> str:
    """The text read on its own: the fact, then the first step as a sentence.

    Args:
        fact: What failed.
        first: The step before anything else, lower-case.
        retry: Whether ``then try again`` follows the step (the user's step,
            which ends with the agent's own next call, has none).
    """
    then = ", then try again" if retry else ""
    return f"{fact} {first[0].upper()}{first[1:]}{then}."


def _users_step(ask: str) -> str:
    """A first step that is the user's: *ask* them, and start the canvas once they have.

    Something else answers at the canvas address. No wfc-mcp tool stops it,
    and the address is wfc-mcp's own configuration, so the agent asks the user
    and waits; its own next call comes after theirs.
    """
    return f"{ask}; when they have, call {START_TOOL}"


def _first_then(first: str, after: str) -> str:
    """*after*, with the first step before it when there is one: ``<first>; then <after>``."""
    return f"{first}; then {after}" if first else after


def canvas_down_fact(url: str, source: str) -> str:
    """What failed when nothing answers at the canvas address."""
    return f"The canvas is not running: nothing answers at {url} ({source})."


def canvas_down_first() -> str:
    """The step before anything else when the canvas is down."""
    return f"call {START_TOOL} to start the canvas"


def canvas_down(url: str, source: str) -> str:
    """Nothing answers at the canvas address."""
    return _on_its_own(canvas_down_fact(url, source), canvas_down_first(), retry=True)


def other_project_fact(url: str, theirs: str, ours: Path) -> str:
    """What failed when the canvas at the address serves a different project."""
    return f"The canvas at {url} serves the project {theirs}, not this one ({ours})."


def other_project_first(url: str, theirs: str) -> str:
    """The step before anything else when another project's canvas answers.

    That canvas is the user's to stop, and only the user can give this project
    its own port: the agent tells them and waits.
    """
    return _users_step(f"tell the user the canvas at {url} serves {theirs}: they can stop "
                       f"it, or give this project its own port with {_URL_IN_CONFIG} and "
                       f"restart wfc-mcp")


def other_project(url: str, theirs: str, ours: Path) -> str:
    """The canvas at the address serves a different project."""
    return _on_its_own(other_project_fact(url, theirs, ours),
                       other_project_first(url, theirs), retry=False)


def no_project_served_fact(url: str, ours: Path) -> str:
    """What failed when the canvas at the address serves no project."""
    return f"The canvas at {url} serves no project, so it cannot work on {ours}."


def no_project_served_first(url: str) -> str:
    """The step before anything else when a canvas serving no project answers."""
    return _users_step(f"ask the user to stop the canvas at {url}")


def no_project_served(url: str, ours: Path) -> str:
    """The canvas at the address serves no project."""
    return _on_its_own(no_project_served_fact(url, ours), no_project_served_first(url),
                       retry=False)


def not_a_canvas_fact(url: str, detail: str) -> str:
    """What failed when something answers at the address, but not a wfc canvas."""
    return (f"Something answers at {url}, but it is not a wfc canvas that says "
            f"which project it serves ({detail}).")


def not_a_canvas_first(url: str) -> str:
    """The step before anything else when something else answers at the address."""
    return _users_step(f"ask the user to stop what answers at {url}, or to point "
                       f"{_URL_IN_CONFIG} at this project's canvas and restart wfc-mcp")


def not_a_canvas(url: str, detail: str) -> str:
    """Something answers at the address, but not a wfc canvas that names its project."""
    return _on_its_own(not_a_canvas_fact(url, detail), not_a_canvas_first(url), retry=False)


def timed_out_fact(method: str, path: str, limit: float) -> str:
    """What failed when one request got no answer within its limit."""
    return f"The canvas did not answer {method} {path} within {limit:g} s."


def timed_out(method: str, path: str, limit: float, *, changes: bool) -> str:
    """One request got no answer within its limit."""
    head = timed_out_fact(method, path, limit)
    if changes:
        return (f"{head} It may still finish the change: check what it did "
                f"before you try again.")
    return f"{head} Try again; if it keeps timing out, restart the canvas."


def deadline_fact(tool: str, deadline: float, waiting_on: str | None) -> str:
    """What failed when a whole call ran past its deadline."""
    head = f"{tool} did not finish within {deadline:g} s"
    return head + (f" (it was waiting on {waiting_on})." if waiting_on else ".")


def deadline_passed(tool: str, deadline: float, waiting_on: str | None,
                    *, changes: bool) -> str:
    """A whole call ran past its deadline."""
    head = deadline_fact(tool, deadline, waiting_on)
    if changes:
        return (f"{head} The canvas may still finish the change: check what "
                f"it did before you try again.")
    return f"{head} Try again; if it keeps timing out, restart the canvas."


def connection_lost_fact(method: str, path: str) -> str:
    """What failed when the connection closed before the canvas answered."""
    return f"The connection to the canvas closed during {method} {path}."


def connection_lost(method: str, path: str, *, changes: bool) -> str:
    """The connection closed before the canvas answered."""
    head = connection_lost_fact(method, path)
    if changes:
        return (f"{head} The change may or may not have happened: check "
                f"before you try again.")
    return f"{head} Try again; if it keeps happening, call {START_TOOL}."


def canvas_refused(message: str, hint: str | None, details: Sequence[str] = ()) -> str:
    """A refusal the canvas sent, as it wrote it.

    Args:
        message: The refusal's ``message``.
        hint: Its ``hint``, when it has one.
        details: Its ``reasons`` and its per-node ``refusals``' messages that
            the message does not already hold, in the canvas's words.

    Returns:
        ``message hint`` on one line; with details, the message, one
        ``- <detail>`` line each, then the hint on its own line.
    """
    if not details:
        return f"{message} {hint}" if hint else message
    return "\n".join([message, *(f"- {d}" for d in details), *([hint] if hint else [])])


def canvas_failed_fact(method: str, path: str, status: int) -> str:
    """What failed when the canvas answered with an error it did not explain."""
    return f"The canvas answered {method} {path} with HTTP {status} and no explanation."


def canvas_failed(method: str, path: str, status: int) -> str:
    """The canvas answered with an error it did not explain."""
    return (f"{canvas_failed_fact(method, path, status)} Try again; if it repeats, "
            f"check the canvas's log.")


def unknown_arguments(tool: str, unknown: Sequence[str],
                      known: Sequence[str]) -> str:
    """A call named arguments the tool does not take (with the SDK's prefix)."""
    noun = "argument" if len(unknown) == 1 else "arguments"
    names = ", ".join(f"'{name}'" for name in unknown)
    takes = (f"{tool} takes: {', '.join(known)}." if known
             else f"{tool} takes no arguments.")
    return (f"Error executing tool {tool}: unknown {noun} {names}. {takes} "
            f"Call it again without {'it' if len(unknown) == 1 else 'them'}.")


def filters_not_for(what: str, given: Sequence[str]) -> str:
    """``list`` was given filters for a kind of thing they do not filter."""
    names = ", ".join(given)
    return (f"list filters by status, pipeline, method and sample only for runs and "
            f"pipelines, not for {what}. Call it again without {names}.")


def limit_below_one(limit: int, default: int) -> str:
    """``list`` was given a ``limit`` below 1; nothing was asked of the canvas."""
    return (f"list shows at least 1 row: limit must be 1 or more, not {limit}. Call it "
            f"again with a limit of 1 or more (the default is {default}).")


def one_id_of_two(tool: str) -> str:
    """A tool that takes a run id or a pipeline id got neither, or both."""
    return (f"{tool} takes a run id or a pipeline id: give exactly one of run_id and "
            f"pipeline_id (list with what='runs' or what='pipelines' finds them).")


def not_viewable(path: str, image_said: str, preview_said: str) -> str:
    """``view`` was asked for a file that is neither an image nor a table, JSON or text."""
    return (f"view shows images, tables, JSON and text; {path} is none of these "
            f"({image_said} {preview_said}). show_run lists the run's outputs; "
            f"export with with_outputs writes the run's outputs into a run bundle (a zip) "
            f"to open elsewhere.")


#: What the user did with a draw, by the outcome the canvas tab answered.
DRAW_OUTCOMES: dict[str, str] = {
    "loaded_without_asking": "The canvas loaded your pipeline into the Builder without "
                             "asking (the user set it to load agent drawings without asking).",
    "loaded_from_bar": "The user chose Load: your pipeline is in the Builder.",
    "overwrote_always_allow": "Your pipeline replaced the user's unsaved changes in the "
                              "Builder (the user set Always allow).",
    "dismissed": "The user chose Dismiss: the Builder is as it was.",
}


def draw_answered(outcome: str, changed: bool) -> str:
    """The notice a draw's result opens with once the user answered the bar."""
    said = DRAW_OUTCOMES.get(outcome, f"The canvas answered {outcome!r}.")
    if changed:
        said += (" The user had changed the Builder since you read it: read the "
                 "document below before you draw again.")
    return said


def draw_showing(tab: str) -> str:
    """The notice of a draw the user has not answered within the tool's wait."""
    return (f"The canvas is showing your pipeline in tab {tab} with the bar \"an agent "
            f"drew a pipeline: Load / Dismiss\", and the user has not answered yet. "
            f"Nothing changes until they do. Call builder later to see what they chose.")


def pipeline_still_running(pipeline_id: str) -> str:
    """The notice of a pipeline-id draw whose pipeline the draw route reports still running."""
    return (f"Pipeline {pipeline_id} is still running: status with {pipeline_id} follows it, "
            f"and once the drawing is loaded the canvas watches it too.")


def wait_out_of_range(tool: str, wait_seconds: float, most: float) -> str:
    """``wait_seconds`` was negative or longer than a call may wait; nothing started."""
    return (f"{tool} waits at most {most:g} s for its work to end, not {wait_seconds:g} s. "
            f"Nothing was started. Call it again with wait_seconds from 0 to {most:g}, "
            f"then follow the work with status.")


def start_unanswered(fact: str, id_: str, *, first: str = "") -> str:
    """A start that carries its own id got no answer (after one retry for a dropped connection).

    Args:
        fact: What failed, without advice of its own (or the canvas's refusal,
            as it wrote it).
        id_: The id the start carried.
        first: The step that must come before ``status`` (start the canvas;
            or the user's step, then start it), or ``""``.
    """
    advice = _first_then(first, "status with that id tells whether it started")
    return (f"{fact} It was sent with the id {id_}: {advice}. Call this tool again only if "
            f"status says no such id exists.")


def wait_failed(started: str, fact: str, id_: str, tool: str, *, first: str = "") -> str:
    """A call's wait for work it started failed.

    The canvas was down or not this project's, a request timed out or lost
    its connection or got an error, or the call's deadline passed. The one
    piece of advice is this text's: follow the work with ``status``, never
    start it again.

    Args:
        started: The notice of the start the canvas answered.
        fact: What failed during the wait, without advice of its own (or the
            canvas's refusal, as it wrote it).
        id_: The started work's id.
        tool: The tool that started it.
        first: The step that must come before ``status`` (start the canvas;
            or the user's step, then start it), or ``""``.
    """
    advice = _first_then(first, f"call status with {id_} to follow it")
    return (f"{started}\n\nThe wait for it to end failed: {fact} It had started before "
            f"that: {advice}. Do not call {tool} again.")


def still_running(what: str, id_: str, waited: float) -> str:
    """The notice of work still running when the call's wait ran out."""
    return (f"{what} {id_} is still running after {waited:g} s. Nothing is wrong: "
            f"call status with {id_} to follow it.")


def run_started(pipeline_id: str, existing: bool) -> str:
    """The notice a run's result opens with."""
    if existing:
        return (f"Pipeline {pipeline_id} was already started with this id; nothing new "
                f"started. status with {pipeline_id} tells how far it got.")
    return (f"Pipeline {pipeline_id} started. status with {pipeline_id} tells how far it "
            f"got; logs with a run id gives that run's output.")


def cancelled(what: str, id_: str, noop: bool) -> str:
    """The notice of a cancel: what it stopped, or that nothing was running."""
    if noop:
        return (f"{what} {id_} was not running any more: nothing was stopped. status "
                f"with {id_} says how it ended.")
    return f"{what} {id_} is cancelled: it was stopped."


def ended_before_stop(what: str, id_: str, state: str) -> str:
    """The notice of a cancel whose work ended on its own before the stop took effect."""
    return (f"{what} {id_} had ended ({state}) before the stop took effect: nothing "
            f"was stopped.")


def stop_asked(what: str, id_: str) -> str:
    """The notice of a cancel whose work has not ended within the canvas's wait.

    The canvas's own message, which follows it, says why and what to watch.
    """
    return f"{what} {id_} is stopping. status with {id_} follows it until it ends."


def checks_failed(tool: str, failed: Sequence[tuple[str, str | None]],
                  said: str | None = None) -> str:
    """A write whose canvas checks failed: each failed check; nothing was written.

    ``said`` is the canvas's own message for the refusal; when it is a failed
    check's text (an env-build plan's message is its first failure), that text
    is shown once, under its check.
    """
    lines = [f"- {label}: {detail}" if detail else f"- {label}" for label, detail in failed]
    tail = [said] if said and said not in {detail for _, detail in failed} else []
    return "\n".join([f"{tool} wrote nothing: the canvas's checks failed.", *lines, *tail])


def plan_to_confirm(tool: str, token: str) -> str:
    """The notice under a plan: nothing written yet, and how to apply it."""
    return (f"Nothing was written yet. To apply this plan, call {tool} again with the same "
            f"arguments and token=\"{token}\". If what it plans has changed by then, the "
            f"canvas refuses it and nothing is written: call {tool} without token for a "
            f"fresh plan.")


def registered(what: str, name: str) -> str:
    """The notice of a module or sample registered."""
    return f"{what} {name} is registered."


def exported(path: Path, size: int, replaced: bool) -> str:
    """The notice of an export written, saying when it wrote over a file already there."""
    if replaced:
        return (f"The run bundle is written to {path} ({size} bytes), over the file "
                f"that was there.")
    return f"The run bundle is written to {path} ({size} bytes)."


def annotate_nothing() -> str:
    """``annotate_run`` was given nothing to change."""
    return ("annotate_run changes a run's tags, favourite or archived mark: give at least "
            "one of tags, favorite and archived. Nothing was changed.")


def run_annotated(run_id: str, changed: Sequence[str]) -> str:
    """The notice of a run annotated: what was set."""
    return f"Run {run_id}: {'; '.join(changed)}."


def env_build_started(build_id: str, existing: bool) -> str:
    """The notice a register_env result opens with."""
    if existing:
        return (f"Env build {build_id} was already started with this id; nothing new "
                f"started. status with {build_id} tells how far it got.")
    return (f"Env build {build_id} started. status with {build_id} tells how far it got; "
            f"cancel with {build_id} stops it.")


def start_failed(url: str, code: int | None, log_path: Path, log_tail: str) -> str:
    """The canvas process ended, or never answered, after start_canvas started it."""
    what = (f"exited with code {code}" if code is not None
            else "did not answer in time")
    tail = f" Its last lines:\n{log_tail}" if log_tail else ""
    return (f"The canvas started for {url} {what}. Its log is {log_path}; fix "
            f"what it reports, then call {START_TOOL} again.{tail}")
