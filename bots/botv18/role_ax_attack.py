# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — AxAttack mixin: thin delegate to ConveyorAttackMixin.

The ax-chain attacker shares its entire driver with the Ti-chain attacker:
same turret FSM, same conveyor-extension + stop-distance logic, same
pathfinder (conveyor_astar). The only ax-specific piece is the role-exit
hook — AxConveyorMixin overrides _ca_on_turret_placed to keep the bot in
ROLE_AX_CONVEYOR / _axc_phase == "ax_attack" after a turret is placed, so
the FSM can keep maintaining it (teardown/reorient, vision-triggered
follow-up placements).
"""

from __future__ import annotations

from cambc import Controller


class AxAttackMixin:
    """Ax-attack role — delegates to the unified ConveyorAttackMixin driver."""

    def _run_ax_attack(self, ct: Controller):
        if not getattr(self, "_ax_logged_init", False):
            pos = ct.get_position()
            print(f"[AX r{ct.get_current_round()} ({pos.x},{pos.y})] init, delegating to CA, breach_attack=True")
            self._ax_logged_init = True
        self._breach_attack = True
        self._run_conveyor_attack(ct)
