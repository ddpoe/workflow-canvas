"""Run routes: submit a pipeline, cancel it, and report its status."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from ...execution import (
    ENGINE_NOT_STOPPED_HINT,
    KillOutcome,
    UnknownPipelineError,
    cancel_recorded_pipeline,
    engine_not_stopped_message,
    is_pipeline_id,
    kill_process_tree,
    process_identity,
)
from ..models import PipelineInput, Refusal, RunRefusal
from ..recovery import reach_pipeline
from ..refusals import refuse
from ..run_state import aggregate_pipeline_status
from ..state import _active_jobs, _server_project_root
from ..submission import (
    DraftRunRefused,
    PipelineIdRefused,
    RunNotReady,
    SubmissionRefused,
    submit_pipeline,
)

router = APIRouter()


def _draft_steps_root():
    """The served project, where a draft-mode node's steps are read; None if none resolves."""
    try:
        return _server_project_root()
    except RuntimeError:
        return None


# Per-node state row returned by /api/workflow/status. Captured as a typed
# Pydantic model (rather than a bare ``Dict[str, Any]``) so the OpenAPI
# schema names every field the frontend may consume — the bridge function
# ``runStatusToNodeState`` consumes the generated TS type, so any
# rename/removal here surfaces as a TS compile error.
class NodeRunState(BaseModel):
    # ``pending`` / ``running`` while the pipeline is live; the recorded
    # outcome once it has ended, or ``no_record`` (nothing recorded: the
    # node never ran) or ``cleared`` (a draft step whose results were
    # cleared since the run).
    status: str
    # Why a ``cleared`` node's results were cleared, in Execution's words
    # ("outputs deleted", "registered as v4", ...); None on any other node.
    cleared_reason: str | None = None
    error: str | None = None
    error_run_id: str | None = None
    error_sample: str | None = None
    tally: dict[str, int] | None = None
    run_ids: list[str] | None = None
    # The node's newest run that records a start time and reused no run
    # (a reuse ran nothing and has no log); None when it has none. The
    # Inspector shows this run's output.
    newest_started_run_id: str | None = None
    upstream_node_id: str | None = None
    upstream_run_id: str | None = None
    cancelled_due_to_run_id: str | None = None
    # Why a cancelled node was cancelled: ``user``, ``upstream_failed``,
    # ``not_run``, ``interrupted`` or ``engine_failed``, from its newest
    # cancelled row. The Inspector reads it,
    # not the cause link, to tell a stop from a target never started.
    cancel_reason: str | None = None
    # Cache-hit surface. Set on a completed node every one of whose Run
    # rows has ``cache_source_run_id`` populated (nothing ran for it),
    # from its newest such row. Frontend uses these to emit
    # CACHE_HIT into the per-node state machine and to render the
    # cache-hit banner in InspectorPanel without spawning a streaming
    # actor for a run that has nothing to stream.
    cache_hit: bool | None = None
    original_run_id: str | None = None
    cache_key: str | None = None
    # Per-node async push state. Always present (never absent on
    # the wire) so the frontend can read them without missing-field branches.
    # ``push_state`` is the aggregated state for this node's outputs:
    #   ``deferred`` -- no remote configured
    #   ``pending`` / ``in_flight`` -- at least one output still draining
    #   ``failed`` -- at least one output exhausted retries
    #   ``pushed`` -- all outputs successfully pushed
    # Counts are summed across all RunOutput rows for the node within the
    # current pipeline_id.
    push_state: str = "deferred"
    push_pending_count: int = 0
    push_failed_count: int = 0


class WorkflowStatusResponse(BaseModel):
    job_id: str
    overall_status: str
    node_states: dict[str, NodeRunState]
    thread_alive: bool
    log: str
    error: Any | None = None


@router.post("/api/workflow/run",
             responses={400: {"model": Refusal}, 409: {"model": RunRefusal}})
