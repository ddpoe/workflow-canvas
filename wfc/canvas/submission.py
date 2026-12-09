"""Submitting a pipeline document: the ``submit-pipeline`` workflow and its background run.

``submit_pipeline`` takes the canvas's document and the served project and
returns the pipeline id and the step map. It answers a repeated caller-chosen
id with the pipeline already launched under it, refuses an empty document, gates
on run readiness, substitutes the document's variables, enriches it, writes
the frozen document and the editable form, then registers the job and starts
``run_in_background`` on a thread. The run route is the HTTP wrapper around it.

``run_pipeline_fn`` and ``fail_pipeline_fn`` are the test seams the background
run reads at call time; both import from Execution lazily.
"""

from __future__ import annotations

import json
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from axiom_annotations import AutoStep, Step, task, workflow

from .. import layout
from .models import PipelineInput
from .state import _active_jobs, _make_archive_progress_writer


def _import_run_pipeline():
    """Lazy import of run_pipeline from the Execution package.

    Module-level reference so tests can mock ``wfc.canvas.submission.run_pipeline_fn``
    and have the mock remain active during background thread execution.
    """
    from ..execution import run_pipeline
    return run_pipeline


def _import_fail_pipeline():
    """Lazy import of fail_pipeline from the Execution lifecycle."""
    from ..execution.lifecycle import fail_pipeline
    return fail_pipeline


# Callable references -- overridden in tests via mock
run_pipeline_fn = _import_run_pipeline
fail_pipeline_fn = _import_fail_pipeline


class SubmissionRefused(Exception):
    """The document was refused before anything was written or started.

    The message is the refusal's sentence: an empty document, or a variable
    the document cannot resolve.
    """


class RunNotReady(SubmissionRefused):
    """The run-readiness gate refused the submission.

    Attributes:
        payload: The kind-tagged ``{kind, message, hint}`` payload the canvas
            renders for pre-run errors.
    """

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(payload["message"])
        self.payload = payload


def _draft_refusal_out(refusal) -> dict[str, Any]:
    """One of Execution's ``DraftNodeRefusal`` as the API spells it (``DraftRefusal``)."""
    from wfc.contracts.refusal import message_parts

    return {"nodeId": refusal.node_id, "draft": refusal.draft, "kind": refusal.kind,
            "message": refusal.message, "messageParts": message_parts(refusal.message),
            "reasons": list(refusal.reasons),
            "pipelineId": refusal.pipeline_id, "pipelineName": refusal.pipeline_name}


class DraftRunRefused(SubmissionRefused):
    """A draft node cannot run: Execution's draft preflight refused it.

    Attributes:
        payload: The ``draft_refused`` payload (``RunRefusal``): one refusal
            per draft node, each naming why.
    """

    def __init__(self, refusals: list[dict[str, Any]]) -> None:
        message = "\n".join(r["message"] for r in refusals)
        super().__init__(message)
        self.payload = {"kind": "draft_refused", "message": message,
                        "hint": "Fix each draft in the Registry, then click Run again.",
                        "refusals": refusals}


class PipelineIdRefused(SubmissionRefused):
    """The caller's pipeline id is not in the form the server mints."""


@dataclass(frozen=True)
class SubmittedPipeline:
    """A submitted pipeline: its id and its step map.

    Attributes:
        pipeline_id: The pipeline id, which is also the job id.
        step_map: Each canvas node id mapped to its method name.
        existing: True when the caller's id named a pipeline already launched
            in the project, so this submission started nothing.
    """

    pipeline_id: str
    step_map: dict[str, str]
    existing: bool = False


def _existing_pipeline(project_root: Path, pipeline_id: str,
                       pipeline: PipelineInput) -> SubmittedPipeline:
    """The pipeline a repeated caller-chosen id names, as a submission answers it.

    Its step map is the one its job entry holds while this server runs it,
    else the one its frozen document gives (after a canvas restart), else,
    while a concurrent submission of the same id has claimed the run
    directory but not yet written the document, the repeated request's own.

    Args:
        project_root: The served project's root.
        pipeline_id: The repeated id, whose run directory exists.
        pipeline: The repeated request's document.

    Returns:
        The existing pipeline, marked ``existing``.
    """
    from ..execution import frozen_step_map

    job = _active_jobs.get(pipeline_id) or {}
    step_map = (job.get("step_map")
                or frozen_step_map(project_root, pipeline_id)
                or {n.id: n.method for n in pipeline.nodes})
    return SubmittedPipeline(pipeline_id=pipeline_id, step_map=step_map, existing=True)


