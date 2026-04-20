# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Sentinel mixin: priority-based targeting and firing (vision r²=32).

The sentinel is a long-range 360° turret with vision r²=32. It needs ammo fed
via conveyors. Refined axionite ammo adds a stun on hit; raw axionite fed to
turrets is destroyed (wasted).

Differences from gunner (role_gunner.py):
    - Vision r²=32 (gunner: 13).
    - 360° firing (no rotation needed).
    - Same target priority ordering.
    - Skips tiles occupied by friendly builder bots (friendly fire prevention).
    - BFS upstream tracking avoids shooting ENEMY conveyors that feed this
      sentinel's OWN ammo. NOTE: unlike the gunner version, this walks ENEMY
      conveyors because the sentinel was placed AFTER destroying an enemy chain
      (it now receives ammo from the enemy's own conveyor network).

Public API (SentinelMixin):
    _run_sentinel(ct)                       — main dispatch from main.run().
    _sentinel_find_upstream_tiles(ct)       — BFS upstream via enemy conveyor
                                              output directions.

State:
    self._sentinel_target_id — locked-on target; cleared when no longer fireable
                               or when a friendly bot steps onto the target tile.

Interactions:
    - Uses cambc controller directly; does NOT consult local entity_map.
    - Called from main.Player._run_sentinel dispatch (EntityType.SENTINEL).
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
        px, py = pos.x, pos.y
        r = ct.get_current_round()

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
                    print(f"[SEN r{r} ({px},{py})] phase=fire locked target=({tp.x},{tp.y})")
                    ct.fire(tp)
                    return
            except Exception:
                pass
            self._sentinel_target_id = None

        # Compute upstream feeding tiles (enemy conveyors we must not shoot)
        upstream_tiles = self._sentinel_find_upstream_tiles(ct)

        # Priority 1: enemy builder bots (closest fireable first)
        enemy_bots = []
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                epos = ct.get_position(uid)
                if (epos.x, epos.y) in friendly_bot_tiles:
                    continue
                enemy_bots.append((pos.distance_squared(epos), epos, uid))
        enemy_bots.sort()

        for _, epos, uid in enemy_bots:
            if ct.can_fire(epos):
                self._sentinel_target_id = uid
                print(f"[SEN r{r} ({px},{py})] phase=fire priority=bot target=({epos.x},{epos.y})")
                ct.fire(epos)
                return

        # Single pass over buildings: classify into core, turrets, conveyors, barriers
        # Skip any target tile that has a friendly bot on it
        cores = []
        turrets = []
        conveyors = []
        barriers = []
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                etype = ct.get_entity_type(bid)
                epos = ct.get_position(bid)
                if (epos.x, epos.y) in friendly_bot_tiles:
                    continue
                entry = (pos.distance_squared(epos), epos, bid)
                if etype == EntityType.CORE:
                    cores.append(entry)
                elif etype in _ENEMY_TURRET_ETYPES:
                    turrets.append(entry)
                elif etype in _ENEMY_CONVEYOR_ETYPES:
                    conveyors.append(entry)
                elif etype == EntityType.BARRIER:
                    barriers.append(entry)

        # Priority 2: enemy core (3x3 — try all 9 tiles)
        cores.sort()
        for _, epos, bid in cores:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    fire_pos = Position(epos.x + dx, epos.y + dy)
                    if (fire_pos.x, fire_pos.y) not in friendly_bot_tiles and ct.can_fire(fire_pos):
                        self._sentinel_target_id = bid
                        print(f"[SEN r{r} ({px},{py})] phase=fire priority=core target=({fire_pos.x},{fire_pos.y})")
                        ct.fire(fire_pos)
                        return

        # Priority 3: enemy turrets
        turrets.sort()
        for _, epos, bid in turrets:
            if ct.can_fire(epos):
                self._sentinel_target_id = bid
                print(f"[SEN r{r} ({px},{py})] phase=fire priority=turret target=({epos.x},{epos.y})")
                ct.fire(epos)
                return

        # Priority 4: enemy conveyors — skip upstream feeding tiles
        conveyors.sort()
        for _, epos, bid in conveyors:
            if (epos.x, epos.y) not in upstream_tiles and ct.can_fire(epos):
                self._sentinel_target_id = bid
                print(f"[SEN r{r} ({px},{py})] phase=fire priority=conveyor target=({epos.x},{epos.y})")
                ct.fire(epos)
                return

        # Priority 5: enemy barriers
        barriers.sort()
        for _, epos, bid in barriers:
            if ct.can_fire(epos):
                self._sentinel_target_id = bid
                print(f"[SEN r{r} ({px},{py})] phase=fire priority=barrier target=({epos.x},{epos.y})")
                ct.fire(epos)
