# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — AxAttack mixin: stub.

Spawning logic, role wiring, and behavior are not implemented yet.
"""
from __future__ import annotations

from collections import namedtuple
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional

from cambc import Controller, EntityType


AxAttackVision = namedtuple("AxAttackVision", ["convs", "bots", "turrets"])

_CONVEYOR_TYPES = (
    EntityType.CONVEYOR,
    EntityType.SPLITTER,
    EntityType.BRIDGE,
    EntityType.ARMOURED_CONVEYOR,
)
_TURRET_TYPES = (
    EntityType.GUNNER,
    EntityType.SENTINEL,
    EntityType.BREACH,
    EntityType.LAUNCHER,
)


class AxAttackMixin:
    """Mixin for ax_attack role — stub, behavior TBD.

    Inherits (via Player MRO):
        _find_damaged_friendly_buildings(ct) -> list[(x, y)]   from SharedBotMixin
    """

    def _find_damaged_friendly_buildings(self, ct: Controller) -> list: ...

    def _axa_scan_vision(self, ct: Controller) -> AxAttackVision:
        """Count enemy entities in the bot's vision (r²≤20).

        Returns AxAttackVision(convs, bots, turrets):
            convs   — enemy conveyors, splitters, bridges, armoured conveyors
            bots    — enemy builder bots
            turrets — enemy gunners, sentinels, breaches, launchers
        """
        my_team = ct.get_team()
        convs = 0
        turrets = 0
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in _CONVEYOR_TYPES:
                convs += 1
            elif etype in _TURRET_TYPES:
                turrets += 1

        bots = 0
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            if ct.get_entity_type(uid) == EntityType.BUILDER_BOT:
                bots += 1

        return AxAttackVision(convs=convs, bots=bots, turrets=turrets)

    def _run_ax_attack(self, ct: Controller):
        """Stub entry point. No behavior implemented."""
        return
