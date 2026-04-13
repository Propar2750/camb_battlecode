# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Sentinel mixin: priority-based targeting and firing."""

from cambc import Controller, EntityType, Position

_ENEMY_TURRET_ETYPES = frozenset((
    EntityType.GUNNER, EntityType.SENTINEL, EntityType.BREACH,
))

_ENEMY_CONVEYOR_ETYPES = frozenset((
    EntityType.CONVEYOR, EntityType.SPLITTER,
    EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE,
))


class SentinelMixin:
    """Mixin for sentinel turret: fire at enemies with priority
    bots > turrets > conveyors > barriers."""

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

        # Single pass over buildings: classify into turrets, conveyors, barriers
        best_turret = None
        best_turret_dist = float('inf')
        best_conveyor = None
        best_conveyor_dist = float('inf')
        best_barrier = None
        best_barrier_dist = float('inf')
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                etype = ct.get_entity_type(bid)
                epos = ct.get_position(bid)
                d = pos.distance_squared(epos)
                if etype in _ENEMY_TURRET_ETYPES:
                    if d < best_turret_dist:
                        best_turret_dist = d
                        best_turret = epos
                elif etype in _ENEMY_CONVEYOR_ETYPES:
                    if d < best_conveyor_dist:
                        best_conveyor_dist = d
                        best_conveyor = epos
                elif etype == EntityType.BARRIER:
                    if d < best_barrier_dist:
                        best_barrier_dist = d
                        best_barrier = epos

        # Priority 2: enemy turrets
        if best_turret is not None and ct.can_fire(best_turret):
            ct.fire(best_turret)
            return

        # Priority 3: enemy conveyors/bridges/splitters
        if best_conveyor is not None and ct.can_fire(best_conveyor):
            ct.fire(best_conveyor)
            return

        # Priority 4: enemy barriers
        if best_barrier is not None and ct.can_fire(best_barrier):
            ct.fire(best_barrier)
