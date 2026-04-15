# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v11 — Offensive Defense mixin: aggressive defense near core."""
from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional
import random

from cambc import Controller, Direction, EntityType, Position

from constants import (
    DIRECTIONS, E_CORE, E_HARVESTER, E_FOUNDRY, E_BARRIER, E_NONE,
    ENEMY_OFFSET, _ENEMY_PASSABLE, _ENEMY_MARKER,
)

_ODEF_CHAIN_TRACE_CAP = 30  # max tiles traced per direction (upstream/downstream)

_CONVEYOR_ETYPES = frozenset((
    EntityType.CONVEYOR, EntityType.SPLITTER,
    EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE,
))

_ENEMY_TURRET_ETYPES = frozenset((
    EntityType.GUNNER, EntityType.SENTINEL, EntityType.BREACH,
))

_SENTINEL_RANGE_SQ = 32
_GUNNER_RANGE_SQ = 13
_ODEF_IDLE_THRESHOLD = 5  # consecutive turns with no enemy before sentinel considered inactive
_ODEF_NAV_TIMEOUT = 20    # max rounds in navigate phase before aborting

# Tiles where we can't place a sentinel (entity codes)
_UNBUILDABLE_ENTITIES = frozenset((
    E_CORE, E_CORE + ENEMY_OFFSET,
    E_HARVESTER, E_HARVESTER + ENEMY_OFFSET,
    E_FOUNDRY, E_FOUNDRY + ENEMY_OFFSET,
    E_BARRIER, E_BARRIER + ENEMY_OFFSET,
))