def run_workflow(pipeline: PipelineInput):
    """Submit a pipeline for execution via Snakemake.

    A caller may choose the new pipeline's id (``pipeline_id``, in the form
    the server mints; the canvas UI sends none). Repeating an id whose
    pipeline was already launched in the project returns that pipeline with
    ``existing: true`` and starts nothing, across a canvas restart; an id in
    another form is a 400 of kind ``invalid_pipeline_id``.

    Enriches the PipelineJSON with script paths and slot_outputs from the DB,
    writes it to a temp file, and spawns a background thread running
    ``run_pipeline()``. Returns the pipeline_id as the job_id immediately.

    Before spawning the run thread it pre-flights Docker and git: a not-ready
    environment is refused with HTTP 409 of kind ``not_runnable_docker`` or
    ``not_runnable_git`` (the refusal shape, ``refusals.refuse``), so no
    orphan run is started.  Multiple pipelines may run
    concurrently — each gets its own pipeline_id-scoped workspace.

    HTTP 400, kind ``document_refused`` with the refusal's text as its
    message, answers a document the
    preparation refuses: an empty pipeline, an undeclared variable, an
    unregistered method, or the validator's refusals. The validator reads
    each draft's ``method.yaml`` now, so a draft node that cannot run (no
    draft, another folder, its folder gone, an unreadable ``method.yaml``)
    and a param or ``param_sets`` value its contract does not accept are
    400s too.

    A draft node that passes the validator but cannot run is a 409 of kind
    ``draft_refused`` whose ``refusals`` list each refusal of
    Execution's draft preflight (which reads each draft again, so no Update
    is needed): its Registration check fails, its draft run is still
    running, it has no selected script, its env cannot be made runnable, or
    a link names a slot its contract no longer declares or a required input
    it declares is unwired, each naming its node.
    """
    try:
        submitted = submit_pipeline(pipeline, _server_project_root())
    except (RunNotReady, DraftRunRefused) as exc:
        payload = dict(exc.payload)
        raise refuse(409, payload.pop("kind"), payload.pop("message"),
                     hint=payload.pop("hint", None), **payload) from exc
    except PipelineIdRefused as exc:
        raise refuse(400, "invalid_pipeline_id", str(exc),
                     hint="Send no pipeline_id to let the server mint one, or "
                          "send a new version-4 UUID.") from exc
    except SubmissionRefused as exc:
        raise refuse(400, "document_refused", str(exc)) from exc

    if submitted.existing:
        message = f"Pipeline {submitted.pipeline_id} was already submitted; nothing new started"
    else:
        message = f"Pipeline '{pipeline.name or 'unnamed'}' submitted ({len(pipeline.nodes)} nodes)"
    return {
        "status": "submitted",
        "job_id": submitted.pipeline_id,
        "existing": submitted.existing,
        "message": message,
        "step_map": submitted.step_map,
    }


@router.post("/api/workflow/cancel/{job_id}",
             responses={404: {"model": Refusal}, 409: {"model": Refusal}})
