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
    bots > core > turrets > conveyors > barriers."""

    def _run_sentinel(self, ct: Controller):
        """Sentinel: scan for enemies, fire at highest-priority target.
        Locks onto a target by entity ID and keeps firing until it's gone."""
        # Stick to current target if still fireable
        if self._sentinel_target_id is not None:
            try:
                tp = ct.get_position(self._sentinel_target_id)
                if ct.can_fire(tp):
                    ct.fire(tp)
                    return
            except Exception:
                pass
            self._sentinel_target_id = None

        my_team = ct.get_team()
        pos = ct.get_position()

        # Priority 1: enemy builder bots (closest first)
        best_bot = None
        best_bot_id = None
        best_bot_dist = float('inf')
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                epos = ct.get_position(uid)
                d = pos.distance_squared(epos)
                if d < best_bot_dist:
                    best_bot_dist = d
                    best_bot = epos
                    best_bot_id = uid

        if best_bot is not None and ct.can_fire(best_bot):
            self._sentinel_target_id = best_bot_id
            ct.fire(best_bot)
            return

        # Single pass over buildings: classify into core, turrets, conveyors, barriers
        best_core = None
        best_core_id = None
        best_core_dist = float('inf')
        best_turret = None
        best_turret_id = None
        best_turret_dist = float('inf')
        best_conveyor = None
        best_conveyor_id = None
        best_conveyor_dist = float('inf')
        best_barrier = None
        best_barrier_id = None
        best_barrier_dist = float('inf')
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                etype = ct.get_entity_type(bid)
                epos = ct.get_position(bid)
                d = pos.distance_squared(epos)
                if etype == EntityType.CORE:
                    if d < best_core_dist:
                        best_core_dist = d
                        best_core = epos
                        best_core_id = bid
                elif etype in _ENEMY_TURRET_ETYPES:
                    if d < best_turret_dist:
                        best_turret_dist = d
                        best_turret = epos
                        best_turret_id = bid
                elif etype in _ENEMY_CONVEYOR_ETYPES:
                    if d < best_conveyor_dist:
                        best_conveyor_dist = d
                        best_conveyor = epos
                        best_conveyor_id = bid
                elif etype == EntityType.BARRIER:
                    if d < best_barrier_dist:
                        best_barrier_dist = d
                        best_barrier = epos
                        best_barrier_id = bid

        # Priority 2: enemy core
        if best_core is not None and ct.can_fire(best_core):
            self._sentinel_target_id = best_core_id
            ct.fire(best_core)
            return

        # Priority 3: enemy turrets
        if best_turret is not None and ct.can_fire(best_turret):
            self._sentinel_target_id = best_turret_id
            ct.fire(best_turret)
            return

        # Priority 4: enemy conveyors/bridges/splitters
        if best_conveyor is not None and ct.can_fire(best_conveyor):
            self._sentinel_target_id = best_conveyor_id
            ct.fire(best_conveyor)
            return

        # Priority 5: enemy barriers
        if best_barrier is not None and ct.can_fire(best_barrier):
            self._sentinel_target_id = best_barrier_id
            ct.fire(best_barrier)
