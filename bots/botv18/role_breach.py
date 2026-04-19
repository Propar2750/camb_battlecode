# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 - Breach mixin: auto-fire along facing direction.

Breach: vision r²=2, attack r²=24, 180° cone, fixed facing at build time.
Fires every round at the tile 3 steps along its facing direction (dist²=9).

Public API (BreachMixin):
    _run_breach(ct) - main dispatch from main.run() for EntityType.BREACH.
"""

from cambc import Controller, Position


class BreachMixin:
    """Mixin for breach turret: auto-fire at fixed point along facing direction."""

    def _run_breach(self, ct: Controller):
        pos = ct.get_position()
        rnd = ct.get_current_round()
        direction = ct.get_direction()
        dx, dy = direction.delta()
        target = Position(pos.x + 3 * dx, pos.y + 3 * dy)
        print(f"BREACH [R{rnd}] at ({pos.x},{pos.y}) dir={direction} target=({target.x},{target.y}) ammo={ct.get_ammo_amount()}")
        if ct.can_fire(target):
            ct.fire(target)
            print(f"BREACH [R{rnd}] FIRED at ({target.x},{target.y})")
