# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Conveyor patrol mixin: STUB.

Planned responsibility: patrol friendly conveyor chains, heal damaged
conveyors, and attack enemy bots harassing the chain. Dispatched when
self.role == ROLE_CONVEYOR_PATROL.

Spawn gating (see constants.py):
    MAX_CONVEYOR_PATROL, CONVEYOR_PATROL_TI_THRESHOLD, CONVEYOR_PATROL_ROUND_THRESHOLD.
    MAX_CONVEYOR_PATROL is 0 by default — role is feature-flagged off until
    implementation lands. Flip it up in constants.py to enable.
"""

from __future__ import annotations

from cambc import Controller


class ConveyorPatrolMixin:
    """Mixin for the conveyor-patrol role. Stub — no behaviour yet."""

    def _run_conveyor_patrol(self, ct: Controller):
        """Entry point — no-op stub."""
        return
