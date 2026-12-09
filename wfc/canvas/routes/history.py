"""History routes: runs, lineage, pickers, run edits, and pipeline documents."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel
from sqlmodel import select

from ... import layout
from ...persistence import Run, get_session
from ..models import DraftStep, DraftStepDetail, DraftStepsResponse, PipelineCleared
from ..pipeline_documents import editable_pipeline, lineage_pipeline
from ..refusals import NoProjectError, Refused, refuse
from ..state import _require_provider

router = APIRouter()


def _list_filters(status: str | None, pipeline: str | None, method: str | None,
                  sample: str | None, limit: int | None):
    """The list routes' query as Execution's filters; ``None`` when none is set.

    A method not named ``module.method`` or a limit below 1 is a 400.
    """
    from ...execution.pipeline_list import ListFilters

    if (status, pipeline, method, sample, limit) == (None,) * 5:
        return None
    try:
        return ListFilters(status=status, pipeline=pipeline, method=method,
                           sample=sample, limit=limit)
    except ValueError as exc:
        raise refuse(400, "invalid_input", str(exc)) from exc


@router.get("/api/wfc/runs")
def get_wfc_runs(status: str | None = None, pipeline: str | None = None,
                 method: str | None = None, sample: str | None = None,
                 limit: int | None = None):
    """Return the runs, those the filters keep; with none, every run.

    Args:
        status: Only runs with this status, as listed (``success``,
            ``failed``, ``running``, ``cancelled``).
        pipeline: Only this pipeline's runs, by its id.
        method: Only this method's runs, as ``module.method``.
        sample: Only runs on this sample.
        limit: Only the newest this many runs. No default.
    """
    # Plain `def` (not `async def`) so FastAPI dispatches to a threadpool.
    # The provider method is sync (DB + filesystem I/O); under `async def`
    # it would block the event loop and queue every other request behind
    # it — felt most painfully by the history tab when the user clicks
    # between runs while a slow /artifacts call is in flight.
    filters = _list_filters(status, pipeline, method, sample, limit)
    return _require_provider().get_all_runs(filters)


class PipelineSummary(BaseModel):
    """One pipeline as History's Pipelines view lists it."""

    pipelineId: str
    #: ``running``, ``succeeded``, ``failed``, ``cancelled`` or ``mixed``.
    status: str
    #: The runs the pipeline's frozen document expects; None without one.
    expected: int | None = None
    #: How many of its steps completed (ran, or reused a run).
    done: int = 0
    #: The pipeline's method nodes by document id, in document order.
    nodeOrder: list[str] | None = None
    #: The pipeline's name, else None (shown as its id).
    name: str | None = None
    #: When it started, ISO 8601 UTC; None when not known.
    startedAt: str | None = None
    #: Whether it ran in draft mode (it holds a draft node).
    draftMode: bool = False
    #: Its drafts as ``<module>.<method>``, in document order.
    drafts: list[str] = []
    #: The draft-mode steps it ran, existing or cleared.
    draftStepCount: int = 0
    #: Its draft steps that still exist (History's DRAFT rows).
    draftSteps: list[DraftStep] = []
    #: The greyed line once its draft steps are cleared; None while they exist.
    cleared: PipelineCleared | None = None


@router.get("/api/wfc/pipelines", response_model=list[PipelineSummary])
def get_wfc_pipelines(status: str | None = None, pipeline: str | None = None,
                      method: str | None = None, sample: str | None = None,
                      limit: int | None = None):
    """Return each pipeline's status, the runs it expects and the steps it completed.

    Each pipeline also names whether it ran in draft mode, its drafts, its
    draft-step count, the draft steps that still exist and, once they are
    cleared, the one line that says why.

    Args:
        status: Only pipelines with this status.
        pipeline: Only this pipeline, by its id.
        method: Only pipelines that ran this method (``module.method``).
        sample: Only pipelines that ran on this sample.
        limit: Only the newest this many, by start. No default.
    """
    filters = _list_filters(status, pipeline, method, sample, limit)
    return _require_provider().get_pipeline_summaries(filters)


@router.get("/api/wfc/draft-steps", response_model=DraftStepsResponse)
def get_wfc_draft_steps(pipeline_id: str | None = None):
    """Every draft step that still exists, for Lineages and Descendants.

    Args:
        pipeline_id: Only the draft steps of this pipeline run.
    """
    from .. import draft_views

    root = Path(_require_provider().project_root).resolve()
    return {"steps": draft_views.draft_steps(root, pipeline_id)}


