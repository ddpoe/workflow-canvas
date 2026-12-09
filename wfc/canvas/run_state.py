"""The run state of a submitted pipeline: the ``status-aggregation`` workflow.

``aggregate_pipeline_status`` reads the pipeline's run and output rows and
its draft steps (a draft-mode node has no run rows; its steps are in its
draft's ``draft-run.json``), tallies each node, projects the node states,
reads what Execution stored about an ended pipeline, settles the method nodes
without a record, derives the overall status, and reads the log. The tally,
the projection, the settle and the overall status are functions over plain
values: run and output records in; tallies, node states and an overall
status out. The status route is the HTTP wrapper around it and passes the
job's step map, its thread's liveness and its recorded error as values.

No state is guessed. A method node the record says nothing about reads
``pending`` while the pipeline is live and ``no_record`` once it has ended;
a draft-mode node whose draft's results were cleared since the run reads
``cleared`` with that draft's recorded reason. An ended pipeline's overall
status is the outcome Execution stored on its ``pipeline_runs`` row.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from axiom_annotations import AutoStep, task, workflow
from sqlmodel import col, select

from ..execution import (
    PIPELINE_CANCELLED,
    PIPELINE_FAILED,
    PIPELINE_MIXED,
    PIPELINE_RUNNING,
    PIPELINE_SUCCEEDED,
    frozen_document,
    pipeline_status,
)
from ..execution.pipeline_list import pipeline_rows
from ..persistence import (
    CANCEL_REASON_ENGINE_FAILED,
    CANCEL_REASON_INTERRUPTED,
    CANCEL_REASON_NOT_RUN,
    CANCEL_REASON_UPSTREAM_FAILED,
    CANCEL_REASON_USER,
    Run,
    RunOutput,
    get_session,
)
from .draft_views import cleared_parts

# The newest failure's message is capped so the Inspector panel stays compact.
_ERROR_MESSAGE_CAP = 600

# Which reason a node reports when its cancelled rows carry several: the
# first of these that any row carries. A reason not listed ranks after them.
_CANCEL_REASON_ORDER = (
    CANCEL_REASON_UPSTREAM_FAILED,
    CANCEL_REASON_USER,
    CANCEL_REASON_ENGINE_FAILED,
    CANCEL_REASON_INTERRUPTED,
    CANCEL_REASON_NOT_RUN,
)


def _reported_cancel_reason(reasons: Iterable[str]) -> str | None:
    """Pick the one reason a node reports from those its cancelled rows carry.

    Args:
        reasons: The reasons the node's cancelled rows carry, in any order.

    Returns:
        The first reason of ``_CANCEL_REASON_ORDER`` that is present;
        otherwise the first, alphabetically, of the unlisted reasons;
        ``None`` when there is no reason at all.
    """
    present = set(reasons)
    for reason in _CANCEL_REASON_ORDER:
        if reason in present:
            return reason
    return min(present, default=None)


@dataclass(frozen=True)
class RunRecord:
    """One of the pipeline's run rows, as the tally reads it.

    Attributes:
        run_id: The row's id.
        node_id: The pipeline node the row ran for, as the claim recorded it;
            ``None`` for a row that recorded no node.
        status: The row's status as stored.
        sample: The row's sample.
        error_message: The row's error message.
        cache_source_run_id: The run whose outputs this row reused, if any.
        cache_key: The row's cache key.
        cancelled_due_to_run_id: For a row the pipeline-end walk cancelled,
            the failed run that caused it.
        cause_node_id: The node the failed run behind a cancellation ran
            for, when that run is one of the pipeline's rows.
        cancel_reason: Why a cancelled row was cancelled (``user``,
            ``upstream_failed``, ``not_run``, ``interrupted``,
            ``engine_failed``).
        started: Whether the row records a start time. A row cancelled
            before it ran records none.
    """

    run_id: int | None
    node_id: str | None
    status: str | None
    sample: str | None
    error_message: str | None
    cache_source_run_id: int | None
    cache_key: str | None
    cancelled_due_to_run_id: int | None = None
    cause_node_id: str | None = None
    cancel_reason: str | None = None
    started: bool = False


@dataclass(frozen=True)
class OutputRecord:
    """One output row of the pipeline's runs.

    Attributes:
        node_id: The node of the run that owns the output.
        push_status: The output's push status as stored.
    """

    node_id: str
    push_status: str | None


@dataclass(frozen=True)
class CancelCause:
    """The failed run behind a node's cancellation.

    Attributes:
        run_id: The failed run's id.
        node_id: The node that run ran for, or ``None`` when it is not one
            of the pipeline's rows.
    """

    run_id: str
    node_id: str | None


@dataclass(frozen=True)
class NodeTallies:
    """Per-node tallies of a pipeline's rows.

    Each tally is keyed by the node id the rows recorded.

    Attributes:
        counts: Row count per status; ``running``, ``completed`` and
            ``failed`` are always present. Nodes appear in the order of
            their newest row.
        status: Each node's collapsed display state.
        run_ids: Each node's run ids, newest first.
        errors: The newest failed or cancelled row that carries a message:
            ``message`` (capped), ``run_id``, ``sample``, ``status``.
        cache_hits: For a node every one of whose rows reused a cached run
            (nothing ran for it), the newest such row's
            ``original_run_id`` and ``cache_key``.
        push_counts: Output count per push status, for nodes whose runs
            have outputs.
        cancel_causes: The failed run behind the newest cancelled row that
            names one.
        cancel_reasons: The one reason each node reports: of the reasons
            its cancelled rows record, the first by a fixed order (upstream
            failure, the user's stop, engine failed, interrupted, not run),
            whichever row is newest.
        cancel_reason_counts: Cancelled-row count per recorded reason, for
            nodes with a cancelled row that records one; every row counts,
            not only the newest, so the pipeline status rule sees each
            row's reason.
        newest_started: The id of each node's newest row that records a
            start time and reused no run (a reuse ran nothing and has no
            log); a node with no such row has no entry.
    """

    counts: dict[str, dict[str, int]]
    status: dict[str, str]
    run_ids: dict[str, list[str]]
    errors: dict[str, dict[str, Any]]
    cache_hits: dict[str, dict[str, Any]]
    push_counts: dict[str, dict[str, int]]
    cancel_causes: dict[str, CancelCause] = field(default_factory=dict)
    cancel_reasons: dict[str, str] = field(default_factory=dict)
    cancel_reason_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    newest_started: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PipelineStatus:
    """The aggregated status of a pipeline.

    Attributes:
        overall_status: The pipeline's overall status.
        node_states: Each canvas method node's state.
        log: The captured stdout, then stderr under a separator.
    """

    overall_status: str
    node_states: dict[str, dict[str, Any]]
    log: str


@dataclass(frozen=True)
class StoredPipeline:
    """What Execution recorded about an ended pipeline, beyond its rows and steps.

    Attributes:
        status: The outcome stored on its ``pipeline_runs`` row (a
            ``pipeline_status`` word), or ``None`` without a row.
        draft_owners: Each draft-mode node of its frozen document mapped to
            its owning draft, as ``<module>.<method>``; empty without a
            document or a draft.
        cleared: Each draft whose results were cleared since the run, as
            ``<module>.<method>``, mapped to its recorded reason in
            Execution's words ("outputs deleted", "removed", ...).
    """

    status: str | None = None
    draft_owners: dict[str, str] = field(default_factory=dict)
    cleared: dict[str, str] = field(default_factory=dict)


def _aggregate_tally(tally: dict[str, int]) -> str:
    """Collapse a per-sample tally into a single display state.

    A running sample outranks everything; then a failed one (``mixed``
    beside completed samples, else ``failed``); then a cancelled one, so a
    node with completed and cancelled samples reads ``cancelled`` and shows
    why; a node reads ``completed`` only when every sample completed.
    """
    if tally.get("running", 0) > 0:
        return "running"
    completed = tally.get("completed", 0)
    failed = tally.get("failed", 0)
    cancelled = tally.get("cancelled", 0)
    if completed > 0 and failed > 0:
        return "mixed"
    if failed > 0:
        return "failed"
    if cancelled > 0:
        return "cancelled"
    if completed > 0:
        return "completed"
    return "unknown"


def _aggregate_push(bucket: dict[str, int]) -> str:
    """Collapse a push-status bucket into a single display state.

    Any failed row dominates; otherwise any in-flight is
    ``in_flight``; otherwise any pending is ``pending``; otherwise
    any pushed (and nothing else) is ``pushed``; otherwise ``deferred``.
    Mirrors the same dominance ordering as the run-status aggregate.
    """
    if bucket.get("failed", 0) > 0:
        return "failed"
    if bucket.get("in_flight", 0) > 0:
        return "in_flight"
    if bucket.get("pending", 0) > 0:
        return "pending"
    if bucket.get("pushed", 0) > 0 and (
        bucket.get("pending", 0) + bucket.get("in_flight", 0) + bucket.get("failed", 0)
    ) == 0:
        return "pushed"
    return "deferred"


@task(
    purpose="Read the pipeline's run rows, newest first, and the output rows of "
            "those runs into plain records; a cancelled row carries the node of "
            "the failed run behind it",
    inputs="The pipeline id",
    outputs="Run records (newest first) and output records, each carrying its "
            "node id",
)
def read_pipeline_rows(pipeline_id: str) -> tuple[list[RunRecord], list[OutputRecord]]:
    """Read a pipeline's run and output rows.

    Args:
        pipeline_id: The pipeline whose rows are read.

    Returns:
        The run records, newest first, and the output records. An output
        record is read only for a run that recorded its node.
    """
    run_records: list[RunRecord] = []
    output_records: list[OutputRecord] = []
    with get_session() as session:
        runs = session.exec(
            select(Run)
            .where(Run.pipeline_id == pipeline_id)
            .order_by(col(Run.started_at).desc())
        ).all()
        # run id -> node id over the pipeline's rows: names the node of a
        # cancellation's cause and joins the outputs below. A cause run that
        # is not among these rows leaves the cause's node unset.
        run_id_to_node: dict[int, str] = {
            r.id: r.node_id for r in runs
            if r.id is not None and r.node_id is not None
        }
        for r in runs:
            cause = r.cancelled_due_to_run_id
            run_records.append(RunRecord(
                run_id=r.id,
                node_id=r.node_id,
                status=r.status,
                sample=r.sample,
                error_message=r.error_message,
                cache_source_run_id=r.cache_source_run_id,
                cache_key=r.cache_key,
                cancelled_due_to_run_id=cause,
                cause_node_id=run_id_to_node.get(cause) if cause is not None else None,
                cancel_reason=r.cancel_reason,
                started=r.started_at is not None,
            ))
        if run_id_to_node:
            outputs = session.exec(
                select(RunOutput).where(
                    col(RunOutput.run_id).in_(list(run_id_to_node.keys()))
                )
            ).all()
            for ro in outputs:
                output_records.append(OutputRecord(
                    node_id=run_id_to_node[ro.run_id], push_status=ro.push_status,
                ))
    return run_records, output_records


@task(
    purpose="Read the pipeline's draft steps, which have no run rows, from its "
            "drafts' draft-run.json into run records, newest first, so a "
            "draft-mode node is tallied like any other",
    inputs="The pipeline id and the project root (None reads none)",
    outputs="One run record per draft step, with no run id",
)
def read_draft_step_records(pipeline_id: str, root: Path | None) -> list[RunRecord]:
    """Read a pipeline's draft steps as run records.

    Args:
        pipeline_id: The pipeline whose draft steps are read.
        root: The project root; ``None`` reads none.

    Returns:
        The records, newest first; empty once the draft steps are cleared.
    """
    if root is None:
        return []
    from ..execution.draft import pipeline_draft_steps

    steps = [step for _draft, step in pipeline_draft_steps(pipeline_id, root)]
    steps.sort(key=lambda s: str(s.get("started_at") or ""), reverse=True)
    return [RunRecord(run_id=None, node_id=str(step.get("node_id")),
                      status=str(step.get("status") or "unknown"),
                      sample=step.get("sample"),
                      error_message=step.get("error_message"),
                      cache_source_run_id=None, cache_key=None,
                      cancel_reason=step.get("cancel_reason"))
            for step in steps if step.get("node_id")]


@task(
    purpose="Tally each node's rows: status counts and the collapsed display "
            "state, run ids newest first, the newest run that started, the "
            "newest failure, the newest cache "
            "hit, the failed run behind the newest cancellation, its "
            "cancelled rows per reason and the one reason it reports (the "
            "first present of upstream failure, the user's stop, engine "
            "failed, interrupted, not run), and the push-status counts of its "
            "outputs; a row that recorded no node is not tallied",
    inputs="Run records (newest first) and output records",
    outputs="NodeTallies keyed by node id",
)
def tally_nodes(
    runs: Sequence[RunRecord], outputs: Sequence[OutputRecord],
) -> NodeTallies:
    """Tally a pipeline's rows per node.

    Each row counts toward the node id it recorded, so two nodes of one
    method keep their own tallies. A row with no node id is ignored.

    Args:
        runs: The run records, newest first.
        outputs: The output records.

    Returns:
        The per-node tallies.
    """
    # Tally per-sample statuses per node so the canvas can show a
    # "mixed" aggregate when fan-out samples diverge (one failed, rest
    # succeeded, etc.). A flat last-write-wins dict would hide this.
    counts: dict[str, dict[str, int]] = {}
    # Also collect run_ids per node so the canvas can point the Output tab
    # at a specific Run row for streaming. Ordered newest-first by started_at
    # so run_ids[0] is the most recent attempt.
    run_ids: dict[str, list[str]] = {}
    # Most-recent failed/cancelled run per node so the canvas can show a
    # one-liner on the node without the user having to open the log stream.
    errors: dict[str, dict[str, Any]] = {}
    # Cache-hit detection. A row that carries ``cache_source_run_id`` is the
    # audit row written when cache reuse skipped real execution; a node is
    # rendered as a cache hit only when every one of its rows is one.
    cache_hits: dict[str, dict[str, Any]] = {}
    # Per-node push aggregates, counted across all RunOutput rows belonging
    # to runs in this pipeline.
    push_counts: dict[str, dict[str, int]] = {}
    # The failed run behind the newest cancelled row per node, so the
    # canvas can tell a node cancelled by an upstream failure from one the
    # user stopped.
    cancel_causes: dict[str, CancelCause] = {}
    # Every cancelled row's reason per node, counted: the pipeline status
    # rule reads each row's reason, and the one reason a node reports is
    # picked from them by a fixed order, not by which row is newest.
    cancel_reason_counts: dict[str, dict[str, int]] = {}
    # The newest row per node that records a start: the run whose output
    # the Inspector shows for a node that reads cancelled. Rows arrive
    # newest first, so the first started row seen is the newest.
    newest_started: dict[str, str] = {}
    # The nodes with a row that reused no run: something ran for them, so
    # they carry no cache-hit mark.
    ran: set[str] = set()

    for ro in outputs:
        bucket = push_counts.setdefault(
            ro.node_id,
            {"pending": 0, "in_flight": 0, "pushed": 0, "failed": 0, "deferred": 0},
        )
        status = ro.push_status or "deferred"
        if status not in bucket:
            bucket[status] = 0
        bucket[status] += 1

    for run in runs:
        key = run.node_id
        if key is None:
            continue
        status = run.status or "unknown"
        tally = counts.setdefault(key, {"running": 0, "completed": 0, "failed": 0})
        if status not in tally:
            tally[status] = 0
        tally[status] += 1
        ids = run_ids.setdefault(key, [])
        if run.run_id is not None:  # a draft step has no run row
            ids.append(str(run.run_id))
            # A row that reused another run records a start but ran
            # nothing and has no log, so it is never the started run.
            if (run.started and run.cache_source_run_id is None
                    and key not in newest_started):
                newest_started[key] = str(run.run_id)
        # Most-recent first: capture cache-hit info from the first
        # row we see for each node that carries ``cache_source_run_id``,
        # the audit-row signal that this run reused another run's outputs.
        if run.cache_source_run_id is None:
            ran.add(key)
        elif key not in cache_hits:
            cache_hits[key] = {
                "original_run_id": str(run.cache_source_run_id),
                "cache_key": run.cache_key or "",
            }
        # Record the newest cancellation cause and the newest failure per
        # node.  Iteration is started_at-DESC so the first hit is the most
        # recent.
        if (key not in cancel_causes and status == "cancelled"
                and run.cancelled_due_to_run_id is not None):
            cancel_causes[key] = CancelCause(
                run_id=str(run.cancelled_due_to_run_id),
                node_id=run.cause_node_id,
            )
        if status == "cancelled" and run.cancel_reason is not None:
            by_reason = cancel_reason_counts.setdefault(key, {})
            by_reason[run.cancel_reason] = by_reason.get(run.cancel_reason, 0) + 1
        if key not in errors and status in ("failed", "cancelled"):
            raw_msg = (run.error_message or "").strip()
            if raw_msg:
                msg = raw_msg
                if len(msg) > _ERROR_MESSAGE_CAP:
                    msg = msg[:_ERROR_MESSAGE_CAP].rstrip() + "…"
                errors[key] = {
                    "message": msg,
                    "run_id": str(run.run_id) if run.run_id is not None else None,
                    "sample": run.sample,
                    "status": status,
                }

    return NodeTallies(
        counts=counts,
        status={node: _aggregate_tally(t) for node, t in counts.items()},
        run_ids=run_ids,
        errors=errors,
        cache_hits={node: hit for node, hit in cache_hits.items() if node not in ran},
        push_counts=push_counts,
        cancel_causes=cancel_causes,
        # A node is in the counts only with at least one reason, so the pick
        # names one; a node whose pick is None gets no entry.
        cancel_reasons={node: reason for node, by_reason in cancel_reason_counts.items()
                        if (reason := _reported_cancel_reason(by_reason)) is not None},
        cancel_reason_counts=cancel_reason_counts,
        newest_started=newest_started,
    )


@task(
    purpose="Project each canvas method node that has rows onto its state, "
            "looked up by its own node id: status, tally, run ids and the "
            "newest run that started; the "
            "newest error when failed or mixed; the failed run and its node "
            "behind a cancellation; the cancelled rows per reason; the cache "
            "hit of a node that reads completed; the push state and counts",
    inputs="The step map (node id -> method name) and the node tallies",
    outputs="Node states for the method nodes that have rows, in step-map order",
)
def project_node_states(
    step_map: dict[str, str], tallies: NodeTallies,
) -> dict[str, dict[str, Any]]:
    """Project the node tallies onto the canvas nodes.

    Each node of the step map is looked up in the tallies by its own id --
    the id its runs recorded -- so two nodes of one method, and a node
    whose run was a cache hit, each get their own state. The step map's
    method value only marks a method node; system nodes (no method) are
    skipped.

    Args:
        step_map: Each canvas node id mapped to its method name, or to an
            empty value for a system node.
        tallies: The per-node tallies.

    Returns:
        The node states of the method nodes that have rows.
    """
    node_states: dict[str, dict[str, Any]] = {}
    for node_id, method_name in step_map.items():
        if not method_name:
            continue  # skip system nodes
        status = tallies.status.get(node_id)
        if status:
            tally = tallies.counts[node_id]
            entry: dict[str, Any] = {
                "status": status,
                "tally": dict(tally),
                # run_ids newest-first so consumers can treat run_ids[0] as
                # "most recent attempt".
                "run_ids": list(tallies.run_ids.get(node_id, [])),
                # The newest run that started, or None when none did: a
                # node whose rows were all cancelled before they ran has no
                # run with output to show.
                "newest_started_run_id": tallies.newest_started.get(node_id),
            }
            # Per-node error surface.  Attached for
            # ``failed`` and ``mixed`` states so the Inspector can show the
            # newest failure without the user having to open the log stream.
            err = tallies.errors.get(node_id)
            if err and status in ("failed", "mixed"):
                entry["error"] = err["message"]
                if err["run_id"] is not None:
                    entry["error_run_id"] = err["run_id"]
                if err.get("sample"):
                    entry["error_sample"] = err["sample"]
            # Why a cancelled node was cancelled: the failed run the
            # pipeline-end walk traced it to, and the node that run ran for.
            # Without it the canvas reads the node as stopped by the user.
            cause = tallies.cancel_causes.get(node_id)
            if cause is not None and status == "cancelled":
                entry["cancelled_due_to_run_id"] = cause.run_id
                entry["upstream_run_id"] = cause.run_id
                if cause.node_id is not None:
                    entry["upstream_node_id"] = cause.node_id
            reason = tallies.cancel_reasons.get(node_id)
            if reason is not None and status == "cancelled":
                entry["cancel_reason"] = reason
            # Every cancelled row's reason, counted, for the pipeline status
            # rule (an engine-side reason reads as a failure when nothing
            # completed). The status route's response model does not carry it.
            reason_counts = tallies.cancel_reason_counts.get(node_id)
            if reason_counts:
                entry["cancel_reason_tally"] = dict(reason_counts)
            # Cache-hit surface.  Attached only to a node every one of whose
            # rows reused a run (nothing ran for it), from its newest such
            # row, and only when it reads ``completed``: the frontend reads the mark before the
            # status (``runStatusToNodeState`` emits CACHE_HIT into the
            # per-node state machine), so a cancelled, failed, mixed or
            # running node that carried it would read as a cache hit.
            ch = tallies.cache_hits.get(node_id)
            if ch is not None and status == "completed":
                entry["cache_hit"] = True
                entry["original_run_id"] = ch["original_run_id"]
                if ch.get("cache_key"):
                    entry["cache_key"] = ch["cache_key"]
            # Per-node push aggregates. Always present.
            push_bucket = tallies.push_counts.get(node_id, {})
            entry["push_state"] = _aggregate_push(push_bucket)
            entry["push_pending_count"] = (
                push_bucket.get("pending", 0) + push_bucket.get("in_flight", 0)
            )
            entry["push_failed_count"] = push_bucket.get("failed", 0)
            node_states[node_id] = entry
    return node_states


@task(
    purpose="Read what Execution recorded about an ended pipeline beyond its "
            "rows: the outcome stored on its pipeline_runs row, each draft-mode "
            "node's owning draft (Graph's draft_owners over the frozen "
            "document), and each draft cleared since the run with its recorded "
            "reason (the stored cleared reason, split per draft)",
    inputs="The pipeline id and the project root (None reads no document)",
    outputs="StoredPipeline; empty parts where there is no row or no document",
)
def read_stored_pipeline(pipeline_id: str, root: Path | None) -> StoredPipeline:
    """Read an ended pipeline's stored outcome, draft owners and cleared drafts.

    Args:
        pipeline_id: The pipeline.
        root: The project root, which holds the frozen document; ``None``
            reads no document, so no node is draft-mode.

    Returns:
        What was recorded.
    """
    from ..execution.draft import qualified_draft
    from ..graph import document_node, draft_owners

    row = pipeline_rows({pipeline_id}).get(pipeline_id)
    document = frozen_document(root, pipeline_id) if root is not None else None
    owners: dict[str, str] = {}
    drafts: list[str] = []
    if document is not None:
        try:
            by_node = draft_owners(document)
        except ValueError:  # the document's wiring has a cycle
            by_node = {}
        for node_id, owner in by_node.items():
            owning = document_node(document, owner) or {}
            name = qualified_draft(str(owning.get("module")), str(owning.get("method")))
            owners[node_id] = name
            if name not in drafts and node_id == owner:
                drafts.append(name)
    cleared: dict[str, str] = {}
    if row is not None and (reason := (row.cleared_reason or "").strip()):
        cleared = dict(cleared_parts(reason, list(row.drafts or drafts)))
    return StoredPipeline(status=row.status if row is not None else None,
                          draft_owners=owners, cleared=cleared)


def _unrecorded_state(status: str, **extra: Any) -> dict[str, Any]:
    """The state of a method node without rows or steps; push fields always present."""
    return {"status": status, **extra, "push_state": "deferred",
            "push_pending_count": 0, "push_failed_count": 0}


@task(
    purpose="Settle each method node with no row and no draft step: pending "
            "while the pipeline is live; once it has ended, cleared with its "
            "draft's recorded reason when it is draft-mode and the stored "
            "cleared reason names its owning draft, else no_record (the record "
            "says nothing about it; never a guessed completed)",
    inputs="The step map, the projected node states, the thread's liveness, "
           "what Execution recorded about the ended pipeline",
    outputs="Node states for every method node; push fields always present",
)
def settle_unstarted_nodes(
    step_map: dict[str, str],
    node_states: dict[str, dict[str, Any]],
    thread_alive: bool,
    stored: StoredPipeline | None = None,
) -> dict[str, dict[str, Any]]:
    """Settle the method nodes that have no rows and no draft steps.

    Args:
        step_map: Each canvas node id mapped to its method name.
        node_states: The projected node states; not modified.
        thread_alive: Whether the pipeline's run thread is still alive;
            ``False`` means the pipeline has ended.
        stored: What Execution recorded about the ended pipeline; ``None``
            reads as nothing recorded (no node is draft-mode or cleared).

    Returns:
        The node states with every method node present.
    """
    stored = stored or StoredPipeline()
    settled = dict(node_states)
    for node_id, method_name in step_map.items():
        if not method_name or node_id in settled:
            continue
        if thread_alive:
            # Not started yet: it may still run.
            settled[node_id] = _unrecorded_state("pending")
            continue
        owner = stored.draft_owners.get(node_id)
        reason = stored.cleared.get(owner) if owner is not None else None
        if reason is not None:
            settled[node_id] = _unrecorded_state("cleared", cleared_reason=reason)
        else:
            settled[node_id] = _unrecorded_state("no_record")
    return settled


#: How the status route words each pipeline status ``pipeline_status`` gives.
CANVAS_OVERALL_STATUS = {
    PIPELINE_RUNNING: "running",
    PIPELINE_SUCCEEDED: "completed",
    PIPELINE_FAILED: "failed",
    PIPELINE_CANCELLED: "cancelled",
    PIPELINE_MIXED: "completed_with_failures",
}


def _node_runs(node_state: dict[str, Any]) -> list[tuple[str, str | None]]:
    """The runs a node state stands for, as ``(status, cancel_reason)``.

    A node with rows stands for its tally, one status per row; its
    cancelled rows carry the reasons its ``cancel_reason_tally`` counts, and
    any cancelled row beyond those recorded none. A node without a tally
    stands for its display state: ``mixed`` is a completed and a failed run,
    ``completed`` one completed run, a state that has not ended
    (``running``, ``unknown``) one running run, ``pending`` none (it is
    counted as pending instead), and ``no_record`` and ``cleared`` none
    (nothing is recorded for them, and they are never pending).
    """
    tally = node_state.get("tally")
    if tally:
        reasons = [reason
                   for reason, n in node_state.get("cancel_reason_tally", {}).items()
                   for _ in range(n)]
        runs: list[tuple[str, str | None]] = []
        for status, n in tally.items():
            for _ in range(n):
                reason = reasons.pop() if status == "cancelled" and reasons else None
                runs.append((status, reason))
        return runs
    status = node_state["status"]
    if status in ("pending", "no_record", "cleared"):
        return []
    if status == "mixed":
        return [("completed", None), ("failed", None)]
    if status in ("completed", "failed", "cancelled"):
        return [(status, None)]
    return [("running", None)]


@task(
    purpose="Derive the pipeline's overall status, in the route's words: for "
            "an ended pipeline the outcome Execution stored, when it has one "
            "that is not running; otherwise the pipeline status rule over the "
            "nodes' run statuses with each cancelled row's reason (an "
            "engine-side reason fails a pipeline in which nothing completed) "
            "and the pending nodes, a no_record or cleared node standing for "
            "no run; an ended thread with an error and a node with no record "
            "(or no node) is failed, or cancelled when the user asked for a "
            "cancel and no node failed",
    inputs="The settled node states, the thread's liveness, the job's recorded "
           "error, whether the user asked for a cancel, the stored outcome",
    outputs="The overall status; once ended, always a word that ends polling",
)
def derive_overall_status(
    node_states: dict[str, dict[str, Any]], thread_alive: bool, error: Any,
    cancel_requested: bool = False, stored_status: str | None = None,
) -> str:
    """Derive the overall status of a pipeline.

    An ended pipeline (its thread no longer alive) reads the outcome
    Execution stored on its ``pipeline_runs`` row, so the canvas and
    History's pipeline list say the same thing. Without one, or while the
    row still says running, and for a live pipeline, the word comes from
    Execution's ``pipeline_status``, the one rule History's pipeline summary
    uses too, over the runs the node states stand for (each status, and each
    cancelled row's reason) and the number of nodes still pending; its
    ``succeeded`` reads ``completed`` here and its ``mixed``
    ``completed_with_failures``. Only a live pipeline has pending nodes, so
    an ended one always reads a word that ends polling.

    Args:
        node_states: The settled node states.
        thread_alive: Whether the pipeline's run thread is still alive;
            ``False`` means the pipeline has ended.
        error: The job's recorded error, or ``None``.
        cancel_requested: Whether the user asked for the pipeline to be
            cancelled.
        stored_status: The outcome stored on the pipeline's row (a
            ``pipeline_status`` word), or ``None`` without a row.

    Returns:
        ``pending``, ``running``, ``failed``, ``cancelled``,
        ``completed_with_failures`` or ``completed``.
    """
    if (not thread_alive and stored_status != PIPELINE_RUNNING
            and stored_status in CANVAS_OVERALL_STATUS):
        return CANVAS_OVERALL_STATUS[stored_status]

    statuses = [ns["status"] for ns in node_states.values()]
    if not statuses and thread_alive:
        return "pending"
    runs = [run for ns in node_states.values() for run in _node_runs(ns)]
    pending = sum(1 for s in statuses if s == "pending")
    overall = CANVAS_OVERALL_STATUS[pipeline_status(runs, pending)]

    # A dead thread with an error is terminal. A node with no record will
    # never start, so the pipeline failed -- whether nothing ran at all or
    # some nodes finished before the failure. Without this a pipeline whose
    # step was refused before writing a row reports completed. A user
    # cancel also ends the thread with an error and can leave nodes with no
    # record; that pipeline was cancelled, unless a node had already
    # failed, since a real failure dominates a cancellation.
    if not thread_alive and error and (
        not statuses or any(s == "no_record" for s in statuses)
    ):
        overall = "failed"
        if cancel_requested and not any(s == "failed" for s in statuses):
            overall = "cancelled"
    return overall


@task(
    purpose="Read the pipeline's captured stdout, then its stderr under a "
            "separator, from the log directory",
    inputs="The pipeline's log directory, or None",
    outputs="The log text; empty when there is no directory or no file",
)
def read_pipeline_log(log_dir: str | None) -> str:
    """Read a pipeline's captured log files.

    Args:
        log_dir: The pipeline's log directory, or ``None``.

    Returns:
        The stdout log, followed by the stderr log under a separator.
    """
    log_content = ""
    if log_dir:
        log_path = Path(log_dir)
        stdout_log = log_path / "stdout.log"
        stderr_log = log_path / "stderr.log"
        if stdout_log.exists():
            log_content += stdout_log.read_text(encoding="utf-8", errors="replace")
        if stderr_log.exists():
            stderr_text = stderr_log.read_text(encoding="utf-8", errors="replace")
            if stderr_text:
                log_content += "\n--- STDERR ---\n" + stderr_text
    return log_content


@workflow(
    purpose="Aggregate a submitted pipeline's status: read its run and output "
            "rows and its draft steps, tally each node, project the node "
            "states, read what Execution stored about it once it has ended, "
            "settle the method nodes without a record (pending while live; "
            "cleared or no_record once ended), derive the overall status "
            "(the stored outcome once ended), and read the log",
    inputs="The pipeline id, its step map, its thread's liveness, its recorded "
           "error, its log directory, whether the user asked for a cancel, "
           "the project root",
    outputs="PipelineStatus: overall status, node states, log",
)
def aggregate_pipeline_status(
    pipeline_id: str,
    step_map: dict[str, str],
    thread_alive: bool,
    error: Any,
    log_dir: str | None,
    cancel_requested: bool = False,
    root: Path | None = None,
) -> PipelineStatus:
    """Aggregate the status of a submitted pipeline.

    Args:
        pipeline_id: The pipeline id (the job id).
        step_map: Each canvas node id mapped to its method name.
        thread_alive: Whether the pipeline's run thread is still alive.
        error: The job's recorded error, or ``None``.
        log_dir: The pipeline's log directory, or ``None``.
        cancel_requested: Whether the user asked for the pipeline to be
            cancelled.
        root: The project root, where the draft-mode nodes' draft steps
            and the frozen document are read; ``None`` reads neither.

    Returns:
        The pipeline's aggregated status.
    """
    口 = AutoStep(step_num=1, name="Read the pipeline's run and output rows")
    runs, outputs = read_pipeline_rows(pipeline_id)

    口 = AutoStep(step_num=2, name="Read the pipeline's draft steps")
    draft_runs = read_draft_step_records(pipeline_id, root)

    口 = AutoStep(step_num=3, name="Tally each node")
    tallies = tally_nodes([*runs, *draft_runs], outputs)

    口 = AutoStep(step_num=4, name="Project the node states")
    node_states = project_node_states(step_map, tallies)

    stored: StoredPipeline | None = None
    if not thread_alive:
        口 = AutoStep(step_num=5, name="Read what Execution stored about the ended pipeline")
        stored = read_stored_pipeline(pipeline_id, root)

    口 = AutoStep(step_num=6, name="Settle the method nodes without a record")
    node_states = settle_unstarted_nodes(step_map, node_states, thread_alive, stored)

    口 = AutoStep(step_num=7, name="Derive the overall status")
    overall = derive_overall_status(node_states, thread_alive, error,
                                    cancel_requested,
                                    stored.status if stored is not None else None)

    口 = AutoStep(step_num=8, name="Read the log")
    log = read_pipeline_log(log_dir)

    return PipelineStatus(
        overall_status=overall,
        node_states=node_states,
        log=log,
    )