class OffensiveDefenseMixin:
    """Mixin for offensive defense role — spawned on-demand when core detects enemies.
    Higher priority than marker guard and defender."""

    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    conv_forward: dict
    conv_reverse: dict
    core_pos: Optional[Position]
    _odef_phase: Optional[str]
    _odef_target: Optional[tuple]
    _odef_destroyed_info: Optional[tuple]
    _odef_idle_turns: int
    _odef_reorient_enemy: Optional[tuple]
    _odef_roam_target: Optional[tuple]
    _odef_roam_stuck: int
    _odef_roam_last_pos: Optional[tuple]
    _odef_nav_stuck: int
    _odef_turret_type: Optional[str]
    _visited_tiles: set

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> Optional[Position]: ...

    def _find_active_conveyor_tiles(self, ct: Controller) -> set:
        """Find all conveyor tiles belonging to active (ore-carrying) chains.

        Scans visible friendly conveyors for ore, then traces each chain
        both downstream (toward core) and upstream (toward harvesters)
        using the conv_forward/conv_reverse maps from LocalMapMixin.

        Returns a set of (x, y) tuples for all tiles in active chains.
        """
        my_team = ct.get_team()
        conv_forward = self.conv_forward
        conv_reverse = self.conv_reverse

        # --- Phase 1: Seed — find visible friendly conveyors carrying ore ---
        seeds = set()
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            if ct.get_entity_type(bid) not in _CONVEYOR_ETYPES:
                continue
            res = ct.get_stored_resource_id(bid)
            if res is None:
                continue
            epos = ct.get_position(bid)
            seeds.add((epos.x, epos.y))

        if not seeds:
            return set()

        active = set(seeds)

        # --- Phase 2: Downstream trace — follow conv_forward from each seed ---
        for seed in seeds:
            tile = seed
            steps = 0
            while steps < _ODEF_CHAIN_TRACE_CAP:
                nxt = conv_forward.get(tile)
                if nxt is None or nxt in active:
                    break
                active.add(nxt)
                tile = nxt
                steps += 1

        # --- Phase 3: Upstream trace — BFS via conv_reverse from each seed ---
        queue = list(seeds)
        visited_up = set(seeds)
        steps = 0
        while queue and steps < _ODEF_CHAIN_TRACE_CAP:
            tile = queue.pop(0)
            sources = conv_reverse.get(tile)
            if sources is None:
                continue
            for src in sources:
                if src in visited_up:
                    continue
                visited_up.add(src)
                active.add(src)
                queue.append(src)
                steps += 1
                if steps >= _ODEF_CHAIN_TRACE_CAP:
                    break

        # --- Phase 4: Include empty tiles fed by active conveyors ---
        # These are potential sentinel spots that don't require destroying a conveyor
        # Filter out tiles with unbuildable entities (core, harvester, foundry, barrier)
        entity_map = self.entity_map
        feed_targets = set()
        for tile in active:
            out = conv_forward.get(tile)
            if out is not None and out not in active:
                if entity_map.get(out, 0) not in _UNBUILDABLE_ENTITIES:
                    feed_targets.add(out)
        active.update(feed_targets)

        # Exclude the 3x3 core tiles — conveyors feed into core but we can't build there
        if self.core_pos is not None:
            cx, cy = self.core_pos.x, self.core_pos.y
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    active.discard((cx + dx, cy + dy))

        return active

    def _scan_visible_enemies(self, ct: Controller):
        """Scan vision for enemy bots, turrets, conveyors, and barriers.

        Returns (enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers)
        where each is a list of (x, y).
        Priority ordering: bots > turrets > conveyors > barriers.
        """
        my_team = ct.get_team()

        enemy_bots = []
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                epos = ct.get_position(uid)
                enemy_bots.append((epos.x, epos.y))

        enemy_turrets = []
        enemy_conveyors = []
        enemy_barriers = []
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                etype = ct.get_entity_type(bid)
                if etype in _ENEMY_TURRET_ETYPES:
                    epos = ct.get_position(bid)
                    enemy_turrets.append((epos.x, epos.y))
                elif etype in _CONVEYOR_ETYPES:
                    epos = ct.get_position(bid)
                    enemy_conveyors.append((epos.x, epos.y))
                elif etype == EntityType.BARRIER:
                    epos = ct.get_position(bid)
                    enemy_barriers.append((epos.x, epos.y))

        return enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers

    def _find_non_blocking_dir_sentinel(self, ct: Controller, tx: int, ty: int,
                               ex: int, ey: int, default_dir):
        """Return a sentinel direction that covers the enemy but doesn't block ammo.

        Validates that the chosen direction can actually hit the enemy via
        can_fire_from, and avoids blocking ALL feed sources.
        Returns None to signal the caller should retarget (no feeders = stale
        data, or no valid direction exists).
        """
        feed_sources = self.conv_reverse.get((tx, ty), set())
        if not feed_sources:
            return None  # no feeders = stale data, retarget entirely

        tile_pos = Position(tx, ty)
        enemy_pos = Position(ex, ey)

        feed_dirs = set()
        for sx, sy in feed_sources:
            feed_dirs.add(tile_pos.direction_to(Position(sx, sy)))

        # Try default_dir first: must actually hit the enemy AND not block all feeders
        if ct.can_fire_from(tile_pos, default_dir, EntityType.SENTINEL, enemy_pos):
            if default_dir not in feed_dirs:
                return default_dir  # can hit, doesn't block any feeder
            if feed_dirs - {default_dir}:
                return default_dir  # can hit, still has other feeders

        # default_dir can't hit the enemy OR blocks the only feeder — try alternatives
        for d in DIRECTIONS:
            if d == default_dir:
                continue
            if not ct.can_fire_from(tile_pos, d, EntityType.SENTINEL, enemy_pos):
                continue
            # Ensure this direction doesn't block all feeders
            if d not in feed_dirs:
                return d
            if feed_dirs - {d}:
                return d  # still has other feeders

        return None  # no direction can hit without blocking all feeders

    def _find_non_blocking_dir_gunner(self, ct: Controller, tx: int, ty: int,
                                       ex: int, ey: int, default_dir):
        """Return a gunner direction that covers the enemy but doesn't block ammo.

        Validates that the chosen direction can actually hit the enemy via
        can_fire_from, and avoids blocking ALL feed sources.
        Returns None to signal the caller should retarget (no feeders = stale
        data, or no valid direction exists).
        """
        feed_sources = self.conv_reverse.get((tx, ty), set())
        if not feed_sources:
            return None  # no feeders = stale data, retarget entirely

        tile_pos = Position(tx, ty)
        enemy_pos = Position(ex, ey)

        feed_dirs = set()
        for sx, sy in feed_sources:
            feed_dirs.add(tile_pos.direction_to(Position(sx, sy)))

        # Try default_dir first: must actually hit the enemy AND not block all feeders
        if ct.can_fire_from(tile_pos, default_dir, EntityType.GUNNER, enemy_pos):
            if default_dir not in feed_dirs:
                return default_dir  # can hit, doesn't block any feeder
            if feed_dirs - {default_dir}:
                return default_dir  # can hit, still has other feeders

        # default_dir can't hit the enemy OR blocks the only feeder — try alternatives
        for d in DIRECTIONS:
            if d == default_dir:
                continue
            if not ct.can_fire_from(tile_pos, d, EntityType.GUNNER, enemy_pos):
                continue
            # Ensure this direction doesn't block all feeders
            if d not in feed_dirs:
                return d
            if feed_dirs - {d}:
                return d  # still has other feeders

        return None  # no direction can hit without blocking all feeders

    def _find_best_sentinel_placement(self, ct: Controller, active_tiles: set):
        """Find the best active tile to destroy and replace with a sentinel.

        Scans visible enemies and finds the closest active tile (to the bot)
        that is within sentinel range (r²≤32) of an enemy.

        Priority: enemy bots > enemy turrets (equally weighted).
        Tile priority: closest to bot among those in range of an enemy.

        Returns ((tx, ty), direction, (ex, ey)) or None.
        """
        if not active_tiles:
            return None

        enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers = self._scan_visible_enemies(ct)

        if not enemy_bots and not enemy_turrets and not enemy_conveyors and not enemy_barriers:
            return None

        pos = ct.get_position()
        bot_x, bot_y = pos.x, pos.y

        # Sort active tiles by distance² to bot (ascending)
        sorted_tiles = sorted(
            active_tiles,
            key=lambda t: (t[0] - bot_x) ** 2 + (t[1] - bot_y) ** 2
        )

        # Search each priority group: bots > turrets > conveyors > barriers
        for enemy_group in (enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers):
            if not enemy_group:
                continue
            best = None  # (dist_to_bot, (tx,ty), direction, (ex,ey))
            for ex, ey in enemy_group:
                for tx, ty in sorted_tiles:
                    tile_dist = (tx - bot_x) ** 2 + (ty - bot_y) ** 2
                    # If we already have a closer tile, no point checking farther ones
                    if best is not None and tile_dist >= best[0]:
                        break
                    # Skip tiles occupied by enemies (buildings or units)
                    ecode = self.entity_map.get((tx, ty), 0)
                    if ecode > ENEMY_OFFSET:
                        continue
                    ucode = self.temp_entity_map.get((tx, ty), 0)
                    if ucode > ENEMY_OFFSET:
                        continue
                    # Range check: sentinel can fire at r²≤32
                    if (tx - ex) ** 2 + (ty - ey) ** 2 > _SENTINEL_RANGE_SQ:
                        continue
                    # Direction from tile to enemy (ammo-safe)
                    d = Position(tx, ty).direction_to(Position(ex, ey))
                    if d == Direction.CENTRE:
                        continue  # same tile, can't target
                    d = self._find_non_blocking_dir_sentinel(ct, tx, ty, ex, ey, d)
                    if d is None:
                        continue  # no valid direction or stale data
                    best = (tile_dist, (tx, ty), d, (ex, ey))
                    break  # sorted by distance, first valid = closest
            if best is not None:
                return (best[1], best[2], best[3])

        return None
    
    def _find_best_gunner_placement(self, ct: Controller, active_tiles: set):
        """Find the best active tile to destroy and replace with a gunner.

        Scans visible enemies and finds the closest active tile (to the bot)
        that is within gunner range (r²≤13) of an enemy.

        Priority: enemy bots > enemy turrets > conveyors > barriers.
        Tile priority: closest to bot among those in range of an enemy.

        Returns ((tx, ty), direction, (ex, ey)) or None.
        """
        if not active_tiles:
            return None

        enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers = self._scan_visible_enemies(ct)

        if not enemy_bots and not enemy_turrets and not enemy_conveyors and not enemy_barriers:
            return None

        pos = ct.get_position()
        bot_x, bot_y = pos.x, pos.y

        # Sort active tiles by distance² to bot (ascending)
        sorted_tiles = sorted(
            active_tiles,
            key=lambda t: (t[0] - bot_x) ** 2 + (t[1] - bot_y) ** 2
        )

        # Search each priority group: bots > turrets > conveyors > barriers
        for enemy_group in (enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers):
            if not enemy_group:
                continue
            best = None  # (dist_to_bot, (tx,ty), direction, (ex,ey))
            for ex, ey in enemy_group:
                for tx, ty in sorted_tiles:
                    tile_dist = (tx - bot_x) ** 2 + (ty - bot_y) ** 2
                    # If we already have a closer tile, no point checking farther ones
                    if best is not None and tile_dist >= best[0]:
                        break
                    # Skip tiles occupied by enemies (buildings or units)
                    ecode = self.entity_map.get((tx, ty), 0)
                    if ecode > ENEMY_OFFSET:
                        continue
                    ucode = self.temp_entity_map.get((tx, ty), 0)
                    if ucode > ENEMY_OFFSET:
                        continue
                    # Range check: gunner can fire at r²≤13
                    if (tx - ex) ** 2 + (ty - ey) ** 2 > _GUNNER_RANGE_SQ:
                        continue
                    # Direction from tile to enemy (ammo-safe)
                    d = Position(tx, ty).direction_to(Position(ex, ey))
                    if d == Direction.CENTRE:
                        continue  # same tile, can't target
                    d = self._find_non_blocking_dir_gunner(ct, tx, ty, ex, ey, d)
                    if d is None:
                        continue  # no valid direction or stale data
                    best = (tile_dist, (tx, ty), d, (ex, ey))
                    break  # sorted by distance, first valid = closest
            if best is not None:
                return (best[1], best[2], best[3])

        return None

    def _rescan_best_enemy_for_tile(self, ct: Controller, tx: int, ty: int,
                                    range_sq: int = _SENTINEL_RANGE_SQ):
        """Rescan visible enemies and return the highest-priority one within
        the given range (default sentinel r²=32) of (tx, ty).

        Priority: enemy bots > turrets > conveyors > barriers.
        Returns (ex, ey) or None.
        """
        enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers = self._scan_visible_enemies(ct)

        # Check each priority group in order
        for group in (enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers):
            best = None
            best_dist = float('inf')
            for ex, ey in group:
                d = (tx - ex) ** 2 + (ty - ey) ** 2
                if d <= range_sq and d < best_dist:
                    best_dist = d
                    best = (ex, ey)
            if best is not None:
                return best

        return None

    def _find_reachable_enemy_for_turret(self, ct: Controller, tx: int, ty: int,
                                          turret_type, range_sq: int,
                                          current_dir=None):
        """Find best-priority enemy that the turret can actually hit from some direction.

        Unlike _rescan_best_enemy_for_tile (distance only), this validates that
        can_fire_from succeeds for at least one of the 8 directions.  Prefers
        current_dir so an already-aligned turret gets an early "active" exit.

        Returns (ex, ey, best_dir) or None.
        """
        enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers = self._scan_visible_enemies(ct)
        tile_pos = Position(tx, ty)

        for group in (enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers):
            # Sort by distance (ascending) within the group
            candidates = []
            for ex, ey in group:
                d = (tx - ex) ** 2 + (ty - ey) ** 2
                if d <= range_sq:
                    candidates.append((d, ex, ey))
            candidates.sort()

            for _, ex, ey in candidates:
                epos = Position(ex, ey)
                # Try current direction first (cheap early exit)
                if current_dir is not None:
                    if ct.can_fire_from(tile_pos, current_dir, turret_type, epos):
                        return (ex, ey, current_dir)
                # Try all 8 directions
                for d in DIRECTIONS:
                    if d == current_dir:
                        continue  # already checked
                    if ct.can_fire_from(tile_pos, d, turret_type, epos):
                        return (ex, ey, d)

        return None

    def _execute_sentinel_placement(self, ct: Controller, target_tile: tuple,
                                     direction, enemy_pos: tuple):
        """Multi-phase helper: navigate to target tile, destroy conveyor, build sentinel.

        Phases stored in self._odef_phase:
          "navigate"         — A* toward adjacent tile of target conveyor
          "destroy_and_build" — destroy conveyor, rescan enemy, build sentinel

        Returns True if sentinel was built, False if still in progress, None if aborted.
        """
        tx, ty = target_tile
        pos = ct.get_position()
        px, py = pos.x, pos.y

        # --- Phase: navigate to adjacent tile ---
        if self._odef_phase == "navigate":
            dist_sq = (px - tx) ** 2 + (py - ty) ** 2
            if dist_sq <= 2:
                target_pos = Position(tx, ty)
                ent = self.entity_map.get((tx, ty), E_NONE)
                # Enemy building on target tile
                if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                    if ent in _ENEMY_PASSABLE:
                        # Passable enemy → walk onto it (fire next round)
                        move_dir = pos.direction_to(target_pos)
                        if ct.can_move(move_dir):
                            ct.move(move_dir)
                        return False
                    else:
                        # Impassable enemy → can't reach, abort
                        self._odef_phase = None
                        return None
                # Enemy bot on target tile — abort
                uid = ct.get_tile_builder_bot_id(target_pos)
                if uid is not None and ct.get_team(uid) != ct.get_team():
                    self._odef_phase = None
                    return None
                # Adjacent — transition to destroy phase
                self._odef_phase = "destroy_and_build"
                self._odef_nav_stuck = 0
            else:
                # Timeout: abort if stuck navigating too long
                self._odef_nav_stuck += 1
                if self._odef_nav_stuck >= _ODEF_NAV_TIMEOUT:
                    self._odef_nav_stuck = 0
                    self._odef_phase = None
                    return None  # abort
                # Pathfind toward the target tile (A* will stop adjacent since
                # the conveyor tile itself is impassable in entity_map)
                self._visited_tiles.clear()
                map_w = ct.get_map_width()
                map_h = ct.get_map_height()
                nxt = self._astar_harness(px, py, tx, ty,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt is False:
                    return False
                if nxt is None:
                    self._odef_phase = None
                    return None
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                return False

        # --- Phase: destroy and build ---
        if self._odef_phase == "destroy_and_build":
            target_pos = Position(tx, ty)
            dist_sq = (px - tx) ** 2 + (py - ty) ** 2
            ent = self.entity_map.get((tx, ty), E_NONE)

            # If standing ON the target tile
            if dist_sq == 0:
                # Enemy building → fire at it (must be passable since we're on it)
                if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                    if ct.can_fire(target_pos):
                        ct.fire(target_pos)
                    return False
                # Friendly building → destroy (handled below when stepping off)
                # Check funds before stepping off
                ti_cost, ax_cost = ct.get_sentinel_cost()
                ti, ax = ct.get_global_resources()
                if ct.get_action_cooldown() != 0 or ti < ti_cost or ax < ax_cost:
                    return False  # wait
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        return False  # now adjacent, will build next round
                return False  # can't move, retry

            # Double-check adjacency (could have been displaced)
            if dist_sq > 2:
                self._odef_phase = "navigate"
                return False

            # Enemy building on target — handle by type
            if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                if ent in _ENEMY_PASSABLE:
                    # Passable → walk onto it (fire next round)
                    move_dir = pos.direction_to(target_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                    return False
                else:
                    # Impassable → abort
                    self._odef_phase = None
                    return None
            # Enemy bot on target — abort
            uid_check = ct.get_tile_builder_bot_id(target_pos)
            if uid_check is not None and ct.get_team(uid_check) != ct.get_team():
                self._odef_phase = None
                return None

            # Store conveyor info before destroying — but only if we haven't
            # already stored it (reorient reuses the same tile with our sentinel)
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None and self._odef_destroyed_info is None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.BRIDGE:
                    bridge_target = ct.get_bridge_target(bid)
                    self._odef_destroyed_info = (
                        tx, ty, etype, None,
                        (bridge_target.x, bridge_target.y)
                    )
                elif etype in _CONVEYOR_ETYPES:
                    conv_dir = ct.get_direction(bid)
                    self._odef_destroyed_info = (
                        tx, ty, etype, conv_dir, None
                    )

            # Rescan for best enemy in range of target tile
            best_enemy = self._rescan_best_enemy_for_tile(ct, tx, ty)
            if best_enemy is None:
                # No enemy in range anymore — abort
                self._odef_phase = None
                return None

            # Derive fresh direction from target tile to current enemy position
            # (ammo-safe: avoid blocking the only feeder)
            ex, ey = best_enemy
            fresh_dir = target_pos.direction_to(Position(ex, ey))
            if fresh_dir == Direction.CENTRE:
                self._odef_phase = None
                return None
            fresh_dir = self._find_non_blocking_dir_sentinel(ct, tx, ty, ex, ey, fresh_dir)
            if fresh_dir is None:
                self._odef_phase = None
                return None

            # Check we can afford the sentinel (scaled cost) before destroying
            ti_cost, ax_cost = ct.get_sentinel_cost()
            ti, ax = ct.get_global_resources()
            if ti < ti_cost or ax < ax_cost:
                return False  # wait for funds, don't destroy yet

            # Destroy the friendly conveyor (no cooldown cost)
            if bid is not None and ct.can_destroy(target_pos):
                ct.destroy(target_pos)

            # Build sentinel on the now-empty tile
            if ct.can_build_sentinel(target_pos, fresh_dir):
                ct.build_sentinel(target_pos, fresh_dir)
                self._odef_phase = None
                return True

            # Destroy happened but can't build yet (not enough Ti, cooldown, etc.)
            # Will retry next round — but conveyor is already gone
            return False

        return None

    def _execute_gunner_placement(self, ct: Controller, target_tile: tuple,
                                   direction, enemy_pos: tuple):
        """Multi-phase helper: navigate to target tile, destroy conveyor, build gunner.

        Phases stored in self._odef_phase:
          "navigate"         — A* toward adjacent tile of target conveyor
          "destroy_and_build" — destroy conveyor, rescan enemy, build gunner

        Returns True if gunner was built, False if still in progress, None if aborted.
        """
        tx, ty = target_tile
        pos = ct.get_position()
        px, py = pos.x, pos.y

        # --- Phase: navigate to adjacent tile ---
        if self._odef_phase == "navigate":
            dist_sq = (px - tx) ** 2 + (py - ty) ** 2
            if dist_sq <= 2:
                target_pos = Position(tx, ty)
                ent = self.entity_map.get((tx, ty), E_NONE)
                # Enemy building on target tile
                if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                    if ent in _ENEMY_PASSABLE:
                        move_dir = pos.direction_to(target_pos)
                        if ct.can_move(move_dir):
                            ct.move(move_dir)
                        return False
                    else:
                        self._odef_phase = None
                        return None
                # Enemy bot on target tile — abort
                uid = ct.get_tile_builder_bot_id(target_pos)
                if uid is not None and ct.get_team(uid) != ct.get_team():
                    self._odef_phase = None
                    return None
                # Adjacent — transition to destroy phase
                self._odef_phase = "destroy_and_build"
                self._odef_nav_stuck = 0
            else:
                self._odef_nav_stuck += 1
                if self._odef_nav_stuck >= _ODEF_NAV_TIMEOUT:
                    self._odef_nav_stuck = 0
                    self._odef_phase = None
                    return None
                self._visited_tiles.clear()
                map_w = ct.get_map_width()
                map_h = ct.get_map_height()
                nxt = self._astar_harness(px, py, tx, ty,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt is False:
                    return False
                if nxt is None:
                    self._odef_phase = None
                    return None
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                return False

        # --- Phase: destroy and build ---
        if self._odef_phase == "destroy_and_build":
            target_pos = Position(tx, ty)
            dist_sq = (px - tx) ** 2 + (py - ty) ** 2
            ent = self.entity_map.get((tx, ty), E_NONE)

            # If standing ON the target tile
            if dist_sq == 0:
                if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                    if ct.can_fire(target_pos):
                        ct.fire(target_pos)
                    return False
                ti_cost, ax_cost = ct.get_gunner_cost()
                ti, ax = ct.get_global_resources()
                if ct.get_action_cooldown() != 0 or ti < ti_cost or ax < ax_cost:
                    return False
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        return False
                return False

            if dist_sq > 2:
                self._odef_phase = "navigate"
                return False

            # Enemy building on target — handle by type
            if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                if ent in _ENEMY_PASSABLE:
                    move_dir = pos.direction_to(target_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                    return False
                else:
                    self._odef_phase = None
                    return None
            uid_check = ct.get_tile_builder_bot_id(target_pos)
            if uid_check is not None and ct.get_team(uid_check) != ct.get_team():
                self._odef_phase = None
                return None

            # Store conveyor info before destroying
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None and self._odef_destroyed_info is None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.BRIDGE:
                    bridge_target = ct.get_bridge_target(bid)
                    self._odef_destroyed_info = (
                        tx, ty, etype, None,
                        (bridge_target.x, bridge_target.y)
                    )
                elif etype in _CONVEYOR_ETYPES:
                    conv_dir = ct.get_direction(bid)
                    self._odef_destroyed_info = (
                        tx, ty, etype, conv_dir, None
                    )

            # Rescan for best enemy in gunner range of target tile
            best_enemy = self._rescan_best_enemy_for_tile(ct, tx, ty,
                                                          range_sq=_GUNNER_RANGE_SQ)
            if best_enemy is None:
                self._odef_phase = None
                return None

            ex, ey = best_enemy
            fresh_dir = target_pos.direction_to(Position(ex, ey))
            if fresh_dir == Direction.CENTRE:
                self._odef_phase = None
                return None
            fresh_dir = self._find_non_blocking_dir_gunner(ct, tx, ty, ex, ey, fresh_dir)
            if fresh_dir is None:
                self._odef_phase = None
                return None

            ti_cost, ax_cost = ct.get_gunner_cost()
            ti, ax = ct.get_global_resources()
            if ti < ti_cost or ax < ax_cost:
                return False

            if bid is not None and ct.can_destroy(target_pos):
                ct.destroy(target_pos)

            if ct.can_build_gunner(target_pos, fresh_dir):
                ct.build_gunner(target_pos, fresh_dir)
                self._odef_phase = None
                return True

            return False

        return None

    def _check_sentinel_status(self, ct: Controller, sentinel_pos: tuple) -> str:
        """Check if a placed sentinel is still useful.

        Returns:
          "active"    — enemy in range and in attack cone
          "reorient"  — enemy in range but not in cone (sets _odef_reorient_enemy)
          "idle"      — no enemy in range, fewer than 5 idle turns
          "inactive"  — no enemy in range for 5+ turns, or sentinel destroyed
        """
        sx, sy = sentinel_pos
        spos = Position(sx, sy)

        # If sentinel is out of vision, bot drifted too far — caller should
        # navigate back (return "out_of_vision" so caller can handle)
        if not ct.is_in_vision(spos):
            return "out_of_vision"

        # Check sentinel still exists and is actually our sentinel
        bid = ct.get_tile_building_id(spos)
        if bid is None:
            return "inactive"
        if ct.get_entity_type(bid) != EntityType.SENTINEL or ct.get_team(bid) != ct.get_team():
            return "inactive"

        sentinel_dir = ct.get_direction(bid)

        # Find best enemy actually reachable by the sentinel's ray
        result = self._find_reachable_enemy_for_turret(
            ct, sx, sy, EntityType.SENTINEL, _SENTINEL_RANGE_SQ,
            current_dir=sentinel_dir)

        if result is not None:
            self._odef_idle_turns = 0
            ex, ey, best_dir = result
            if best_dir == sentinel_dir:
                return "active"
            else:
                self._odef_reorient_enemy = (ex, ey)
                return "reorient"

        # No reachable enemy (blocked or out of range)
        self._odef_idle_turns += 1
        if self._odef_idle_turns >= _ODEF_IDLE_THRESHOLD:
            return "inactive"
        return "idle"

    def _check_gunner_status(self, ct: Controller, gunner_pos: tuple) -> str:
        """Check if a placed gunner is still useful.

        Returns:
          "active"    — enemy in range and in attack cone
          "reorient"  — enemy in range but not in cone (sets _odef_reorient_enemy)
          "idle"      — no enemy in range, fewer than 5 idle turns
          "inactive"  — no enemy in range for 5+ turns, or gunner destroyed
        """
        gx, gy = gunner_pos
        gpos = Position(gx, gy)

        if not ct.is_in_vision(gpos):
            return "out_of_vision"

        bid = ct.get_tile_building_id(gpos)
        if bid is None:
            return "inactive"
        if ct.get_entity_type(bid) != EntityType.GUNNER or ct.get_team(bid) != ct.get_team():
            return "inactive"

        gunner_dir = ct.get_direction(bid)

        # Find best enemy actually reachable by the gunner's ray
        result = self._find_reachable_enemy_for_turret(
            ct, gx, gy, EntityType.GUNNER, _GUNNER_RANGE_SQ,
            current_dir=gunner_dir)

        if result is not None:
            self._odef_idle_turns = 0
            ex, ey, best_dir = result
            if best_dir == gunner_dir:
                return "active"
            else:
                self._odef_reorient_enemy = (ex, ey)
                return "reorient"

        # No reachable enemy (blocked or out of range)
        self._odef_idle_turns += 1
        if self._odef_idle_turns >= _ODEF_IDLE_THRESHOLD:
            return "inactive"
        return "idle"

    def _restore_conveyor(self, ct: Controller) -> str:
        """Rebuild the original conveyor/bridge from _odef_destroyed_info.

        Navigates to the tile, clears any building there (friendly=destroy,
        enemy=stand on and fire), then rebuilds the original conveyor/bridge.

        Returns:
          "done"     — conveyor/bridge rebuilt
          "progress" — still working (navigating, clearing, waiting)
          "failed"   — no stored info or unrecoverable
        """
        if self._odef_destroyed_info is None:
            return "failed"

        tx, ty, etype, conv_dir, bridge_target = self._odef_destroyed_info
        pos = ct.get_position()
        px, py = pos.x, pos.y
        target_pos = Position(tx, ty)

        # --- Phase: navigate adjacent to the target tile ---
        if self._odef_phase == "restore_navigate":
            dist_sq = (px - tx) ** 2 + (py - ty) ** 2
            if dist_sq <= 2:
                self._odef_phase = "restore_clear"
                self._odef_nav_stuck = 0
            else:
                self._odef_nav_stuck += 1
                if self._odef_nav_stuck >= _ODEF_NAV_TIMEOUT:
                    self._odef_nav_stuck = 0
                    return "failed"
                self._visited_tiles.clear()
                map_w = ct.get_map_width()
                map_h = ct.get_map_height()
                nxt = self._astar_harness(px, py, tx, ty,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt is False:
                    return "progress"
                if nxt is None:
                    return "failed"
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                return "progress"

        # --- Phase: clear the tile ---
        if self._odef_phase == "restore_clear":
            # Re-check adjacency (could have been displaced)
            dist_sq = (px - tx) ** 2 + (py - ty) ** 2
            if dist_sq > 2 and not (px == tx and py == ty):
                self._odef_phase = "restore_navigate"
                return "progress"

            bid = ct.get_tile_building_id(target_pos)
            if bid is None:
                # Tile is empty — ready to build
                self._odef_phase = "restore_build"
            elif ct.get_team(bid) == ct.get_team():
                # Don't destroy sentinel until we can afford the replacement
                if etype == EntityType.BRIDGE:
                    ti_cost, ax_cost = ct.get_bridge_cost()
                elif etype == EntityType.SPLITTER:
                    ti_cost, ax_cost = ct.get_splitter_cost()
                elif etype == EntityType.ARMOURED_CONVEYOR:
                    ti_cost, ax_cost = ct.get_armoured_conveyor_cost()
                else:
                    ti_cost, ax_cost = ct.get_conveyor_cost()
                ti, ax = ct.get_global_resources()
                if ti < ti_cost or ax < ax_cost:
                    return "progress"  # wait for funds
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                self._odef_phase = "restore_build"
            else:
                # Enemy building — check if passable before walking on
                ent_code = self.entity_map.get((tx, ty), E_NONE)
                on_tile = (px == tx and py == ty)
                if not on_tile:
                    if ent_code in _ENEMY_PASSABLE or ent_code == _ENEMY_MARKER:
                        # Passable → walk onto it
                        move_dir = pos.direction_to(target_pos)
                        if ct.can_move(move_dir):
                            ct.move(move_dir)
                        return "progress"
                    else:
                        # Impassable enemy → can't reach, fail
                        return "failed"
                # On tile — attack the enemy building
                if ct.can_fire(pos):
                    ct.fire(pos)
                # Check if building is gone after attack
                bid_after = ct.get_tile_building_id(target_pos)
                if bid_after is None:
                    self._odef_phase = "restore_build"
                return "progress"

        # --- Phase: build the original conveyor/bridge ---
        if self._odef_phase == "restore_build":
            built = False
            if etype == EntityType.BRIDGE and bridge_target is not None:
                bt_pos = Position(bridge_target[0], bridge_target[1])
                if ct.can_build_bridge(target_pos, bt_pos):
                    ct.build_bridge(target_pos, bt_pos)
                    built = True
            elif etype == EntityType.CONVEYOR and conv_dir is not None:
                if ct.can_build_conveyor(target_pos, conv_dir):
                    ct.build_conveyor(target_pos, conv_dir)
                    built = True
            elif etype == EntityType.SPLITTER and conv_dir is not None:
                if ct.can_build_splitter(target_pos, conv_dir):
                    ct.build_splitter(target_pos, conv_dir)
                    built = True
            elif etype == EntityType.ARMOURED_CONVEYOR and conv_dir is not None:
                if ct.can_build_armoured_conveyor(target_pos, conv_dir):
                    ct.build_armoured_conveyor(target_pos, conv_dir)
                    built = True

            if built:
                self._odef_destroyed_info = None
                self._odef_phase = None
                return "done"
            return "progress"

        return "failed"

    def _idle_roam(self, ct: Controller, anchor: tuple = None):
        """Roam near an anchor point when idle. Defaults to core_pos.
        Stays within leash distance (dist²≤36) of anchor.
        Picks a random nearby tile, A* toward it,
        falls back to movement toward anchor if stuck."""
        pos = ct.get_position()
        px, py = pos.x, pos.y

        # Determine anchor point (sentinel pos when monitoring, core otherwise)
        if anchor is not None:
            ax, ay = anchor
        elif self.core_pos is not None:
            ax, ay = self.core_pos.x, self.core_pos.y
        else:
            return

        # Stuck detection
        if self._odef_roam_last_pos == (px, py):
            self._odef_roam_stuck += 1
        else:
            self._odef_roam_stuck = 0
            self._odef_roam_last_pos = (px, py)

        # If stuck for 3 rounds, try to move toward anchor, then random
        if self._odef_roam_stuck >= 3:
            anchor_pos = Position(ax, ay)
            toward = pos.direction_to(anchor_pos)
            moved = False
            if toward != Direction.CENTRE:
                adj = pos.add(toward)
                if ct.can_build_road(adj):
                    ct.build_road(adj)
                if ct.can_move(toward):
                    ct.move(toward)
                    moved = True
            if not moved:
                dirs = list(DIRECTIONS)
                random.shuffle(dirs)
                for d in dirs:
                    adj = pos.add(d)
                    if ct.can_build_road(adj):
                        ct.build_road(adj)
                    if ct.can_move(d):
                        ct.move(d)
                        break
            self._odef_roam_target = None
            self._odef_roam_stuck = 0
            return

        # Leash check: if too far from anchor (dist²>9), walk back
        anchor_dist_sq = (px - ax) ** 2 + (py - ay) ** 2
        if anchor_dist_sq > 9:
            self._odef_roam_target = None  # clear roam target
            self._visited_tiles.clear()
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()
            nxt = self._astar_harness(px, py, ax, ay,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt and nxt is not False:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return

        # Pick new roam target if needed
        if self._odef_roam_target is None or \
           (px - self._odef_roam_target[0]) ** 2 + (py - self._odef_roam_target[1]) ** 2 <= 2:
            d = random.choice(DIRECTIONS)
            dx, dy = d.delta()
            offset = random.randint(2, 4)
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()
            rx = max(0, min(map_w - 1, ax + dx * offset))
            ry = max(0, min(map_h - 1, ay + dy * offset))
            self._odef_roam_target = (rx, ry)

        # A* toward roam target
        gx, gy = self._odef_roam_target
        self._visited_tiles.clear()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)

    def _run_offensive_defense(self, ct: Controller):
        """Offensive defense main loop.

        Cycle: scan enemies → place gunner (preferred) or sentinel on active
        conveyor → monitor → reorient if needed → restore conveyor when done →
        repeat or idle roam.
        """
        # --- RESTORING phase: rebuild the original conveyor ---
        if self._odef_phase in ("restore_navigate", "restore_clear", "restore_build"):
            result = self._restore_conveyor(ct)
            if result == "done" or result == "failed":
                self._odef_phase = None
                self._odef_target = None
                self._odef_turret_type = None
            return

        # --- PLACING phase: navigate to tile, destroy conveyor, build turret ---
        if self._odef_phase in ("navigate", "destroy_and_build"):
            if self._odef_turret_type == "gunner":
                result = self._execute_gunner_placement(
                    ct, self._odef_target, None, None)
            else:
                result = self._execute_sentinel_placement(
                    ct, self._odef_target, None, None)
            if result is True:
                # Turret placed — start monitoring
                self._odef_phase = "monitoring"
                self._odef_idle_turns = 0
            elif result is None:
                # Aborted (no enemy in range)
                if self._odef_destroyed_info is not None:
                    # We destroyed a conveyor but couldn't build — restore it
                    self._odef_phase = "restore_navigate"
                else:
                    self._odef_phase = None
                    self._odef_target = None
                    self._odef_turret_type = None
            return

        # --- MONITORING phase: check turret usefulness ---
        if self._odef_phase == "monitoring" and self._odef_target is not None:
            if self._odef_turret_type == "gunner":
                status = self._check_gunner_status(ct, self._odef_target)
            else:
                status = self._check_sentinel_status(ct, self._odef_target)
            if status == "out_of_vision":
                # Drifted too far from turret — walk back toward it
                tx, ty = self._odef_target
                self._visited_tiles.clear()
                pos = ct.get_position()
                map_w = ct.get_map_width()
                map_h = ct.get_map_height()
                nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt and nxt is not False:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    if ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            elif status == "active" or status == "idle":
                # Turret is working or waiting — roam near it
                self._idle_roam(ct, anchor=self._odef_target)
            elif status == "reorient":
                if self._odef_turret_type == "gunner":
                    # Gunner can self-rotate cheaply (10 Ti) in _run_gunner —
                    # just roam and let it handle the rotation itself
                    self._idle_roam(ct, anchor=self._odef_target)
                else:
                    # Sentinel needs reorient — check if a gunner would work instead
                    if self._odef_reorient_enemy is not None:
                        tx, ty = self._odef_target
                        ex, ey = self._odef_reorient_enemy
                        d = Position(tx, ty).direction_to(Position(ex, ey))
                        gunner_dir = self._find_non_blocking_dir_gunner(ct, tx, ty, ex, ey, d)
                        if gunner_dir is not None:
                            self._odef_turret_type = "gunner"
                    # Either way, destroy + rebuild (gunner or sentinel)
                    self._odef_phase = "navigate"
                    # _odef_target stays the same tile
            elif status == "inactive":
                # No enemy for 5+ turns or turret destroyed — restore conveyor
                self._odef_phase = "restore_navigate"
            return

        # --- DEFAULT: scan for enemies and find placement ---

        # If we still owe a conveyor restore (e.g. previous restore timed out),
        # retry it before looking for new placements.
        if self._odef_destroyed_info is not None:
            self._odef_target = (self._odef_destroyed_info[0],
                                 self._odef_destroyed_info[1])
            self._odef_phase = "restore_navigate"
            self._odef_nav_stuck = 0
            return

        active_tiles = self._find_active_conveyor_tiles(ct)

        # Prefer gunner (cheaper: 10 Ti, 10% scaling) over sentinel (30 Ti, 20%)
        placement = self._find_best_gunner_placement(ct, active_tiles)
        if placement is not None:
            tile, direction, enemy = placement
            self._odef_target = tile
            self._odef_phase = "navigate"
            self._odef_turret_type = "gunner"
        else:
            placement = self._find_best_sentinel_placement(ct, active_tiles)
            if placement is not None:
                tile, direction, enemy = placement
                self._odef_target = tile
                self._odef_phase = "navigate"
                self._odef_turret_type = "sentinel"
            else:
                self._idle_roam(ct)
