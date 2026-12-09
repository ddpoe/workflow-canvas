"""The pipeline documents History opens in the canvas, read for every route that opens one.

History's Open in Canvas (a pipeline's editable form) and Open lineage (a
run's synthesized lineage pipeline) read here, and so does the agent's draw
(``routes/canvas.py``), so a draw names a pipeline or a run exactly as
History does and is refused the same way. Each reader returns the document
or raises the routes' refusal.
"""

from __future__ import annotations

import json
from typing import Any

from .. import layout
from .refusals import refuse
from .state import _require_provider


def editable_pipeline(pipeline_id: str) -> Any:
    """The pre-substitution pipeline JSON (with variables + {$var}).

    Falls back to ``pipeline.json`` (post-substitution) for a run that has
    no editable sidecar.

    Raises:
        Refused: 404 ``not_found`` when the pipeline has neither file; 500
            ``unreadable`` when the file does not parse.
    """
    provider = _require_provider()
    base_dir = layout.pipeline_run_dir(provider.project_root, pipeline_id)
    editable = base_dir / "pipeline.editable.json"
    fallback = base_dir / "pipeline.json"
    src = editable if editable.exists() else fallback
    if not src.exists():
        raise refuse(
            404, "not_found",
            f"Pipeline editable form not found for {pipeline_id}",
        )
    try:
        return json.loads(src.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise refuse(
            500, "unreadable",
            f"Pipeline editable form for {pipeline_id} unreadable: {exc}",
        ) from exc


def lineage_pipeline(run_id: str) -> Any:
    """A synthesized literal-only lineage pipeline for ``run_id``.

    Walks ``parentRunIds`` from the run back to roots, through pipeline
    boundaries (``wfc.lineage.synthesis``).

    Raises:
        Refused: 404 ``not_found`` for an unknown run; 422 ``invalid_input``
            when synthesis fails (a cycle, a malformed ancestor chain, or a
            run whose record carries no version identity).
    """
    from ..lineage import LineageSynthesisError, synthesize_lineage_pipeline

    provider = _require_provider()
    if provider.get_run(run_id) is None:
        raise refuse(404, "not_found", f"Run not found: {run_id}")
    try:
        return synthesize_lineage_pipeline(provider.run_records(), run_id)
    except LineageSynthesisError as exc:
        raise refuse(422, "invalid_input", str(exc)) from exc
