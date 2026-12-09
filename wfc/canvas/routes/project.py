"""Project routes: load, refresh and report the history provider."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ... import layout
from .. import state
from ..refusals import NoProjectError, refuse
from ..state import _require_provider, _server_project_root
from ..wfc_provider import WfcProvider

router = APIRouter()


class WfcConfig(BaseModel):
    project_root: str


# =============================================================================
# WFC Provider -- configure / reload
# =============================================================================


@router.post("/api/wfc/load")
def load_wfc_data(config: WfcConfig):
    """Reload the history provider for the project this canvas serves.

    A canvas serves the one project it was launched in. Naming that project,
    in any spelling that resolves to it, reloads the provider. Naming any
    other project is refused with 409 and changes nothing: the canvas keeps
    serving its project, and the message says to start a canvas in the other.
    """
    served = _server_project_root()
    if not layout.same_path(config.project_root, served):
        raise refuse(
            409, "conflict",
            (
                f"This canvas serves the project at {served}. To work with "
                f"{config.project_root}, start a canvas there (run `wfc canvas` "
                f"from inside that project)."
            ),
        )
    try:
        state._wfc_provider = WfcProvider(str(served))
        state._wfc_provider.load()
        return {
            "status": "loaded",
            "path": str(served),
            "modules": len(state._wfc_provider.get_modules()),
            "methods": len(state._wfc_provider.get_methods()),
            "runs": len(state._wfc_provider.get_all_runs()),
        }
    except FileNotFoundError as exc:
        raise refuse(404, "not_found", str(exc)) from exc
    except Exception as exc:
        raise refuse(500, "load_failed", str(exc)) from exc


@router.post("/api/wfc/refresh")
def refresh_wfc_data():
    """Reload wfc data from the current project root."""
    prov = _require_provider()
    try:
        prov.load()
        return {
            "status": "refreshed",
            "path": str(prov.project_root),
            "modules": len(prov.get_modules()),
            "runs": len(prov.get_all_runs()),
        }
    except Exception as exc:
        raise refuse(500, "load_failed", str(exc)) from exc


# =============================================================================
# WFC History endpoints
# =============================================================================


class WfcStatus(BaseModel):
    """Whether a project is loaded, and the project this canvas serves."""

    loaded: bool
    #: The loaded provider's project; None when none is loaded.
    path: str | None
    #: The project the server serves; None when none resolves. wfc-mcp
    #: reads it to tell whose canvas answered.
    projectRoot: str | None
    #: The loaded project's module count; absent when none is loaded.
    modules: int | None = None
    #: The loaded project's run count; absent when none is loaded.
    runs: int | None = None


@router.get("/api/wfc/status", response_model=WfcStatus,
            response_model_exclude_unset=True)
def get_wfc_status():
    """Whether a project is loaded, and the project this canvas serves.

    ``projectRoot`` is the server's project (None when none resolves), so a
    caller that found the canvas by its address can tell whose it is.
    """
    try:
        project_root: str | None = str(state._server_project_root())
    except NoProjectError:
        project_root = None
    if state._wfc_provider is None:
        return {"loaded": False, "path": None, "projectRoot": project_root}
    return {
        "loaded": True,
        "projectRoot": project_root,
        "path": str(state._wfc_provider.project_root),
        "modules": len(state._wfc_provider.get_modules()),
        "runs": len(state._wfc_provider.get_all_runs()),
    }
