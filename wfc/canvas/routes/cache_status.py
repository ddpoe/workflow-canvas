"""Cache-status route: what the posted pipeline would do if it ran now.

A thin caller of ``wfc.execution.cache_status``. It accepts the document
the run route accepts and returns one row per target with its status, the
reason on a blocked row, the source run on a cached or outputs-missing row,
and each output's location. A document the load refuses is data in the
response (``blocked_reason``); one the validator refuses is an HTTP 400
naming every refusal, as the run route answers it. The answer's shape is
``wfc.canvas.cache_status_view``'s, which the validate route shares.
"""

from __future__ import annotations

from fastapi import APIRouter

from ..cache_status_view import cache_status_response
from ..models import CacheStatusResponse, PipelineInput
from ..refusals import refuse

router = APIRouter()


@router.post("/api/wfc/cache-status", response_model=CacheStatusResponse)
def post_cache_status(pipeline: PipelineInput) -> CacheStatusResponse:
    """Predict each target's cache status for the posted pipeline document.

    Read-only: nothing is written, no env is captured, nothing is restored
    or pulled.
    """
    from ...execution.cache_status import cache_status
    from ...execution.validation import PipelineRefusedError
    from ..submission import submitted_document

    try:
        report = cache_status(submitted_document(pipeline))
    except PipelineRefusedError as exc:
        raise refuse(400, "invalid_input", str(exc)) from exc
    return cache_status_response(report)