def _write_frozen_document(path: Path, document: dict[str, Any]) -> None:
    """Write the prepared document the run reads (its frozen ``pipeline.json``).

    Args:
        path: Layout's frozen-document path in the claimed run directory.
        document: The prepared, enriched document.

    Raises:
        OSError: The file could not be written.
    """
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")


def _enrich_pipeline(pipeline: PipelineInput) -> dict[str, Any]:
    """Enrich a PipelineJSON payload with each node's slots and env from the DB.

    The canvas sends minimal node data (id, method, module, params).
    Registration reads the contract map for every registered method and the
    Contracts unit's pure ``enrich_pipeline`` attaches each method node's
    slot filenames (``slot_outputs``), slot types (``slot_types``) and
    registered env from it, so ``load_pipeline()`` has everything it needs.
    No script path is attached, and a ``script`` or ``env`` the document
    already names is kept but never read by execution: a step runs the
    entry script recorded in its method's registered copy, in its method's
    registered env, both looked up from the node's module and method.

    Args:
        pipeline: The PipelineInput model from the canvas frontend.

    Returns:
        A dict with ``nodes``, ``links``, and ``samples`` keys matching
        the PipelineJSON format that ``load_pipeline()`` expects.
    """
    from ..execution.prepare import enrich_document

    document = pipeline.model_dump()
    # A link carries only the ends it names.
    document["links"] = [link.model_dump(exclude_none=True) for link in pipeline.links]
    return enrich_document(document)


def _classify_pipeline_error(exc: Exception) -> dict[str, Any]:
    """Map a pre-run exception to a structured payload for the canvas UI.

    The UI shows the raw message by default (it's already human-readable —
    ``DirtyRepositoryError`` and ``resolve_env_fingerprint`` (not
    registered) build full sentences).
    ``kind`` lets the frontend pick an icon/color or inline action (e.g. a
    "Commit changes" button for dirty_repo).  ``hint`` is an optional
    follow-up sentence separated from the main message.
    """
    from ..execution.pipeline import BindsNotVisibleError
    from ..version import DirtyRepositoryError

    message = str(exc) or exc.__class__.__name__

    if isinstance(exc, BindsNotVisibleError):
        # The launch's bind check: a step's container would see the project
        # (or the cache) empty, most often a project on a network drive.
        return {
            "kind": "binds_not_visible",
            "message": message,
            "hint": "Run `wfc doctor` in the project to see why and what to do.",
        }
    if isinstance(exc, DirtyRepositoryError):
        return {
            "kind": "dirty_repo",
            "message": message,
            "hint": "Commit or stash your changes, then click Run again.",
        }
    # Module/method lookup miss from pre_run (wfc/execution/claim.py).
    if isinstance(exc, ValueError) and "not found" in message.lower():
        return {"kind": "not_found", "message": message}
    return {"kind": "unknown", "message": message}


def _readiness_payload(check) -> dict[str, Any]:
    """Build a kind-tagged payload from a not-ready readiness CheckResult.

    Maps a failing ``check_docker`` / ``check_git`` result to the same
    ``{kind, message, hint}`` shape the frontend renders for pre-run
    errors. The kinds are ``not_runnable_docker`` and ``not_runnable_git``.

    Args:
        check: A :class:`wfc.execution.CheckResult` with a non-``ok`` status.

    Returns:
        ``{"kind": ..., "message": ..., "hint": ...}``: the message and hint
        in Execution's one not-ready wording, as the terminal says them.
    """
    from ..execution import not_ready_hint, not_ready_message

    return {
        "kind": f"not_runnable_{check.name}",
        "message": not_ready_message(check),
        "hint": not_ready_hint(check),
    }


