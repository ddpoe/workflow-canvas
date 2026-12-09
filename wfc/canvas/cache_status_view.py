"""The cache-status answer in the Canvas API's shape, for every route that predicts one.

Execution owns the prediction (``wfc.execution.cache_status``); this module
only spells its report as ``CacheStatusResponse``. The cache-status route and
the validate route (``predict_cache``) both answer with it.
"""

from __future__ import annotations

from .models import CacheStatusOutput, CacheStatusResponse, CacheStatusRowModel


def cache_status_response(report) -> CacheStatusResponse:
    """The cache-status answer for Execution's ``CacheStatusReport``.

    Args:
        report: The prediction (``wfc.execution.cache_status.cache_status``).

    Returns:
        Every target's row, or the load's refusal that blocks them all.
    """
    return CacheStatusResponse(
        rows=[
            CacheStatusRowModel(
                key=row.key,
                node_id=row.node_id,
                sample=row.sample,
                variant=row.variant,
                status=row.status,
                reason=row.reason,
                cache_key=row.cache_key,
                source_run_id=row.source_run_id,
                source_nid=row.source_nid,
                outputs=[CacheStatusOutput(slot=slot, location=location)
                         for slot, location in row.outputs],
                draft_mode=row.draft_mode,
            )
            for row in report.rows
        ],
        blocked_reason=report.blocked_reason,
    )
