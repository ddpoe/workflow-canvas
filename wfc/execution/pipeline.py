"""``run_pipeline``: the one entry point that runs a pipeline document.

Substitute the document's variables and load it through the composer; refuse
the launch, in the git readiness check's own words, when the project's git
tree cannot be run from (uncommitted changes to tracked files among the
reasons); refuse
the whole pipeline, in one message and before any run row, if a named
sample's content is in neither the local cache nor the archive; make every
image the nodes run runnable (an image the Docker daemon lacks is pulled
once by its recorded registry digest and checked, or the pipeline is
refused, again before any run row); check the binds a step's container
sees (Environments starts one short container from the image of the first
step the launch dispatches, with a step's binds, and the launch is refused,
before any run row, when the project or the cache comes up empty inside it);
prepare the launch (the pipeline id, the log directories, the frozen
documents); start the push worker; hand the loaded pipeline to the engine
(Orchestration's ``invoke_engine``); then close the run: on a non-zero exit
the failure sequence raises the engine's message, otherwise the success
sequence writes the cancelled rows, archives and drains. An interrupt
(Ctrl-C) cuts the close short: Environments is asked to stop every container
carrying this project's and the pipeline's labels, the interrupt goes on
unchanged, and the pipeline record stays for the recovery.

The ``run-pipeline`` verb, the canvas server and the test harness all call
this one function. It returns nothing on success and raises
``RuntimeError`` on failure.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from axiom_annotations import AutoStep, Step, task, workflow

# Environments' package exports (the interrupt's container stop).
from ..environments import container_labels, stop_containers

# Re-exported for init's ignore list (init may not import the engine layer).
from ..orchestration import ENGINE_STATE_DIR_NAME as ENGINE_STATE_DIR_NAME

# From their defining modules, so the AutoStep edges resolve.
from ..orchestration.engine import invoke_engine
from ..persistence import get_session, require_project_root
from ..registration.sample_health import preflight_sample_content
from ..storage.lock_file import process_identity
from .composer import LoadedPipeline, load_pipeline_from_document
from .lifecycle import (
    PushWorker,
    finish_failed,
    finish_succeeded,
    pipeline_summary,
    prepare_launch,
    start_push_worker,
    stop_push_worker,
)
from .node_env import preflight_pipeline_envs
from .pipeline_outcome import (
    CANCELLED_BEFORE_LAUNCH_REASON,
    discard_pipeline_launch,
    refuse_recorded_launch,
    store_pipeline_outcome,
)
from .pipeline_record import (
    ENTRY_POINT_CLI,
    PipelineRecordError,
    cancel_requested,
    read_pipeline_record,
    record_engine,
    remove_pipeline_record,
    wait_for_pipeline_record,
    write_pipeline_record,
)
from .prepare import (
    FilledDefaults,
    filled_defaults,
    prepare_document,
    read_pipeline_document,
    unpinned_resolutions,
)
from .recovery import (
    KillOutcome,
    close_out_lock,
    engine_start,
    kill_process_tree,
    release_idle_engine_lock,
)
from .validation import draft_node_notices

#: The longest a value is shown in the declared-defaults line before it is cut.
_DEFAULT_VALUE_WIDTH = 60

#: How many times the engine's identity is written into the pipeline record
#: before the engine is stopped for want of it, and the wait between tries.
_ENGINE_RECORD_TRIES = 3
_ENGINE_RECORD_RETRY_SECONDS = 0.1


class BindsNotVisibleError(RuntimeError):
    """A launch's container saw a bind empty; nothing was launched or recorded.

    The message names the bind that came up empty, its host path, and
    points to ``wfc doctor``.
    """


class GitNotReadyError(RuntimeError):
    """The project's git tree cannot be run from; nothing was launched or recorded.

    The message is the git readiness check's own message and fix hint.
    """


@task(purpose="The launch's git check: ask the git readiness check once and "
              "refuse the launch on any fail of it (no git, no repository, no "
              "commit, uncommitted changes to tracked files, or a git status "
              "that failed), in the check's own message and fix hint",
      inputs="project root",
      outputs="nothing, or GitNotReadyError carrying the check's message and "
              "fix hint",
      critical="runs before anything is recorded or pulled; untracked files "
               "do not block; the claim's own check stays as the backstop")
def refuse_unready_git(root: Path | str) -> None:
    """Refuse a launch from a tree the git readiness check fails.

    Args:
        root: The project root.

    Raises:
        GitNotReadyError: The check's status is ``fail``, for any of its
            five reasons (the fifth: ``git status`` itself failed).
    """
    # Through the module, so the one rule is the one doctor and the canvas ask.
    from . import readiness

    check = readiness.check_git(root)
    if check.status == "fail":
        raise GitNotReadyError(" ".join(
            part for part in (check.message, check.fix_hint) if part))


def launch_image(refs: dict[tuple[str, str], str], document: dict,
                 root: Path) -> str | None:
    """The image of the first step a launch will dispatch, for the bind check.

    Args:
        refs: The refs the env preflight resolved, in document order.
        document: The substituted pipeline document.
        root: The project root.

    Returns:
        The first registered step's ref; for an all-draft pipeline its first
        draft's env image (made runnable by the draft preflight); ``None``
        when no step runs in a container.
    """
    for ref in refs.values():
        return ref
    from ..environments import version_run_ref
    from ..graph import is_draft_node
    from ..registration import read_draft
    from .node_env import resolve_node_env

    for node in document.get("nodes") or []:
        if not (isinstance(node, dict) and is_draft_node(node)):
            continue
        pointer = read_draft(str(node.get("module")), str(node.get("method")), root)
        env = resolve_node_env(str(((pointer.contract if pointer else None) or {})
                                   .get("env") or ""), root)
        if env.record is not None:
            return version_run_ref(env.name, env.record.env_fingerprint, root,
                                   image=env.record.container)
    return None


@task(purpose="The launch's bind check: ask Environments to start one short "
              "container from the launch's image with a step's binds and "
              "refuse the launch when the project or the cache comes up empty "
              "inside it; a check that cannot run prints one note and the "
              "launch goes on",
      inputs="project root, the image of the first step the launch dispatches",
      outputs="nothing, or BindsNotVisibleError naming the bind and wfc doctor",
      critical="runs before anything is recorded; a passing check prints "
               "nothing")
def refuse_unseen_binds(root: Path | str, image_ref: str | None) -> None:
    """Refuse a launch whose container would see the project or cache empty.

    Args:
        root: The project root.
        image_ref: The image the launch runs first; ``None`` (no step runs in
            a container) checks nothing.

    Raises:
        BindsNotVisibleError: A bind came up empty inside the container.
    """
    if image_ref is None:
        return
    from .. import layout
    from ..environments import (
        BIND_EMPTY,
        BIND_NOT_RUN,
        check_binds,
        host_bind_expectations,
    )

    root = Path(root)
    cache = layout.dvc_cache_dir(root)
    verdict = check_binds(image_ref, root, cache, host_bind_expectations(root, cache))
    if verdict.outcome == BIND_NOT_RUN:
        print(f"Note: could not check that a step's container sees the project "
              f"({verdict.detail}); the launch goes on.", file=sys.stderr)
    elif verdict.outcome == BIND_EMPTY:
        raise BindsNotVisibleError(
            f"A step's container would see an empty folder: the bind of "
            f"{verdict.host} at {verdict.container} came up empty "
            f"({verdict.detail}). Nothing was launched. Run `wfc doctor` to "
            f"see why and what to do.")


def _defaults_line(entry: FilledDefaults) -> str:
    """The run-pipeline line naming the declared defaults one node or variant runs.

    Args:
        entry: One node's, or one variant's, filled defaults.

    Returns:
        ``[run_pipeline] node '<id>'[ variant '<v>'] (<module>/<method>) runs
        declared defaults: name=<value>, ...``, each value as compact JSON
        cut at 60 characters with an ellipsis.
    """
    shown = []
    for name, value in entry.values.items():
        text = json.dumps(value, separators=(",", ":"))
        if len(text) > _DEFAULT_VALUE_WIDTH:
            text = text[:_DEFAULT_VALUE_WIDTH] + "\u2026"
        shown.append(f"{name}={text}")
    variant = f" variant '{entry.variant}'" if entry.variant is not None else ""
    return (f"[run_pipeline] node '{entry.node_id}'{variant} "
            f"({entry.module}/{entry.method}) runs declared defaults: "
            + ", ".join(shown))


#: Seconds a detached pipeline's process waits for the record the process
#: that started it writes just after starting it.
_RESERVATION_WAIT_SECONDS = 10.0


def _on_record_before_launch(project_root: str | None, pipeline_id: str | None,
                             wait: bool = False) -> bool:
    """Whether a pipeline was put on record before its launch got to it.

    ``run-pipeline --detach`` does that for the process it starts
    (``reserve_pipeline_record``), just after starting it; a fresh launch has
    no record yet.

    Args:
        project_root: The root the launch was given, or None.
        pipeline_id: The id the launch was given, or None.
        wait: Whether the record is expected (the detached process): it is
            waited for, a few seconds at most, rather than missed.

    Returns:
        True when both are given and the pipeline has a record now.
    """
    if project_root is None or pipeline_id is None:
        return False
    if wait:
        return wait_for_pipeline_record(project_root, pipeline_id,
                                        _RESERVATION_WAIT_SECONDS) is not None
    try:
        return read_pipeline_record(project_root, pipeline_id) is not None
    except PipelineRecordError:
        return False


def _end_reserved_launch(project_root: str, pipeline_id: str, reason: str, *,
                         cancelled: bool = False) -> None:
    """End a pipeline on record before its launch that never launched.

    Its launch's checks refused it, or a cancel was asked first. Best-effort:
    a failure is printed, and the caller raises all the same.

    Args:
        project_root: The project root.
        pipeline_id: The pipeline.
        reason: Why it ended.
        cancelled: Whether a cancel ended it.
    """
    try:
        refuse_recorded_launch(project_root, pipeline_id, reason, cancelled=cancelled)
    except Exception as exc:  # noqa: BLE001 - the caller's error is what is raised
        print(f"[run_pipeline] could not record that pipeline {pipeline_id} "
              f"ended before its launch: {exc}", file=sys.stderr)


def _stop_if_cancelled_before_launch(project_root: str, pipeline_id: str) -> None:
    """End a pipeline on record whose cancel was asked before its launch.

    Read before the checks and again after them, so a cancelled detached
    pipeline pulls no image and starts no engine.

    Args:
        project_root: The project root.
        pipeline_id: The pipeline, on record.

    Raises:
        RuntimeError: The record's cancel flag is set: the pipeline was
            stored ``cancelled`` and its record removed; nothing started.
    """
    if not cancel_requested(project_root, pipeline_id):
        return
    _end_reserved_launch(project_root, pipeline_id, CANCELLED_BEFORE_LAUNCH_REASON,
                         cancelled=True)
    raise RuntimeError(f"Pipeline {pipeline_id} was cancelled before its launch: "
                       f"nothing was started.")


@dataclass(frozen=True)
class CheckedLaunch:
    """A pipeline document every pre-launch check passed.

    Attributes:
        project_root: The process's project root, as the launch uses it.
        document: The document as read (variables and ``{$var}`` refs intact).
        substituted: The prepared document the steps run.
        loaded: The loaded pipeline and its sample hashes.
    """

    project_root: str
    document: dict
    substituted: dict
    loaded: LoadedPipeline


@workflow(
    purpose="Every check a pipeline passes before it is launched, launching "
            "nothing: read, prepare and load the document, refuse a git tree "
            "that cannot be run from, refuse samples whose content is "
            "unreachable, make every env runnable, run the draft preflight "
            "and check the binds a step's container sees",
    inputs="Pipeline JSON path, project root, the pipeline id when one is fixed",
    outputs="CheckedLaunch; raises the refusal of the first check that fails",
    critical="Writes no run row, no record and no frozen document; run_pipeline "
             "calls it first, and `run-pipeline --detach` calls it in the "
             "terminal's process before it detaches",
)
def check_launch(
    pipeline_path: str,
    project_root: str | None = None,
    pipeline_id: str | None = None,
) -> CheckedLaunch:
    """Run every pre-launch check of a pipeline document, launching nothing.

    The checks ``run_pipeline`` makes before it prepares the launch, in the
    same order and with the same refusals (see ``run_pipeline``'s Raises,
    every one but ``PipelineRecordError`` and the engine's failure). The
    lines naming unpinned nodes, draft nodes and filled defaults print here.

    Args:
        pipeline_path: Path to the pipeline JSON file.
        project_root: Root of the wfc project; defaults to the process's
            project root, and when given must be that root.
        pipeline_id: The pipeline's id when it is already fixed (the draft
            preflight reads it); None otherwise.

    Returns:
        The checked document, ready for ``prepare_launch``.
    """
    # One project per process: a root that is not the process's project
    # (whose database every read and write below uses) is refused.
    _bound_root = require_project_root(project_root or None)
    _project_root = str(_bound_root.resolve() if project_root else _bound_root)

    口 = Step(step_num=1, name="Prepare, then load",
             purpose="Prepare the document as the canvas does -- resolve its "
                     "{$var} refs to literals, validate it, enrich a sparse "
                     "document against the registered contracts and pin every "
                     "method node to the version it runs, filling every "
                     "declared default it leaves out -- and print one line "
                     "per node the document left unpinned, naming the version "
                     "it resolved, one per node that runs its method's draft, "
                     "naming the draft's folder (a WARNING naming the newest "
                     "registered version when there is one), and one per node "
                     "or param_sets variant that "
                     "runs declared defaults, naming each and its value; first "
                     "(substitution is the caller's obligation, not a load "
                     "step: an unknown name fails here, before anything is "
                     "scheduled), then load the substituted document through "
                     "Execution's composer (references, contract map and "
                     "sample hashes fetched in one session, Graph load pure); "
                     "an unreachable database fails here, before the launch")
    _document = read_pipeline_document(pipeline_path)
    _substituted = prepare_document(_document)
    # The version each node the document left unpinned resolved to; the
    # canvas's frozen copy is pinned throughout, so its path prints none.
    for _resolved in unpinned_resolutions(_document, _substituted):
        print(f"[run_pipeline] node '{_resolved.node_id}' "
              f"({_resolved.module}/{_resolved.method}) is not pinned: "
              f"runs v{_resolved.label}, the newest version")
    # Each node that runs a draft; a draft that cannot be read prints none
    # (the draft preflight refuses it).
    for _notice in draft_node_notices(_substituted, _bound_root):
        print(f"[run_pipeline] {'WARNING: ' if _notice.is_warning else ''}"
              f"{_notice.text}")
    # The declared defaults preparation filled, where they run; an already
    # filled document (the canvas's frozen copy) prints none.
    for _filled in filled_defaults(_document, _substituted):
        print(_defaults_line(_filled))
    loaded = load_pipeline_from_document(_substituted)

    口 = AutoStep(step_num=2, name="Refuse a git tree that cannot be run from")
    refuse_unready_git(_project_root)

    口 = Step(step_num=3, name="Refuse samples whose content is unreachable",
             purpose="Place every named sample in the local-cache x "
                     "push_status table (no network I/O) and refuse the whole "
                     "pipeline in one message, naming every offender and its "
                     "re-registration command, when any sample's content is "
                     "in neither the local cache nor the archive",
             inputs="The loaded pipeline's sample names",
             outputs="Nothing, or UnreachableSampleError",
             critical="runs before prepare_launch, so the refusal lands "
                      "before any run row is written; a local miss on a "
                      "pushed row is the documented cold start and is "
                      "silent, because the emitted restore rule pulls it")
    with get_session() as _preflight_session:
        preflight_sample_content(
            loaded.pipeline.samples, _preflight_session, _project_root,
        )

    口 = Step(step_num=4, name="Make every env runnable",
             purpose="Ask Environments' run-time rule once per distinct "
                     "image the pipeline's nodes run (each node's method "
                     "version's recorded image): present, else pulled once "
                     "by its recorded digest and its content checked, else "
                     "the pipeline is refused naming the command that "
                     "recreates the env and wfc register-method; a draft "
                     "node runs its env's current image, made runnable here "
                     "too, after the draft preflight reads each draft again "
                     "(its method.yaml stored on the pointer, no Update "
                     "needed); a draft whose check fails, whose params or "
                     "links no longer match the contract read now, or whose "
                     "draft run is still running refuses the pipeline naming "
                     "every reason",
             inputs="The loaded pipeline's steps' modules and methods",
             outputs="Nothing, EnvNotRunnableError or DraftLaunchRefusedError",
             critical="runs before prepare_launch, so a refusal lands "
                      "before any run row is written and the pull happens "
                      "once, before the engine starts; nothing is built, and "
                      "the nodes' own run-step never pulls")
    from ..graph import document_node as _document_node
    _refs = preflight_pipeline_envs(
        [(step.module_name, step.method_name,
          (_document_node(_substituted, step.node_id) or {}).get("version") or None)
         for step in loaded.pipeline.steps],
        _project_root,
    )
    from .draft import preflight_drafts as _preflight_drafts
    _preflight_drafts(_substituted, _project_root, pipeline_id=pipeline_id)

    # The image of the first step the launch dispatches: the first ref the
    # env preflight resolved, or an all-draft pipeline's draft image.
    _first_image = launch_image(_refs, _substituted, Path(_project_root))
    口 = AutoStep(step_num=5, name="Check the binds a step's container sees")
    refuse_unseen_binds(_project_root, _first_image)

    return CheckedLaunch(project_root=_project_root, document=_document,
                         substituted=_substituted, loaded=loaded)


@workflow(
    purpose="Run a pipeline document end to end: substitute and load, refuse "
            "a git tree that cannot be run from, refuse "
            "samples whose content is unreachable, make every env runnable, "
            "check the binds a step's container sees, prepare the launch, "
            "start the push worker, hand the pipeline to the engine (first "
            "releasing an engine lock nothing holds), close the run, and "
            "release the lock the engine left; on an interrupt, stop the "
            "pipeline's containers instead of closing it. A pipeline put on "
            "record before its launch (`run-pipeline --detach`) ends "
            "cancelled before its checks, or after them, when a cancel was "
            "asked first; failed with the reason kept when its checks refuse "
            "it; and an engine started after its cancel is stopped",
    inputs="Pipeline JSON path, project root, cores, the launch switches, the "
           "canvas's callbacks, whether the pipeline is put on record for this "
           "process",
    outputs="Completed pipeline; all run rows written to DB. Raises on failure",
    critical="An interrupt (Ctrl-C, SystemExit) propagates unchanged and "
             "leaves the pipeline record for the recovery; its container "
             "stop is bounded and best-effort, always by the project's label "
             "as well as the pipeline's. A cancelled detached pipeline pulls "
             "no image and starts no engine when its cancel came first",
)
def run_pipeline(
    pipeline_path: str,
    project_root: str | None = None,
    cores: int = 4,
    snakefile_path: str | None = None,
    pipeline_id: str | None = None,
    capture_output: bool = False,
    archive: bool = True,
    keep_going: bool = False,
    process_registry=None,
    is_cancelled=None,
    archive_progress_fn=None,
    entry_point: str = ENTRY_POINT_CLI,
    reserved: bool = False,
) -> None:
    """Run a pipeline JSON: load it, run the engine over it, close the run.

    This is the single entry-point the GUI (or any caller) uses to execute a
    pipeline.  It handles Snakefile generation and the Snakemake invocation
    internally -- callers never need to touch snakemake directly.

    After successful pipeline completion, an archive pass hashes and caches
    all un-archived outputs (deferred archiving).  Controlled by the
    ``archive`` parameter (default: True).

    Args:
        pipeline_path: Path to the pipeline JSON file.
        project_root: Root of the wfc project (git repo with method commits).
            Defaults to the process's project root; when given it must
            be that root (any spelling that resolves to it).
        cores: Number of Snakemake cores (default: 4).
        snakefile_path: Where to write the generated Snakefile.  Defaults to
            the pipeline's log directory
            (``<project_root>/.wfc/runs/pipelines/<pipeline_id>/Snakefile``).
        pipeline_id: Optional caller-provided pipeline ID.  When provided,
            this ID is used instead of generating a new UUID.  This ensures
            the canvas server and run_pipeline share the same ID for status
            tracking.  When omitted (CLI usage), a new UUID is generated.
        capture_output: When True, redirect stdout/stderr to log files in the
            pipeline log directory (used by the canvas server for log capture).
            When False (default, CLI usage), leave stdout/stderr connected to
            the terminal.
        archive: When True (default), run the deferred archive pass after
            successful pipeline completion.  When False, leave outputs
            un-archived (content_hash=NULL).
        keep_going: When True, pass ``--keep-going`` to Snakemake so a
            failure in one job doesn't cancel jobs that have no dependency
            on the failed one.  Useful for fan-out pipelines where each
            sample is independent: one bad sample still lets the others
            complete.  Default False (Snakemake's default fail-fast).
        process_registry: Optional callback handed the live engine process
            (the canvas server's cancel handle).
        is_cancelled: Optional probe the endings consult; when it answers
            True the cancel handler owns row state.
        archive_progress_fn: Optional callback forwarded to
            ``archive_outputs`` during the end-of-run archive pass, called
            per file with (run_id, output_name, status) -- see
            ``wfc.storage.archive_outputs``.  Lets an in-process caller
            (the canvas server) observe auto-archive progress.  When None
            (default, CLI usage), progress is only printed.
        entry_point: What started the pipeline, kept in its pipeline
            record: ``cli`` (default; the ``run-pipeline`` verb and any
            headless caller) or ``canvas``.
        reserved: Whether the process that started this one puts the
            pipeline on record for it (``run-pipeline --detach``'s own
            process): that record is waited for, a few seconds at most.

    A pipeline on record before its launch is ended without launching when
    its record's cancel flag is set before the checks or after them: stored
    ``cancelled``, its record removed, ``RuntimeError`` raised. When its
    checks refuse it, it is stored ``failed`` with the reason kept.

    While it runs the pipeline, from the launch until its end steps are
    done, the pipeline has a record in its run dir naming this process as
    its owner, the engine once it starts, and a cancel flag another process
    may set; the flag counts as a cancel exactly as ``is_cancelled``
    answering True does. The record is removed on every ending except an
    interrupt (``KeyboardInterrupt``, ``SystemExit``): that leaves it in
    place, so once this process is gone the recovery judges the pipeline
    dead and its close-out writes the rows the end steps did not. The
    removal takes the close-out lock, which a cancel holds from before it
    kills the engine until it has cancelled the running rows: while a
    cancel is under way the removal waits for it, so the record and its
    cancel request are there for as long as a row of the pipeline is still
    running. When a cancel was requested, the pipeline summary is printed
    under the same lock, so it counts the rows as the cancel left them.

    The engine keeps a lock in the project while it works, and an engine
    that is stopped may leave it behind. Before the engine is started, a
    lock found in the project is released when no engine is running there;
    one that may still be in use is left alone, one line says who is
    running, and the engine is started all the same. After the record is
    removed, still under the close-out lock, a lock this pipeline's engine
    left is released in the same way. An interrupt skips that: the
    recovery's close-out releases it.

    An interrupt also asks Environments to stop every container carrying
    this project's label and the pipeline's label: Docker does not stop a
    step container when its client goes. The stop is bounded and
    best-effort; one that cannot finish prints one line, naming no Docker
    command, and the interrupt goes on unchanged. A container the engine
    starts after the stop is a leftover for ``wfc prune-envs``.

    Before the launch is prepared, the bind check starts one short container
    from the image of the first step the launch dispatches, with a step's
    binds, and refuses the launch when the project or the cache comes up
    empty inside it (``BindsNotVisibleError``, below).

    The push worker started for the pipeline is not left running on any
    ending: one no ending drained (an engine or an archive pass that raised)
    is drained on the way out, and every one gets a few seconds to finish
    its last tick.

    Returns:
        Nothing.  Returning is the statement that every scheduled job ran
        to completion.

    Raises:
        RuntimeError: The engine exited non-zero.  The message names the
            engine, the exit code and the log directory, and carries the
            captured stderr when output was captured.
        PipelineRecordError: The pipeline record could not be written.
            Raised after ``prepare_launch`` and before the engine starts, so
            no run row was written; or, once the engine started, its
            identity could not be written into the record after a few tries,
            so the engine was stopped (no other process could have found it
            to cancel it) and the pipeline closed as an engine failure, the
            message naming the engine and whether the stop succeeded.  (A
            ``RuntimeError``.)
        PipelineDocumentError: The preparation or the load refuses the
            document: the file is missing or is not a JSON object, a
            variable is undeclared, ``param_sets`` is not a mapping, a
            method is not registered, the validator refuses it
            (``PipelineRefusedError``) or Graph's load does; the message
            names the node and the field where it has one. Raised before
            ``prepare_launch``, so no run row was written.  (A
            ``ValueError``.)
        GitNotReadyError: The git readiness check fails for the project:
            git is not installed, the project is not a repository, it has
            no commit, tracked files have uncommitted changes (untracked
            files do not block), or ``git status`` itself failed. Raised
            once the document is loaded and
            before the sample, env and draft preflights, so no run row,
            pipeline entry or frozen document was written and no image was
            pulled; the message is the check's own message and fix hint.
            (A ``RuntimeError``.)
        UnreachableSampleError: One or more of the pipeline's samples name
            content that is in neither the local cache nor the archive.
            Raised before ``prepare_launch``, so no run row was written;
            the message names every offender and its re-registration
            command.  (A ``ValueError``.)
        EnvNotRunnableError: An image the nodes run is not on this machine
            and cannot be pulled and checked (never pushed, the pull failed,
            or the pulled content renders another env fingerprint), or
            Docker does not answer.  Raised before ``prepare_launch``, so no
            run row was written; the message names the version, the env and
            the commands that recreate it.  (A ``RuntimeError``.)
        BindsNotVisibleError: The bind check's container, started from the
            image of the first step the launch dispatches with a step's
            binds, saw the project or the cache empty. Raised before
            ``prepare_launch``, so no run row or frozen document was written;
            the message names the bind and points to ``wfc doctor``. A check
            that cannot run prints one note and the launch goes on.  (A
            ``RuntimeError``.)
        DatabaseUnreachableError: The composer could not reach the project
            database; nothing was launched.
        ProjectMismatchError: ``project_root`` is not the process's
            project root; the message names both. Nothing was read or
            written.  (A ``RuntimeError``.)
    """
    # A pipeline `run-pipeline --detach` put on record for this process (it
    # writes the record just after starting it, so it is waited for): a
    # cancel asked meanwhile ends it cancelled before any check or image
    # pull, and again after them; a refusal at the checks ends it failed,
    # with the reason kept, so the id it printed never dangles.
    _reserved = _on_record_before_launch(project_root, pipeline_id, wait=reserved)
    if _reserved:
        _stop_if_cancelled_before_launch(str(project_root), str(pipeline_id))
    try:
        口 = AutoStep(step_num=1, name="Check the pipeline can launch")
        _checked = check_launch(pipeline_path, project_root, pipeline_id)
    except Exception as _refusal:
        if _reserved:
            _end_reserved_launch(str(project_root), str(pipeline_id),
                                 str(_refusal) or _refusal.__class__.__name__)
        raise
    if _reserved:
        _stop_if_cancelled_before_launch(str(project_root), str(pipeline_id))
    _project_root = _checked.project_root
    _document, _substituted = _checked.document, _checked.substituted
    loaded = _checked.loaded

    口 = AutoStep(step_num=2, name="Prepare the launch")
    _launch = prepare_launch(
        Path(_project_root), Path(pipeline_path), _document, _substituted, pipeline_id,
    )

    口 = Step(step_num=3, name="Record the pipeline",
             purpose="Write the pipeline record into the pipeline run dir: the "
                     "pipeline id, the entry point, this process as the owner "
                     "(pid and creation time), no engine yet, no cancel. When "
                     "the engine process starts, its pid and creation time go "
                     "into the record before the caller's registry gets it "
                     "(the write tried a few times; an engine still not on "
                     "record is stopped and the pipeline refused with "
                     "PipelineRecordError); "
                     "the endings read a cancel from the caller's probe or the "
                     "record's flag; the record is removed after the end "
                     "steps, under the close-out lock (so after a cancel "
                     "under way has cancelled the running rows), on every "
                     "ending but an interrupt (Ctrl-C, SystemExit), which "
                     "leaves it for the recovery to close the pipeline out",
             outputs="The record, or PipelineRecordError",
             critical="A record that cannot be written refuses the pipeline "
                      "here, before the push worker and the engine start and "
                      "before any run row: a pipeline never runs unrecorded; "
                      "the launch's pipeline_runs row is then removed")
    try:
        write_pipeline_record(_project_root, _launch.pipeline_id, entry_point)
    except PipelineRecordError as _record_exc:
        # Nothing ran: the launch's pipeline_runs row goes with it.
        discard_pipeline_launch(_launch.pipeline_id)
        raise PipelineRecordError(
            f"{_record_exc}; the pipeline was not started") from _record_exc

    # The message of an engine that could not be put on record and was
    # stopped for it; None while the record names the engine.
    _unrecorded: list[str] = []

    def _on_engine_started(proc) -> None:
        # Name the engine in the record first, so a canceller in another
        # process can find it, then hand it to the caller's registry. An
        # engine no other process could find is not left running: the write
        # is tried again, and an engine still unrecorded is stopped: the
        # pipeline then ends refused (PipelineRecordError), as a failed first
        # write of the record refuses it.
        _engine_pid = int(proc.pid)
        _last_exc: Exception | None = None
        for _attempt in range(_ENGINE_RECORD_TRIES):
            try:
                record_engine(_project_root, _launch.pipeline_id, _engine_pid)
                _last_exc = None
                break
            except Exception as _engine_exc:
                _last_exc = _engine_exc
                if _attempt + 1 < _ENGINE_RECORD_TRIES:
                    time.sleep(_ENGINE_RECORD_RETRY_SECONDS)
        if _last_exc is not None:
            _killed = kill_process_tree(process_identity(_engine_pid))
            _stopped = ("the pipeline was stopped" if _killed is not KillOutcome.REFUSED
                        else f"stopping it failed, so the engine (pid {_engine_pid}) "
                             f"may still be running")
            _unrecorded.append(
                f"could not record the engine (pid {_engine_pid}) in the pipeline "
                f"record, so no other process could stop it: {_last_exc}; {_stopped}")
            print(f"[run_pipeline] {_unrecorded[0]}", file=sys.stderr)
        elif cancel_requested(_project_root, _launch.pipeline_id):
            # A cancel from another process asked before the engine was on
            # record found no engine to stop (a detached run cancelled as it
            # starts): stop it now; the endings read the record's flag and
            # walk with the user's reason.
            kill_process_tree(process_identity(_engine_pid))
        if process_registry is not None:
            process_registry(proc)

    def _cancelled() -> bool:
        # The caller's probe, or the record's flag a canceller set.
        if is_cancelled is not None and is_cancelled():
            return True
        return cancel_requested(_project_root, _launch.pipeline_id)

    _interrupted = False
    _push: PushWorker | None = None
    try:
        口 = AutoStep(step_num=4, name="Start the push worker")
        _push = start_push_worker(Path(_project_root))

        def _engine_start(_engine_file: Path):
            # The engine starts under the project-wide engine-start lock,
            # after a lock a dead engine left in the project is released;
            # a lock something may still hold is left to the engine.
            return engine_start(_project_root, _launch.pipeline_id)

        口 = AutoStep(step_num=5, name="Hand the pipeline to the engine")
        outcome = invoke_engine(
            loaded.pipeline, _project_root,
            pipeline_id=_launch.pipeline_id, log_dir=_launch.log_dir,
            frozen_doc=_launch.frozen_doc, sample_hashes=loaded.sample_hashes,
            cores=cores, snakefile_path=snakefile_path, capture_output=capture_output,
            keep_going=keep_going, process_registry=_on_engine_started,
            start_guard=_engine_start,
        )

        口 = Step(step_num=6, name="Close the run",
                 purpose="On a non-zero exit the failure sequence raises the "
                         "engine's message (once, with the outcome); otherwise the "
                         "success sequence writes the cancelled rows (both stamp "
                         "the launch's document hash on them), runs the "
                         "archive pass and drains the push worker. Both remove "
                         "the samples the pipeline restored, with their readiness "
                         "sentinels, unless another pipeline holds them (after "
                         "the archive pass on success); best-effort, a failure "
                         "is printed. Both read a cancel from the caller's probe "
                         "or from the record's flag",
                 critical="finish_failed never returns, so finish_succeeded is "
                          "the success path only")
        try:
            if outcome.exit_code != 0 and _unrecorded:
                # The engine was stopped because it could not be put on
                # record: the pipeline is refused, in that message.
                outcome = outcome._replace(message=_unrecorded[0])
                try:
                    finish_failed(_launch.pipeline_id, _project_root, outcome, _push,
                                  _cancelled, pipeline_doc_hash=_launch.pipeline_doc_hash)
                except RuntimeError as _failed:
                    raise PipelineRecordError(str(_failed)) from _failed
            if outcome.exit_code != 0:
                finish_failed(_launch.pipeline_id, _project_root, outcome, _push,
                              _cancelled, pipeline_doc_hash=_launch.pipeline_doc_hash)
            finish_succeeded(
                _launch.pipeline_id, _project_root, _push, _cancelled,
                archive=archive, archive_progress_fn=archive_progress_fn,
                pipeline_doc_hash=_launch.pipeline_doc_hash,
            )
        finally:
            口 = Step(step_num=7, name="Print the pipeline summary",
                     purpose="Count the pipeline's run rows and print the summary, "
                             "on both paths, after the pipeline-end walk has "
                             "written its failed and cancelled rows -- the same "
                             "rows the canvas status route reads. When a cancel "
                             "was requested, take the close-out lock first: the "
                             "cancel holds it until it has cancelled the running "
                             "rows, so the summary counts the settled rows",
                     critical="Best-effort: a summary that cannot be read never "
                              "replaces the pipeline's own failure")
            try:
                if _cancelled():
                    with close_out_lock(_project_root, _launch.pipeline_id):
                        pipeline_summary(_launch.pipeline_id)
                else:
                    pipeline_summary(_launch.pipeline_id)
            except Exception as _summary_exc:
                print(f"[run_pipeline] pipeline summary failed: {_summary_exc}")
    except BaseException as _ending:
        # An interrupt (Ctrl-C, SystemExit) cuts the end steps short: the
        # record stays, so once this process is gone the recovery judges
        # the pipeline dead and its close-out writes the missing rows.
        _interrupted = not isinstance(_ending, Exception)
        if _interrupted:
            # A step container outlives the engine that started it: Docker
            # does not stop it when its client goes. Stop what carries this
            # project's and this pipeline's labels, then let the interrupt
            # through as it was.
            _labels = container_labels(_project_root, pipeline_id=_launch.pipeline_id)
            口 = AutoStep(step_num=8, name="Stop the pipeline's containers")
            _stopped = stop_containers(_labels)
            if _stopped.error is not None:
                print(f"[run_pipeline] pipeline {_launch.pipeline_id}'s containers "
                      f"may still be running: {_stopped.error}", file=sys.stderr)
        raise
    finally:
        if not _interrupted:
            # Under the close-out lock, which a cancel holds from before it
            # kills the engine until it has cancelled the running rows: the
            # record, and the cancel request on it, stays until then, so the
            # engine's failure handler never finds a cancelled pipeline with
            # a running row and no record.
            try:
                with close_out_lock(_project_root, _launch.pipeline_id):
                    口 = AutoStep(step_num=9, name="Remove the pipeline record, "
                                                   "unless an interrupt cut the "
                                                   "end steps short, once no "
                                                   "cancel is under way")
                    remove_pipeline_record(_project_root, _launch.pipeline_id)
                    # A killed engine (a cancel) leaves its lock in the
                    # project. Best-effort: a failure is printed inside.
                    口 = AutoStep(step_num=10, name="Remove the lock files "
                                                   "that name only pipelines "
                                                   "on record here as gone")
                    release_idle_engine_lock(_project_root)
            except Exception as _remove_exc:
                print(f"[run_pipeline] could not remove the pipeline record: "
                      f"{_remove_exc}", file=sys.stderr)
            try:
                口 = AutoStep(step_num=11, name="Store the pipeline's status and "
                                               "end once the record is gone")
                store_pipeline_outcome(_project_root, _launch.pipeline_id)
            except Exception as _store_exc:
                print(f"[run_pipeline] could not store the pipeline's status: "
                      f"{_store_exc}", file=sys.stderr)
        if _push is not None:
            口 = Step(step_num=12, name="Stop the push worker the endings did not",
                     purpose="On every ending, stop a push worker still "
                             "running: an engine or an archive pass that "
                             "raised reached no drain, so drain it here (not "
                             "waiting on the push tail after an interrupt), "
                             "then give the thread a few seconds to finish its "
                             "last tick, a cancel's included",
                     critical="A worker left running ticks on the process "
                              "engine forever and writes push state into "
                              "whatever database that engine is rebound to; "
                              "best-effort, a failure is printed")
            try:
                stop_push_worker(_push, cancel=_interrupted)
            except Exception as _stop_exc:
                print(f"[run_pipeline] could not stop the push worker: "
                      f"{_stop_exc}", file=sys.stderr)
