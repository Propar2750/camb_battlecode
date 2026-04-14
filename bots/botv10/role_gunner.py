# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Gunner mixin."""

from cambc import Controller


class GunnerMixin:
    """Mixin for gunner unit: auto-target and fire, never at friendly bots."""

    def _run_gunner(self, ct: Controller):
        """Gunner unit: fire at enemies in range. Skip if friendly bot on target tile."""
        target = ct.get_gunner_target()
        if target is None or not ct.can_fire(target):
            return
        # Check if a friendly builder bot is on the target tile
        my_team = ct.get_team()
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                continue
            upos = ct.get_position(uid)
            if upos.x == target.x and upos.y == target.y:
                return  # friendly bot in the way, don't fire
        ct.fire(target)
