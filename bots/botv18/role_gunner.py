# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Gunner mixin: priority-based targeting, firing, and auto-rotation.

The gunner is a directional turret with vision r²=13 that fires along a cone
in its facing direction. It needs ammo (resources fed via friendly conveyors);
resources are auto-consumed on fire.

Targeting priority (matches sentinel, tuned for gunner's shorter range):
    1. Enemy builder bots   (closest fireable).
    2. Enemy core            (try all 9 tiles of the 3x3).
    3. Enemy turrets         (gunner/sentinel/breach).
    4. Enemy conveyors       — SKIPS upstream tiles feeding THIS gunner to
                                avoid cutting off its own ammo supply.
    5. Enemy barriers.

If nothing is fireable on the current ray but a priority candidate is visible
somewhere else, rotate toward it (scan all 8 directions for a ray hit) and fire
next round.

Public API (GunnerMixin):
    _run_gunner(ct)                    — main dispatch, called from main.run().
    _gunner_find_upstream_tiles(ct)    — BFS upstream through friendly conveyors
                                         and bridges; returns set of (x,y) tiles
                                         we must NOT shoot (our own ammo chain).

State:
    self._gunner_target_id — locked-on target ID; kept across turns until the
                             target disappears or stops being fireable.

Interactions:
    - Uses cambc controller directly; does NOT consult the local entity_map
      (gunners don't build/move, so they don't need cached state).
    - Called from main.Player._run_gunner dispatch (EntityType.GUNNER).
"""

from cambc import Controller, Direction, EntityType, Position

from constants import _DIRECTION_TO_DELTA, _CARDINAL_DELTAS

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


class GunnerMixin:
    """Mixin for gunner unit: priority-based targeting and firing.
    Auto-rotates toward visible enemies when no target in current direction."""

    def _gunner_find_upstream_tiles(self, ct: Controller):
        """BFS upstream from gunner position through friendly conveyors.
        Returns set of (x, y) friendly conveyor tiles that feed into this gunner.
        Destroying these would cut off ammo supply."""
        my_team = ct.get_team()
        pos = ct.get_position()
        sx, sy = pos.x, pos.y

        conv_out = {}   # (x, y) -> (ox, oy)
        bridge_out = {} # (x, y) -> (ox, oy)
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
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

        # BFS: start from gunner tile, walk upstream
        upstream = set()
        queue = [(sx, sy)]
        visited = {(sx, sy)}
        while queue:
            cx, cy = queue.pop(0)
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

    def _gunner_find_feed_directions(self, ct: Controller):
        """Return set of Directions from gunner toward adjacent friendly conveyors/bridges
        whose output points at this gunner's tile (i.e. directions we are fed from)."""
        my_team = ct.get_team()
        pos = ct.get_position()
        sx, sy = pos.x, pos.y
        feed_dirs = set()
        cardinal_neighbors = {(sx + dx, sy + dy) for dx, dy in _CARDINAL_DELTAS}
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            bpos = ct.get_position(bid)
            out = None
            if etype in _ALL_CONV_ETYPES:
                try:
                    d = ct.get_direction(bid)
                    delta = _DIRECTION_TO_DELTA.get(d)
                    if delta is not None:
                        out = (bpos.x + delta[0], bpos.y + delta[1])
                except Exception:
                    pass
            elif etype == EntityType.BRIDGE:
                try:
                    target = ct.get_bridge_target(bid)
                    if target is not None:
                        out = (target.x, target.y)
                except Exception:
                    pass
            elif etype is EntityType.HARVESTER or etype is EntityType.FOUNDRY:
                # Adjacent harvester/foundry directly feeds this tile
                # (mirrors is_feeded() semantics in shared.py).
                if (bpos.x, bpos.y) in cardinal_neighbors:
                    out = (sx, sy)
            if out == (sx, sy):
                try:
                    feed_dirs.add(pos.direction_to(bpos))
                except Exception:
                    pass
        return feed_dirs

    def _run_gunner(self, ct: Controller):
        """Gunner: scan for enemies, fire at highest-priority target.
        Locks onto a target by entity ID and keeps firing until it's gone.
        Never fires at friendly buildings or upstream conveyors feeding this gunner.
        Rotates toward visible enemies when no target on the current ray."""
        my_team = ct.get_team()
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()

        # Stick to current target if still fireable and no friendly bot on tile
        if self._gunner_target_id is not None:
            try:
                tp = ct.get_position(self._gunner_target_id)
                if ct.can_fire(tp):
                    print(f"[GUN r{r} ({px},{py})] phase=fire locked target=({tp.x},{tp.y})")
                    ct.fire(tp)
                    return
            except Exception:
                pass
            self._gunner_target_id = None

        # Compute upstream feeding tiles (friendly conveyors we must not shoot)
        upstream_tiles = self._gunner_find_upstream_tiles(ct)
        # Compute feed directions — if exactly one feeder direction, gunner
        # must not face that direction (would point gun at its ammo source).
        feed_dirs = self._gunner_find_feed_directions(ct)
        forbidden_dir = next(iter(feed_dirs)) if len(feed_dirs) == 1 else None

        # Scan enemy units: find closest enemy bot (skip friendly-bot tiles)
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
            self._gunner_target_id = best_bot_id
            print(f"[GUN r{r} ({px},{py})] phase=fire priority=bot target=({best_bot.x},{best_bot.y})")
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

        # Priority 2: enemy core (try all 9 tiles of 3x3)
        if best_core is not None:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    tile = Position(best_core.x + dx, best_core.y + dy)
                    if ct.can_fire(tile):
                        self._gunner_target_id = best_core_id
                        print(f"[GUN r{r} ({px},{py})] phase=fire priority=core target=({tile.x},{tile.y})")
                        ct.fire(tile)
                        return

        # Priority 3: enemy turrets
        if best_turret is not None and ct.can_fire(best_turret):
            self._gunner_target_id = best_turret_id
            print(f"[GUN r{r} ({px},{py})] phase=fire priority=turret target=({best_turret.x},{best_turret.y})")
            ct.fire(best_turret)
            return

        # Priority 4: enemy conveyors — skip upstream feeding tiles
        if best_conveyor is not None and ct.can_fire(best_conveyor):
            if (best_conveyor.x, best_conveyor.y) not in upstream_tiles:
                self._gunner_target_id = best_conveyor_id
                print(f"[GUN r{r} ({px},{py})] phase=fire priority=conveyor target=({best_conveyor.x},{best_conveyor.y})")
                ct.fire(best_conveyor)
                return

        # Priority 5: enemy barriers
        if best_barrier is not None and ct.can_fire(best_barrier):
            self._gunner_target_id = best_barrier_id
            print(f"[GUN r{r} ({px},{py})] phase=fire priority=barrier target=({best_barrier.x},{best_barrier.y})")
            ct.fire(best_barrier)
            return

        # --- ROTATION: no fireable target — rotate toward highest-priority visible enemy ---
        # For each candidate, try all 8 directions to find one whose ray hits the target.
        # direction_to only gives the general direction which may not align with the ray.
        all_dirs = (
            Direction.NORTH, Direction.SOUTH, Direction.EAST, Direction.WEST,
            Direction.NORTHEAST, Direction.NORTHWEST, Direction.SOUTHEAST, Direction.SOUTHWEST,
        )
        candidates = []
        if best_bot is not None:
            candidates.append(best_bot)
        if best_core is not None:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    candidates.append(Position(best_core.x + dx, best_core.y + dy))
        if best_turret is not None:
            candidates.append(best_turret)
        if best_conveyor is not None and \
           (best_conveyor.x, best_conveyor.y) not in upstream_tiles:
            candidates.append(best_conveyor)
        if best_barrier is not None:
            candidates.append(best_barrier)

        for epos in candidates:
            for d in all_dirs:
                if d == forbidden_dir:
                    continue
                if ct.can_fire_from(pos, d, EntityType.GUNNER, epos):
                    if ct.can_rotate(d):
                        print(f"[GUN r{r} ({px},{py})] phase=rotate dir={d} target=({epos.x},{epos.y})")
                        ct.rotate(d)
                    return