def _draft_step_refused(exc: Exception) -> Refused:
    """A malformed draft string is a 400 showing the full form; a gone step a 404."""
    from ...execution.draft import DRAFT_REF_FORM

    text = str(exc)
    if DRAFT_REF_FORM in text:
        return refuse(400, "invalid_input", text)
    return refuse(404, "not_found", text)


@router.get("/api/wfc/draft-step", response_model=DraftStepDetail)
def get_wfc_draft_step(ref: str):
    """History's run panel for one draft step.

    Args:
        ref: The draft string, ``draft:<module>.<method>/<node>@<sample>``.
            A malformed string is a 400 showing the full form; a draft step
            that is gone is a 404 saying why.
    """
    from ...execution.draft import DraftRefError
    from .. import draft_views

    root = Path(_require_provider().project_root).resolve()
    try:
        return draft_views.draft_step_detail(ref, root)
    except DraftRefError as exc:
        raise _draft_step_refused(exc) from exc


@router.get("/api/wfc/draft-step/artifact")
def get_wfc_draft_step_artifact(ref: str, name: str):
    """Serve one file of a draft step's folder.

    Args:
        ref: The draft string.
        name: The file's name inside the step's folder.
    """
    from fastapi.responses import FileResponse

    from ...execution.draft import DraftRefError
    from .. import draft_views

    root = Path(_require_provider().project_root).resolve()
    try:
        path = draft_views.draft_step_file(ref, name, root)
    except DraftRefError as exc:
        raise _draft_step_refused(exc) from exc
    except FileNotFoundError as exc:
        raise refuse(404, "not_found", str(exc)) from exc
    return FileResponse(path, filename=path.name)


@router.get("/api/wfc/run/{run_id}")
def get_wfc_run(run_id: str):
    run = _require_provider().get_run(run_id)
    if run is None:
        raise refuse(404, "not_found", f"Run not found: {run_id}")
    return run


@router.get("/api/wfc/modules")
def get_wfc_modules():
    return _require_provider().get_modules()



@router.get("/api/wfc/methods")
def get_wfc_methods():
    return _require_provider().get_methods()


@router.get("/api/wfc/samples")
def get_wfc_samples():
    """Return detailed info for all registered samples."""
    return _require_provider().get_samples_detail()


@router.get("/api/wfc/completed-runs")
def get_wfc_completed_runs():
    """Return completed runs with output slots for Run Reference nodes."""
    return _require_provider().get_completed_runs()


@router.get("/api/wfc/run/{run_id}/cancelled-descendants")
def get_wfc_cancelled_descendants(run_id: str):
    """Return runs cancelled because ``run_id`` (or its subtree) failed."""
    return _require_provider().get_cancelled_descendants(run_id)


# ---------------------------------------------------------------------------
# Pre-substitution editable sidecar for History "Open in canvas"
# ---------------------------------------------------------------------------


@router.get("/api/workflow/{pipeline_id}/editable")
def get_pipeline_editable(pipeline_id: str):
    """Return the pre-substitution pipeline JSON (with variables + {$var}).

    Falls back to ``pipeline.json`` (post-substitution) for a run that has
    no editable sidecar.
    """
    return editable_pipeline(pipeline_id)


# ---------------------------------------------------------------------------
# Load-in-Canvas endpoints
# ---------------------------------------------------------------------------


