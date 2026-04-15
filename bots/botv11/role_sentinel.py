# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v11 — Sentinel mixin: priority-based targeting and firing.

Avoids shooting friendly conveyors that feed ammo into this sentinel (upstream chain).
Uses BFS upstream walk via conveyor directions visible in sentinel's vision (r²=32).
"""

from cambc import Controller, EntityType, Position

from constants import _DIRECTION_TO_DELTA

_ENEMY_TURRET_ETYPES = frozenset((
    EntityType.GUNNER, EntityType.SENTINEL, EntityType.BREACH,
))

_ENEMY_CONVEYOR_ETYPES = frozenset((
    EntityType.CONVEYOR, EntityType.SPLITTER,
    EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE,
))

_ALL_CONV_ETYPES = frozenset((
    EntityType.CONVEYOR, EntityType.SPLITTER,
    EntityType.ARMOURED_CONVEYOR,
))


class SentinelMixin:
    """Mixin for sentinel turret: fire at enemies with priority
    bots > core > turrets > conveyors > barriers.
    Never fires at friendly conveyors in the upstream feeding chain."""

    def _sentinel_find_upstream_tiles(self, ct: Controller):
        """BFS upstream from sentinel position through enemy conveyors.
        Returns set of (x, y) enemy conveyor tiles that feed into this sentinel.
        Destroying these would cut off ammo supply."""
        my_team = ct.get_team()
        pos = ct.get_position()
        sx, sy = pos.x, pos.y

        # Build a map of enemy conveyor positions -> output tile
        conv_out = {}   # (x, y) -> (ox, oy)
        bridge_out = {} # (x, y) -> (ox, oy)
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            bpos = ct.get_position(bid)
            bkey = (bpos.x, bpos.y)
            if etype in _ALL_CONV_ETYPES:
                try:
                    d = ct.get_direction(bid)
                    delta = _DIRECTION_TO_DELTA.get(d)
                    if delta is not None:
                        conv_out[bkey] = (bpos.x + delta[0], bpos.y + delta[1])
                except Exception:
                    pass
            elif etype == EntityType.BRIDGE:
                try:
                    target = ct.get_bridge_target(bid)
                    if target is not None:
                        bridge_out[bkey] = (target.x, target.y)
                except Exception:
                    pass

        # BFS: start from sentinel tile, walk upstream
        upstream = set()
        queue = [(sx, sy)]
        visited = {(sx, sy)}
        while queue:
            cx, cy = queue.pop(0)
            # Find all conveyors/bridges whose output is (cx, cy)
            for src, out in conv_out.items():
                if out == (cx, cy) and src not in visited:
                    visited.add(src)
                    upstream.add(src)
                    queue.append(src)
            for src, out in bridge_out.items():
                if out == (cx, cy) and src not in visited:
                    visited.add(src)
                    upstream.add(src)
                    queue.append(src)
        return upstream

    def _run_sentinel(self, ct: Controller):
        """Sentinel: scan for enemies, fire at highest-priority target.
        Locks onto a target by entity ID and keeps firing until it's gone.
        Never fires at friendly upstream conveyors feeding this sentinel."""
        my_team = ct.get_team()
        pos = ct.get_position()

        # Build set of tiles occupied by friendly builder bots — never fire at these
        friendly_bot_tiles = set()
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                fpos = ct.get_position(uid)
                friendly_bot_tiles.add((fpos.x, fpos.y))

        # Stick to current target if still fireable and no friendly bot on tile
        if self._sentinel_target_id is not None:
            try:
                tp = ct.get_position(self._sentinel_target_id)
                if (tp.x, tp.y) not in friendly_bot_tiles and ct.can_fire(tp):
                    ct.fire(tp)
                    return
            except Exception:
                pass
            self._sentinel_target_id = None

        # Compute upstream feeding tiles (enemy conveyors we must not shoot)
        upstream_tiles = self._sentinel_find_upstream_tiles(ct)

        # Priority 1: enemy builder bots (closest first, skip if friendly bot on same tile)
        best_bot = None
        best_bot_id = None
        best_bot_dist = float('inf')
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                epos = ct.get_position(uid)
                if (epos.x, epos.y) in friendly_bot_tiles:
                    continue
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
        # Skip any target tile that has a friendly bot on it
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
                if (epos.x, epos.y) in friendly_bot_tiles:
                    continue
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

        # Priority 4: enemy conveyors — also skip upstream feeding tiles
        if best_conveyor is not None and ct.can_fire(best_conveyor):
            if (best_conveyor.x, best_conveyor.y) not in upstream_tiles:
                self._sentinel_target_id = best_conveyor_id
                ct.fire(best_conveyor)
                return

        # Priority 5: enemy barriers
        if best_barrier is not None and ct.can_fire(best_barrier):
            self._sentinel_target_id = best_barrier_id
            ct.fire(best_barrier)