@task(
    purpose="Run a submitted pipeline on its thread: run it; close a failed run "
            "unless a cancel was requested; record the classified error on the "
            "job entry",
    inputs="The frozen document's path, the project root, the pipeline id, the "
           "keep-going switch; the job entry submit_pipeline installed",
    outputs="Nothing. On failure the pipeline's rows are closed (unless "
            "cancelled) and the entry's error holds the classified payload",
)
def run_in_background(
    pipeline_path: Path, project_root: str, pipeline_id: str, keep_going: bool,
) -> None:
    """Execute a submitted pipeline in a background thread.

    Args:
        pipeline_path: The frozen ``pipeline.json`` the run reads.
        project_root: The served project's root.
        pipeline_id: The pipeline id, which keys the job entry.
        keep_going: Whether one failing job leaves independent jobs running.
    """
    def _on_process_started(proc):
        # Hot-write the live Popen handle into the active-jobs registry so
        # the cancel endpoint can locate the subprocess and terminate its
        # process tree.
        try:
            _active_jobs[pipeline_id]["proc"] = proc
        except Exception:
            pass  # Race with cancel-after-completion; ignore.

    # Set once a cancel is seen: the in-memory flag (the cancel route), or
    # the record's flag (a `wfc cancel` from a terminal). Kept, because the
    # record is gone by the time a failed run reaches the flip below.
    _cancel_seen = [False]

    def _is_cancelled():
        from ..execution import cancel_requested

        if (_active_jobs.get(pipeline_id, {}).get("cancel_requested")
                or cancel_requested(project_root, pipeline_id)):
            _cancel_seen[0] = True
        return _cancel_seen[0]

    口 = Step(step_num=1, name="Run the pipeline",
             purpose="Call Execution's run_pipeline through the seam with output "
                     "captured, the process registry and cancel probe over the "
                     "job entry, and the archive progress writer")
    try:
        _rp = run_pipeline_fn()
        _rp(
            pipeline_path=str(pipeline_path),
            project_root=project_root,
            pipeline_id=pipeline_id,
            capture_output=True,
            keep_going=keep_going,
            process_registry=_on_process_started,
            is_cancelled=_is_cancelled,
            archive_progress_fn=_make_archive_progress_writer(),
            entry_point="canvas",
        )
    except Exception as exc:
        口 = Step(step_num=2, name="Close a failed run unless a cancel was requested",
                 purpose="Flip the pipeline's rows to failed through the seam, "
                         "best-effort; when a cancel was asked for (the cancel "
                         "route's flag, or the record's flag a terminal `wfc "
                         "cancel` set), leave the rows to the cancel")
        # If a cancel was requested, suppress the orphan-failure flip: the
        # cancel owns the row state.
        if not _is_cancelled():
            try:
                _fp = fail_pipeline_fn()
                _fp(pipeline_id)
            except Exception:
                pass  # Best-effort cleanup

        口 = Step(step_num=3, name="Record the classified error",
                 purpose="Write the kind-tagged payload of the exception onto the "
                         "job entry, which the status route reports",
                 critical="An entry removed while the run ended is tolerated "
                          "(KeyError only)")
        try:
            _active_jobs[pipeline_id]["error"] = _classify_pipeline_error(exc)
        except KeyError:
            pass  # The entry was removed while the run ended; nothing reads it.


def submitted_document(pipeline: PipelineInput) -> dict[str, Any]:
    """The posted pipeline as a document, in the form it was submitted.

    Variables and ``{$var}`` refs stay intact. The run route keeps this form
    for History's reopen and prepares it; the cache-status route prepares
    the same form, so both routes hand preparation one document.

    Args:
        pipeline: The posted pipeline.

    Returns:
        The document dict.
    """
    document: dict[str, Any] = {
        "name": pipeline.name,
        "nodes": [n.model_dump(exclude_none=True) for n in pipeline.nodes],
        "links": [link.model_dump(exclude_none=True) for link in pipeline.links],
        "samples": pipeline.samples,
    }
    if pipeline.param_sets:
        document["param_sets"] = pipeline.param_sets
    if pipeline.explicit_combos:
        document["explicit_combos"] = pipeline.explicit_combos
    if pipeline.variables:
        document["variables"] = pipeline.variables
    # Undeclared top-level fields reach preparation, whose validator refuses
    # them by name.
    document.update(pipeline.model_extra or {})
    return document