@router.get("/api/pipelines/{pipeline_id}/document")
def get_pipeline_document(pipeline_id: str):
    """Return the run's literal frozen ``pipeline.json``.

    Reads ``<project_root>/.wfc/runs/pipelines/<pipeline_id>/pipeline.json`` —
    written at submission time for canvas runs, frozen at run start by
    ``run_pipeline`` for CLI runs, and the same file
    ``WfcProvider._load_bundled_samples`` consumes for fan-in sample
    resolution. Returns the parsed JSON document as-is so the canvas can
    hand it to ``loadPipeline()`` without transformation.

    404 when the file does not exist (the pipeline was authored but
    never reached the snake-gen / run-generation stage).
    """
    provider = _require_provider()
    pipeline_json = layout.pipeline_doc_path(provider.project_root, pipeline_id)
    if not pipeline_json.exists():
        raise refuse(
            404, "not_found",
            f"Pipeline document not found for {pipeline_id}",
        )
    try:
        return json.loads(pipeline_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise refuse(
            500, "unreadable",
            f"Pipeline document for {pipeline_id} is unreadable: {exc}",
        ) from exc


@router.get("/api/pipelines/{pipeline_id}/download")
def download_pipeline_document(pipeline_id: str):
    """Serve a pipeline run's frozen ``pipeline.json`` as a file download.

    The file is the run's frozen copy byte for byte: enrichment wrote every
    method node's resolved version into it, so running the downloaded
    document again runs the same versions.

    Status codes:
      - 200 with the file as an ``attachment`` named
        ``<pipeline_id>.pipeline.json``
      - 400 for an id that names no single pipeline directory
      - 404 when the pipeline has no frozen document
    """
    from fastapi.responses import FileResponse

    if not pipeline_id or pipeline_id in {".", ".."} or any(
            sep in pipeline_id for sep in ("/", "\\")):
        raise refuse(400, "invalid_input",
                            f"Not a pipeline id: {pipeline_id!r}")
    provider = _require_provider()
    pipeline_json = layout.pipeline_doc_path(provider.project_root, pipeline_id)
    if not pipeline_json.is_file():
        raise refuse(
            404, "not_found",
            f"Pipeline document not found for {pipeline_id}",
        )
    return FileResponse(pipeline_json, media_type="application/json",
                        filename=f"{pipeline_id}.pipeline.json")


@router.get("/api/pipelines/demo")
def get_demo_pipeline():
    """Return ``<project_root>/demo-pipeline.json`` (written by ``wfc demo``).

    Consumed by the ``?pipeline=demo`` URL param in the canvas, which hands
    the document to ``loadPipeline()`` so each node's real slots resolve
    against the registry. 404 when no demo is scaffolded — inert in a
    normal project.
    """
    provider = _require_provider()
    pipeline_json = Path(provider.project_root) / "demo-pipeline.json"
    if not pipeline_json.exists():
        raise refuse(
            404, "not_found",
            "No demo pipeline in this project — run `wfc demo` first.",
        )
    try:
        return json.loads(pipeline_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise refuse(
            500, "unreadable",
            f"demo-pipeline.json is unreadable: {exc}",
        ) from exc


@router.get("/api/runs/{run_id}/lineage-pipeline")
def get_run_lineage_pipeline(run_id: str):
    """Return a synthesized literal-only lineage pipeline for ``run_id``.

    Walks ``parentRunIds`` from the clicked run back to roots — through
    pipeline boundaries — and synthesizes a flat literal-only pipeline
    JSON suitable for the canvas's ``loadPipeline()``. See
    ``wfc.lineage.synthesis`` for the algorithm.

    Status codes:
      - 200 with synthesized JSON on success
      - 404 if the run id is unknown
      - 422 if synthesis fails (cycle defense, malformed ancestor chain),
        or if the lineage holds a run whose record carries no version
        identity, so its node cannot be pinned to the version it ran; the
        ``detail`` names each such run and the canvas shows it as written
    """
    return lineage_pipeline(run_id)


class RunPatchRequest(BaseModel):
    """Partial update for a Run's user-editable metadata.

    All fields are optional; missing fields are left unchanged. `nid`
    writes through to `Run.nid` (provenance table); the rest upsert a
    `RunAnnotation` row.

    `archived` is a bool at the API boundary and maps to the nullable
    `archived_at` timestamp column: ``true`` sets it to now, ``false``
    clears it.
    """
    nid: str | None = None
    favorite: bool | None = None
    tags: list[str] | None = None
    archived: bool | None = None


@router.patch("/api/wfc/run/{run_id}")
def patch_wfc_run(run_id: str, patch: RunPatchRequest):
    """Partial-update a run's user-editable metadata."""
    from wfc.persistence import RunAnnotation

    try:
        rid_int = int(run_id)
    except ValueError as exc:
        raise refuse(400, "invalid_input", f"Invalid run id: {run_id}") from exc

    with get_session() as session:
        run = session.get(Run, rid_int)
        if run is None:
            raise refuse(404, "not_found", f"Run not found: {run_id}")

        if patch.nid is not None:
            run.nid = patch.nid or None  # empty string clears the override
            session.add(run)

        if (
            patch.favorite is not None
            or patch.tags is not None
            or patch.archived is not None
        ):
            ann = session.exec(
                select(RunAnnotation).where(RunAnnotation.run_id == rid_int)
            ).first()
            if ann is None:
                ann = RunAnnotation(run_id=rid_int)
            if patch.favorite is not None:
                ann.favorite = patch.favorite
            if patch.tags is not None:
                ann.tags = list(patch.tags)
            if patch.archived is not None:
                ann.archived_at = datetime.now(UTC) if patch.archived else None
            ann.updated_at = datetime.now(UTC)
            session.add(ann)

        session.commit()

    # Invalidate the in-memory cache so the next /api/wfc/runs call reflects
    # the change. Skip silently if no provider is configured (e.g. during
    # tests or before a project is loaded) — the DB write already landed.
    try:
        _require_provider()._loaded = False
    except NoProjectError:
        pass
    return {"ok": True}