def cancel_workflow(job_id: str):
    """Cancel a running pipeline, in this server's job table or reached by its record.

    Goes through Execution's one cancel operation: it sets the record's
    cancel flag, kills the engine's process tree when its identity matches,
    and flips the ``running`` rows to ``cancelled`` for the user; when the
    pipeline's owner is gone it also gives every unstarted target a ``user``
    row, releases what the pipeline held and removes the record. For a job
    in this server's table the in-memory flag is set first, so its run
    thread's failure branch leaves the rows to the cancel and its own end
    steps walk with ``user``; a job whose process is not recorded (refused
    before its record was written) has that process's tree killed here.

    Idempotent: a pipeline whose engine has already exited answers 200 with
    ``noop: true``. An id with neither a job nor a record nor a running row
    (an ended pipeline among them, frozen document or not), or one that is
    not a pipeline id, answers 404 and changes nothing. An engine whose kill is
    refused (access denied, say) answers 409 of kind ``engine_not_stopped``:
    nothing was cancelled, and the record keeps the cancel request.
    """
    project_root = _server_project_root()
    job_info = _active_jobs.get(job_id)
    if job_info is None and not is_pipeline_id(job_id):
        # Not a pipeline id: it never forms a record path.
        raise refuse(404, "not_found", f"Unknown job: {job_id}")
    if job_info is not None:
        # Before the cancel, so the run thread's exception handler suppresses
        # its orphan-failure flip (which would otherwise race the cancel and
        # overwrite ``cancelled`` rows with ``failed``).
        job_info["cancel_requested"] = True
    else:
        # Kept before the cancel, which may remove the record: the status
        # route then still answers for the pipeline, from its rows.
        reach_pipeline(project_root, job_id)

    try:
        outcome = cancel_recorded_pipeline(project_root, job_id)
    except UnknownPipelineError as exc:
        if job_info is None:
            raise refuse(404, "not_found", f"Unknown job: {job_id}") from exc
        outcome = None

    refused = bool(outcome is not None and outcome.kill_refused)
    killed = bool(outcome is not None and outcome.engine_killed)
    proc = job_info.get("proc") if job_info is not None else None
    if not (killed or refused) and proc is not None and proc.poll() is None:
        kill = kill_process_tree(process_identity(proc.pid))
        killed, refused = kill is KillOutcome.KILLED, kill is KillOutcome.REFUSED
    if refused:
        raise refuse(409, "engine_not_stopped", engine_not_stopped_message(job_id),
                     hint=ENGINE_NOT_STOPPED_HINT)
    return {"status": "cancelled", "job_id": job_id, "noop": not killed}


@router.get("/api/workflow/status/{job_id}", response_model=WorkflowStatusResponse)
def get_workflow_status(job_id: str):
    """Return per-node and overall status for a running or completed pipeline.

    Queries the ``runs`` table by ``pipeline_id`` and derives overall status.
    A job in this server's table reports its run thread's liveness, its
    step map, its recorded error and its log. Any other pipeline is reached
    through ``reach_pipeline``: by its record (one another process runs, a
    CLI pipeline among them, or one this server ran before a restart), or,
    once it has ended, by its frozen document alone (one this server never
    reached). Its step map comes from its frozen document, its log from its
    run directory, and the record's presence stands for the thread's
    liveness. ``thread_alive`` false means the pipeline has ended and the
    answer is its recorded last run.

    Args:
        job_id: The pipeline_id returned by the run endpoint.

    Returns:
        JSON with ``job_id``, ``overall_status``, ``node_states``, ``thread_alive``,
        ``log``, and ``error`` fields. 404 for an id with no job, no record,
        no reached entry and no readable frozen document, and for one that
        is not a pipeline id.
    """
    job_info = _active_jobs.get(job_id)
    if job_info is None:
        if not is_pipeline_id(job_id):
            # Not a pipeline id: it never forms a record path.
            raise refuse(404, "not_found", f"Unknown job: {job_id}")
        reached = reach_pipeline(_server_project_root(), job_id)
        if reached is None:
            raise refuse(404, "not_found", f"Unknown job: {job_id}")
        status = aggregate_pipeline_status(
            job_id, reached.step_map, reached.live, None, reached.log_dir,
            reached.cancel_requested, _server_project_root(),
        )
        return {
            "job_id": job_id,
            "overall_status": status.overall_status,
            "node_states": status.node_states,
            "thread_alive": reached.live,
            "log": status.log,
            "error": None,
        }

    thread = job_info.get("thread")
    thread_alive = thread.is_alive() if thread else False
    job_error = job_info.get("error")

    status = aggregate_pipeline_status(
        job_id,
        job_info.get("step_map", {}),
        thread_alive,
        job_error,
        job_info.get("log_dir"),
        bool(job_info.get("cancel_requested")),
        _draft_steps_root(),
    )

    return {
        "job_id": job_id,
        "overall_status": status.overall_status,
        "node_states": status.node_states,
        "thread_alive": thread_alive,
        "log": status.log,
        "error": job_error,
    }
