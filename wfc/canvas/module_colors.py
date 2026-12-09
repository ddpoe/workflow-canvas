"""The modules' colours as the Canvas API reads them, for every route that shows one.

Registration owns the colour store (``wfc.registration.assign_module_colors``);
this module reads it for the served project and spells its refusal in the
API's words. The Registry's module routes and the builder's palette both
read colours here, so every view shows the same one.
"""

from __future__ import annotations

from ..registration import assign_module_colors
from .refusals import refuse
from .state import _server_project_root


def module_colors(names: list[str]) -> dict[str, str]:
    """Every module's stored colour, storing (and committing) any missing one first.

    Args:
        names: The registered modules' names in registration order.

    Raises:
        Refused: 500 when the store is malformed or git refused its commit.
    """
    try:
        return assign_module_colors(_server_project_root().resolve(), names).colors
    except (ValueError, RuntimeError) as exc:
        raise refuse(500, "write_failed", str(exc)) from exc
