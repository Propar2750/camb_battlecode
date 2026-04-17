# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Bot v18 — Ax conveyor builder mixin: STUB.

Planned responsibility: build/maintain conveyor lines dedicated to routing raw
axionite from ax harvesters to foundries (and refined axionite onward to the
core), keeping the ax pipeline separate from the titanium pipeline.

Spawn gating (see constants.py):
    MAX_AX_CONVEYOR, AX_CONVEYOR_TI_THRESHOLD, AX_CONVEYOR_ROUND_THRESHOLD.
    MAX_AX_CONVEYOR is 0 by default — role is feature-flagged off until
    implementation lands. Flip it up in constants.py to enable.

State lives on Player with the `_axc_` prefix. Nothing is allocated yet; add
fields in main.py `__init__` under the `# --- Ax conveyor state ---` section
once behavior is implemented.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller

if TYPE_CHECKING:
    from typing import Optional
    from cambc import Position


class AxConveyorMixin:
    """Mixin for ax conveyor builder role. Stub — no behavior yet."""

    core_pos: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict

    def _run_ax_conveyor(self, ct: Controller):
        """Ax conveyor builder entry point. Currently a no-op stub."""
        return