@workflow(
    purpose="Submit a pipeline document: answer a repeated caller-chosen id "
            "with its pipeline, refuse an empty document, gate on run "
            "readiness, substitute its variables, enrich it, run the draft "
            "preflight (each draft read again, refused naming its nodes), "
            "write the frozen document and the editable form, then register "
            "the job and start the background run",
    inputs="The canvas's pipeline document (optionally carrying the caller's "
           "id for the new pipeline) and the served project's root",
    outputs="The pipeline id, the step map and whether the pipeline already "
            "existed. Raises SubmissionRefused (or PipelineIdRefused, "
            "RunNotReady, or DraftRunRefused from the draft preflight) before "
            "anything is written or started",
)
def submit_pipeline(pipeline: PipelineInput, project_root: Path) -> SubmittedPipeline:
    """Submit a pipeline document for a background run.

    Multiple pipelines may run concurrently; each gets its own
    pipeline_id-scoped run directory and job entry.

    A caller may choose the new pipeline's id (``pipeline.pipeline_id``), so
    a request it repeats after a dropped connection starts nothing twice:
    when a pipeline of that id was already launched in the project (its run
    directory is there, whichever server or command launched it), that
    pipeline is returned and nothing is checked, written or started.

    Args:
        pipeline: The canvas's pipeline document. Its node params and param
            sets are replaced in place by their substituted values.
        project_root: The served project's root. Git readiness is probed
            against it, not the process cwd.

    Returns:
        The pipeline id, the step map (node id to method name) and whether
        the id named a pipeline that already existed.

    Raises:
        PipelineIdRefused: The caller's id is not in the form the server
            mints.
        RunNotReady: Docker or git is not ready; carries the kind-tagged payload.
        SubmissionRefused: The preparation refuses the document: it has no
            nodes, names a variable it does not declare or whose value fails
            to resolve, names an unregistered method, or the validator
            refuses it. The validator reads each draft's ``method.yaml`` now,
            so a draft node that cannot run (no draft, another folder, its
            folder gone, an unreadable ``method.yaml``) and a param or
            ``param_sets`` value its contract does not accept are refused
            here too.
        DraftRunRefused: The draft preflight refuses a draft node; carries
            each refused node's reason.
    """
    口 = Step(step_num=1, name="Answer a repeated id",
             purpose="A caller-chosen id must have the form the server mints; "
                     "one whose pipeline was already launched in the project "
                     "returns that pipeline, before any check, write or thread",
             critical="Existence is the run directory on disk (Execution's "
                      "pipeline_exists), so a repeat is answered across a "
                      "canvas restart and for a pipeline the CLI launched")
    from ..execution import is_minted_pipeline_id, new_pipeline_id, pipeline_exists
    chosen_id = pipeline.pipeline_id
    if chosen_id is not None:
        if not is_minted_pipeline_id(chosen_id):
            raise PipelineIdRefused(
                f"The pipeline id '{chosen_id}' is not in the form wfc mints: "
                "a lowercase hyphenated version-4 UUID.")
        if pipeline_exists(project_root, chosen_id):
            return _existing_pipeline(Path(project_root), chosen_id, pipeline)

    口 = Step(step_num=2, name="Refuse an empty document",
             purpose="A document with no nodes is refused before any probe, "
                     "write or thread")
    if not pipeline.nodes:
        raise SubmissionRefused("Pipeline has no nodes")

    口 = Step(step_num=3, name="Gate on run readiness",
             purpose="Probe Docker, then git against the served project (not the "
                     "process cwd), through the readiness checks `wfc doctor` "
                     "shares; a failing probe refuses with its kind-tagged payload "
                     "so no orphan run starts",
             critical="The probes are imported at call time, so a patch on "
                      "wfc.execution.readiness reaches them")
    root = str(project_root)
    from ..execution.readiness import check_docker, check_git
    docker_check = check_docker()
    if docker_check.status == "fail":
        raise RunNotReady(_readiness_payload(docker_check))
    git_check = check_git(root)
    if git_check.status == "fail":
        raise RunNotReady(_readiness_payload(git_check))

    口 = Step(step_num=4, name="Keep the submitted form",
             purpose="The document as submitted, variables and {$var} refs "
                     "intact, is what History's reopen rehydrates")
    pre_sub_dict = submitted_document(pipeline)

    口 = AutoStep(step_num=5, name="Prepare the document")
    from ..execution.prepare import prepare_document
    try:
        pipeline_json = prepare_document(pre_sub_dict)
    except ValueError as exc:
        raise SubmissionRefused(str(exc)) from exc

    from ..execution.draft import DraftLaunchRefusedError, preflight_drafts
    try:
        口 = AutoStep(step_num=6, name="The draft preflight")
        preflight_drafts(pipeline_json, Path(project_root).resolve())
    except DraftLaunchRefusedError as exc:
        raise DraftRunRefused([_draft_refusal_out(r) for r in exc.refusals]) from exc

    口 = Step(step_num=7, name="Write the frozen document and the editable form",
             purpose="Take the caller's id or mint one, claim its run directory "
                     "through Layout, write the enriched pipeline.json the run "
                     "reads, and write the submitted form as "
                     "pipeline.editable.json for History's reopen (best-effort)",
             critical="A caller's id claims its run directory with an exclusive "
                      "create, so of two concurrent requests with one id only "
                      "the first starts a run; the other returns its pipeline. "
                      "A frozen-document write that fails gives the claim back "
                      "(removes the directory), so a retry starts the pipeline")
    pipeline_id = chosen_id or new_pipeline_id()

    pipeline_dir = layout.pipeline_run_dir(Path(project_root), pipeline_id)
    try:
        pipeline_dir.mkdir(parents=True, exist_ok=chosen_id is None)
    except FileExistsError:
        return _existing_pipeline(Path(project_root), pipeline_id, pipeline)

    pipeline_path = layout.pipeline_doc_path(Path(project_root), pipeline_id)
    try:
        _write_frozen_document(pipeline_path, pipeline_json)
    except OSError:
        # The claim is this request's alone: give it back, so a retry of the
        # same id starts the pipeline instead of answering `existing` for a
        # run directory that holds no document.
        shutil.rmtree(pipeline_dir, ignore_errors=True)
        raise

    # Persist the pre-substitution form so History "Open in canvas" can
    # rehydrate the Pipeline Variables panel and per-row binding chips.
    # Writes the user-submitted shape (with `variables` block + `{$var}`
    # refs intact), its link ends named by slot (Graph's conversion). A run
    # that lacks this sidecar falls back to pipeline.json.
    from ..graph import links_named_by_slot

    editable_path = pipeline_dir / "pipeline.editable.json"
    try:
        editable_path.write_text(
            json.dumps(links_named_by_slot(pre_sub_dict), indent=2, default=str),
            encoding="utf-8"
        )
    except OSError:
        pass  # Sidecar is best-effort; submission still proceeds.

    口 = Step(step_num=8, name="Register the job and start the run",
             purpose="Build the step map, install the job entry (thread, step "
                     "map, log directory, no error, no process, no cancel), then "
                     "start the background run",
             critical="The entry is installed before the thread starts: the "
                      "run's callbacks, its failure branch, and the status and "
                      "cancel routes read it")
    # Build step mapping: node_id -> method_name (for frontend status tracking)
    step_map = {n.id: n.method for n in pipeline.nodes}

    thread = threading.Thread(
        target=run_in_background,
        kwargs={
            "pipeline_path": pipeline_path,
            "project_root": root,
            "pipeline_id": pipeline_id,
            "keep_going": pipeline.keep_going,
        },
        daemon=True,
    )
    _active_jobs[pipeline_id] = {
        "thread": thread,
        "pipeline_id": pipeline_id,
        "step_map": step_map,
        "log_dir": str(pipeline_dir),
        "error": None,
        "proc": None,
        "cancel_requested": False,
    }
    thread.start()

    return SubmittedPipeline(pipeline_id=pipeline_id, step_map=step_map)
