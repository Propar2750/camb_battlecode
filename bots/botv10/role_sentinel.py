# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Sentinel mixin: priority-based targeting and firing."""

from cambc import Controller, EntityType, Position

_ENEMY_TURRET_ETYPES = frozenset((
    EntityType.GUNNER, EntityType.SENTINEL, EntityType.BREACH,
))


class SentinelMixin:
    """Mixin for sentinel turret: fire at enemies with priority bots > turrets."""

    def _run_sentinel(self, ct: Controller):
        """Sentinel: scan for enemies, fire at highest-priority target."""
        my_team = ct.get_team()
        pos = ct.get_position()

        # Priority 1: enemy builder bots (closest first)
        best_bot = None
        best_bot_dist = float('inf')
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                epos = ct.get_position(uid)
                d = pos.distance_squared(epos)
                if d < best_bot_dist:
                    best_bot_dist = d
                    best_bot = epos

        if best_bot is not None and ct.can_fire(best_bot):
            ct.fire(best_bot)
            return

        # Priority 2: enemy turrets (closest first)
        best_turret = None
        best_turret_dist = float('inf')
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                if ct.get_entity_type(bid) in _ENEMY_TURRET_ETYPES:
                    epos = ct.get_position(bid)
                    d = pos.distance_squared(epos)
                    if d < best_turret_dist:
                        best_turret_dist = d
                        best_turret = epos

        if best_turret is not None and ct.can_fire(best_turret):
            ct.fire(best_turret)
