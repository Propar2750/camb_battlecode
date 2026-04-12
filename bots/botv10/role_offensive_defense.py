# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Offensive Defense mixin: stub for aggressive defense near core."""
from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional
from cambc import Controller, Position


class OffensiveDefenseMixin:
    """Mixin for offensive defense role — spawned on-demand when core detects enemies.
    Higher priority than marker guard and defender."""

    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    core_pos: Optional[Position]
    _odef_phase: Optional[str]
    _odef_target: Optional[tuple]

    def _run_offensive_defense(self, ct: Controller):
        """Offensive defense: stub — behavior to be implemented."""
        pass
