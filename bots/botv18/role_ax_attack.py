# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — AxAttack mixin: stub.

Spawning logic, role wiring, and behavior are not implemented yet.
"""
from __future__ import annotations

from collections import namedtuple
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional

from cambc import Controller, Direction, EntityType, Position

from constants import (
    DIRECTIONS, ENEMY_OFFSET, E_CORE, E_NONE, E_CONVEYOR, E_BRIDGE, E_MARKER,
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES,
)
from pathfinding import conveyor_astar
from role_conveyor_attack import _get_enemy_core_adjacent_goals


AxAttackVision = namedtuple("AxAttackVision", ["convs", "bots", "turrets"])

_CONVEYOR_TYPES = (
    EntityType.CONVEYOR,
    EntityType.SPLITTER,
    EntityType.BRIDGE,
    EntityType.ARMOURED_CONVEYOR,
)
_TURRET_TYPES = (
    EntityType.GUNNER,
    EntityType.SENTINEL,
    EntityType.BREACH,
    EntityType.LAUNCHER,
)

_SENTINEL_RANGE_SQ = 32
_BREACH_RANGE_SQ = 24
_AXA_IDLE_THRESHOLD = 2  # rounds with no reachable target before turret treated as idle


class AxAttackMixin:
    """Mixin for ax_attack role — stub, behavior TBD.

    Inherits (via Player MRO):
        _find_damaged_friendly_buildings(ct) -> list[(x, y)]   from SharedBotMixin
    """

    def _find_damaged_friendly_buildings(self, ct: Controller) -> list: ...

    def _axa_scan_vision(self, ct: Controller) -> AxAttackVision:
        """Count enemy entities in the bot's vision (r²≤20).

        Returns AxAttackVision(convs, bots, turrets):
            convs   — enemy conveyors, splitters, bridges, armoured conveyors
            bots    — enemy builder bots
            turrets — enemy gunners, sentinels, breaches, launchers
        """
        my_team = ct.get_team()
        convs = 0
        turrets = 0
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in _CONVEYOR_TYPES:
                convs += 1
            elif etype in _TURRET_TYPES:
                turrets += 1

        bots = 0
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            if ct.get_entity_type(uid) == EntityType.BUILDER_BOT:
                bots += 1

        return AxAttackVision(convs=convs, bots=bots, turrets=turrets)

    def _axa_pick_turret_type(self, ct: Controller, vision: AxAttackVision) -> EntityType:
        """Decide whether to place a BREACH or a SENTINEL.

        - turret present in vision            -> BREACH
        - within dist²≤64 of enemy core       -> BREACH
        - ≤2 enemy bots and no turrets        -> SENTINEL
        - otherwise                           -> BREACH
        """
        if vision.turrets > 0:
            return EntityType.BREACH
        ec = getattr(self, "enemy_core_pos", None)
        if ec is not None:
            px, py = ct.get_position()
            dx, dy = px - ec[0], py - ec[1]
            if dx * dx + dy * dy <= 64:
                return EntityType.BREACH
        if vision.bots <= 2:
            return EntityType.SENTINEL
        return EntityType.BREACH

    def _axa_pick_sentinel_dir(self, ct: Controller) -> Direction:
        """Point the sentinel toward the closest visible enemy builder bot.

        Falls back to Direction.NORTH if no enemy bot is in vision.
        """
        my_team = ct.get_team()
        px, py = ct.get_position()
        pos = Position(px, py)
        best_uid = None
        best_d2 = None
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            if ct.get_entity_type(uid) != EntityType.BUILDER_BOT:
                continue
            upos = ct.get_position(uid)
            d2 = (upos.x - px) * (upos.x - px) + (upos.y - py) * (upos.y - py)
            if best_d2 is None or d2 < best_d2:
                best_d2 = d2
                best_uid = uid
        if best_uid is None:
            return Direction.NORTH
        target = ct.get_position(best_uid)
        d = pos.direction_to(target)
        if d == Direction.CENTRE:
            return Direction.NORTH
        return d

    def _axa_pick_breach_dir(self, ct: Controller) -> Direction:
        """Pick breach facing direction.

        - If the enemy core is in any direction's attack pattern, face that direction.
        - Otherwise pick the direction whose attack pattern covers the most
          enemy bots + enemy turrets.
        """
        my_team = ct.get_team()
        px, py = ct.get_position()
        pos = Position(px, py)

        enemy_core_code = E_CORE + ENEMY_OFFSET
        enemy_unit_tiles = set()
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            if ct.get_entity_type(uid) != EntityType.BUILDER_BOT:
                continue
            up = ct.get_position(uid)
            enemy_unit_tiles.add((up.x, up.y))

        enemy_turret_tiles = set()
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in _TURRET_TYPES:
                bp = ct.get_position(bid)
                enemy_turret_tiles.add((bp.x, bp.y))

        best_dir = Direction.NORTH
        best_count = -1
        for d in DIRECTIONS:
            tiles = ct.get_attackable_tiles_from(pos, d, EntityType.BREACH)
            count = 0
            core_hit = False
            for t in tiles:
                tx, ty = t.x, t.y
                if self.entity_map.get((tx, ty), 0) == enemy_core_code:
                    core_hit = True
                if (tx, ty) in enemy_unit_tiles:
                    count += 1
                if (tx, ty) in enemy_turret_tiles:
                    count += 1
            if core_hit:
                return d
            if count > best_count:
                best_count = count
                best_dir = d
        return best_dir

    def _axa_get_feed_target(self, ct: Controller):
        """Return the (x, y) tile the conveyor/splitter/armoured-conveyor/bridge
        under the bot feeds into, or None if the bot is not standing on one of
        those (or the output tile cannot be determined).

        - CONVEYOR / SPLITTER / ARMOURED_CONVEYOR: use ct.get_direction(bid) and
          step one tile in that direction.
        - BRIDGE: use ct.get_bridge_target(bid).
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        bid = ct.get_tile_building_id(pos)
        if bid is None:
            return None
        etype = ct.get_entity_type(bid)
        if etype == EntityType.BRIDGE:
            target = ct.get_bridge_target(bid)
            if target is None:
                return None
            return (target.x, target.y)
        if etype in (EntityType.CONVEYOR, EntityType.SPLITTER, EntityType.ARMOURED_CONVEYOR):
            d = ct.get_direction(bid)
            if d is None or d == Direction.CENTRE:
                return None
            dx, dy = d.delta()
            return (px + dx, py + dy)
        return None

    def _axa_step_conveyor_toward_enemy_core(self, ct: Controller) -> None:
        """Execute one round of conveyor-chain extension toward the enemy core.

        Mirrors the build/advance loop in ConveyorAttackMixin._run_conveyor_attack
        but with no sentinel-stop logic — the turret decision is the caller's job.
        Reuses HarvesterMixin helpers (_conv_walk_to_waypoint, _compute_intermediate_goals,
        _advance_to_next, _execute_bridge_step, _invalidate_path_cache, _check_ti_reserve).
        """
        self._ensure_enemy_core(ct)
        if self.enemy_core_pos is None:
            return
        ex, ey = self.enemy_core_pos

        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        self._debug_goal = (ex, ey)

        if self._conv_walk_to_waypoint(ct, pos, px, py, map_w, map_h):
            return

        goals = _get_enemy_core_adjacent_goals(
            ex, ey, self.terrain_map, self.entity_map, map_w, map_h,
            self.forbidden_tiles)

        int_goals, using_intermediate = self._compute_intermediate_goals(
            px, py, ex, ey, map_w, map_h,
            CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES)
        use_goals = int_goals if int_goals else goals
        if not int_goals:
            using_intermediate = False
        self._using_intermediate = using_intermediate

        if not use_goals:
            return

        if (self._conveyor_path is not None
                and self._conveyor_cache_pos == (px, py)):
            path = self._conveyor_path
        else:
            conv_saved = None
            if self._conv_astar_saved is not None:
                if self._conv_astar_saved[0] == (px, py):
                    conv_saved = self._conv_astar_saved[1]
                else:
                    self._conv_astar_saved = None

            path, _is_merge = conveyor_astar(
                px, py, use_goals, self.terrain_map, self.entity_map,
                map_w, map_h, self.forbidden_tiles, ex, ey,
                saved_state=conv_saved)

            if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                self._conv_astar_saved = ((px, py), path)
                return
            self._conv_astar_saved = None

            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)

        if path is None:
            self._conv_stuck_count += 1
            if self._conv_stuck_count >= 5:
                self._invalidate_path_cache(clear_astar=True)
                self._conv_stuck_count = 0
            return
        self._conv_stuck_count = 0

        if len(path) > 0:
            next_x, next_y = path[0][0], path[0][1]
        else:
            if using_intermediate:
                self._invalidate_path_cache()
                return
            next_x, next_y = px, py
            for ddx_, ddy_ in _CARDINAL_DELTAS:
                ct_x, ct_y = px + ddx_, py + ddy_
                if ex - 1 <= ct_x <= ex + 1 and ey - 1 <= ct_y <= ey + 1:
                    next_x, next_y = ct_x, ct_y
                    break

        ddx = next_x - px
        ddy = next_y - py
        conv_dir = _DELTA_TO_DIRECTION.get((ddx, ddy))

        cur_ent = self.entity_map.get((px, py), E_NONE)
        needs_build = cur_ent not in (E_CONVEYOR, E_BRIDGE)
        if needs_build and conv_dir is not None:
            my_pos = Position(px, py)
            if cur_ent != E_NONE:
                if cur_ent == E_MARKER + ENEMY_OFFSET:
                    pass
                elif cur_ent >= ENEMY_OFFSET:
                    if ct.can_fire(my_pos):
                        ct.fire(my_pos)
                    return
                else:
                    if ct.can_destroy(my_pos):
                        ct.destroy(my_pos)
                    else:
                        return
            conv_ti, _ = ct.get_conveyor_cost()
            if self._check_ti_reserve(ct, conv_ti) and ct.can_build_conveyor(my_pos, conv_dir):
                ct.build_conveyor(my_pos, conv_dir)
                self._my_chain_tiles.add((px, py))
                self._invalidate_path_cache()
                if len(path) == 0 and not using_intermediate:
                    return
                if len(path) > 0 and path[0][2] == EDGE_CONVEYOR:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            return

        if len(path) == 0:
            if using_intermediate:
                self._invalidate_path_cache()
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]
        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h)

    def _axa_scan_visible_enemies(self, ct: Controller):
        """Scan vision for enemy bots, turrets, conveyors, and barriers.

        Returns (enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers),
        each a list of (x, y) tuples. Priority order is bots > turrets >
        conveyors > barriers — matches the offensive-defense convention.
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
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in _TURRET_TYPES:
                bp = ct.get_position(bid)
                enemy_turrets.append((bp.x, bp.y))
            elif etype in _CONVEYOR_TYPES:
                bp = ct.get_position(bid)
                enemy_conveyors.append((bp.x, bp.y))
            elif etype == EntityType.BARRIER:
                bp = ct.get_position(bid)
                enemy_barriers.append((bp.x, bp.y))

        return enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers

    def _axa_find_reachable_enemy_for_turret(self, ct: Controller,
                                             tx: int, ty: int,
                                             turret_type, range_sq: int,
                                             current_dir=None):
        """Best-priority enemy actually hittable by a turret at (tx, ty).

        Scans visible enemies (bots > turrets > conveyors > barriers), keeps
        only those within `range_sq` of the tile, and for each tries
        `current_dir` first (cheap "already aligned" exit) then all 8
        DIRECTIONS until `ct.can_fire_from(...)` succeeds.

        Returns (ex, ey, best_dir) or None.
        """
        groups = self._axa_scan_visible_enemies(ct)
        tile_pos = Position(tx, ty)

        for group in groups:
            candidates = []
            for ex, ey in group:
                d2 = (tx - ex) * (tx - ex) + (ty - ey) * (ty - ey)
                if d2 <= range_sq:
                    candidates.append((d2, ex, ey))
            candidates.sort()

            for _d2, ex, ey in candidates:
                epos = Position(ex, ey)
                if current_dir is not None:
                    if ct.can_fire_from(tile_pos, current_dir, turret_type, epos):
                        return (ex, ey, current_dir)
                for d in DIRECTIONS:
                    if d == current_dir:
                        continue
                    if ct.can_fire_from(tile_pos, d, turret_type, epos):
                        return (ex, ey, d)

        return None

    def _axa_handle_turret_status(self, ct: Controller) -> str:
        """Inspect the turret this bot previously placed and report its status.

        Pure status query — does not move, build, destroy, or heal. The caller
        decides what to do with the result (future work). Uses the local
        `_axa_find_reachable_enemy_for_turret` helper for firing-cone
        validation, so the mixin has no hidden cross-mixin dependency.

        Returns one of:
            "none"          — no turret has been placed yet
            "out_of_vision" — turret tile not in vision this round
            "inactive"      — turret destroyed/missing, or idle streak ≥
                              _AXA_IDLE_THRESHOLD rounds
            "idle"          — no reachable enemy this round, streak < threshold
            "reorient"      — enemy reachable from some direction, but NOT the
                              turret's current facing
            "active"        — enemy reachable from the turret's current facing
        """
        placed = getattr(self, "_axa_placed_turret", None)
        if placed is None:
            return "none"
        if getattr(self, "_axa_idle_turns", None) is None:
            self._axa_idle_turns = 0
        tx, ty, btype, _bdir = placed
        tpos = Position(tx, ty)

        if not ct.is_in_vision(tpos):
            return "out_of_vision"

        bid = ct.get_tile_building_id(tpos)
        if bid is None:
            self._axa_placed_turret = None
            self._axa_idle_turns = 0
            return "inactive"
        etype = ct.get_entity_type(bid)
        if etype not in (EntityType.SENTINEL, EntityType.BREACH):
            self._axa_placed_turret = None
            self._axa_idle_turns = 0
            return "inactive"
        if ct.get_team(bid) != ct.get_team():
            self._axa_placed_turret = None
            self._axa_idle_turns = 0
            return "inactive"

        range_sq = _SENTINEL_RANGE_SQ if btype == "sentinel" else _BREACH_RANGE_SQ
        turret_dir = ct.get_direction(bid)

        result = self._axa_find_reachable_enemy_for_turret(
            ct, tx, ty, etype, range_sq, current_dir=turret_dir)

        if result is not None:
            self._axa_idle_turns = 0
            _ex, _ey, best_dir = result
            return "active" if best_dir == turret_dir else "reorient"

        self._axa_idle_turns += 1
        if self._axa_idle_turns >= _AXA_IDLE_THRESHOLD:
            return "inactive"
        return "idle"

    def _axa_teardown_turret(self, ct: Controller) -> bool:
        """Destroy the previously placed turret and step onto its tile.

        Returns True if the round was spent on teardown (caller must return).
        Returns False when teardown is complete or nothing to tear down —
        caller falls through to the normal ax_attack flow on the freed tile.
        """
        placed = getattr(self, "_axa_placed_turret", None)
        if placed is None:
            return False
        tx, ty, _btype, _bdir = placed
        tpos = Position(tx, ty)

        pos = ct.get_position()
        px, py = pos.x, pos.y
        d2 = (px - tx) * (px - tx) + (py - ty) * (py - ty)

        bid = ct.get_tile_building_id(tpos)
        turret_still_there = False
        if bid is not None and ct.get_team(bid) == ct.get_team():
            etype = ct.get_entity_type(bid)
            if etype in (EntityType.SENTINEL, EntityType.BREACH):
                turret_still_there = True

        # Turret gone, bot standing on tile → teardown complete.
        if not turret_still_there and d2 == 0:
            self._axa_placed_turret = None
            self._axa_idle_turns = 0
            self._axa_turret_target = None
            return False

        # Turret gone, bot off-tile → walk onto the tile.
        if not turret_still_there:
            if d2 <= 2:
                move_dir = pos.direction_to(tpos)
                if ct.can_build_road(tpos):
                    ct.build_road(tpos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                return True
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()
            nxt = self._astar_harness(px, py, tx, ty,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt is False:
                return True
            if nxt is None:
                self._axa_placed_turret = None
                self._axa_idle_turns = 0
                self._axa_turret_target = None
                return False
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return True

        # Turret still present, bot not adjacent → A* toward the turret tile
        # (A* treats the turret tile as impassable, so it stops adjacent).
        if d2 > 2:
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()
            nxt = self._astar_harness(px, py, tx, ty,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt is False:
                return True
            if nxt is None:
                self._axa_placed_turret = None
                self._axa_idle_turns = 0
                self._axa_turret_target = None
                return False
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return True

        # Adjacent (0 < d2 ≤ 2): destroy (free), road, then step onto tile.
        if ct.can_destroy(tpos):
            ct.destroy(tpos)
        if ct.can_build_road(tpos):
            ct.build_road(tpos)
        move_dir = pos.direction_to(tpos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
        return True

    def _run_ax_attack(self, ct: Controller):
        """Ax-attack main loop.

        Pending turret target  → continue _execute_build until placed/failed.
        Enemy turrets/bots in vision → decide BREACH vs SENTINEL, pick direction,
            schedule a turret placement at the bot's current tile.
        Otherwise → extend the conveyor chain one step toward the enemy core.
        """
        pending = getattr(self, "_axa_turret_target", None)
        if pending is not None:
            tx, ty, btype, bdir = pending
            result = self._execute_build(ct, btype, tx, ty, build_dir=bdir)
            if result is True:
                self._axa_placed_turret = (tx, ty, btype, bdir)
                self._axa_idle_turns = 0
                self._axa_turret_target = None
            elif result is None:
                self._axa_turret_target = None
            return

        if getattr(self, "_axa_placed_turret", None) is None:
            self._ensure_enemy_core(ct)
            if self.enemy_core_pos is not None:
                feed = self._axa_get_feed_target(ct)
                if feed is not None:
                    fx, fy = feed
                    ex, ey = self.enemy_core_pos
                    if (fx - ex) * (fx - ex) + (fy - ey) * (fy - ey) <= _BREACH_RANGE_SQ:
                        feed_pos = Position(fx, fy)
                        bdir = None
                        for d in DIRECTIONS:
                            if d == Direction.CENTRE:
                                continue
                            tiles = ct.get_attackable_tiles_from(feed_pos, d, EntityType.BREACH)
                            for t in tiles:
                                if t.x == ex and t.y == ey:
                                    bdir = d
                                    break
                            if bdir is not None:
                                break
                        if bdir is not None:
                            self._axa_turret_target = (fx, fy, "breach", bdir)
                            result = self._execute_build(ct, "breach", fx, fy, build_dir=bdir)
                            if result is True:
                                self._axa_placed_turret = (fx, fy, "breach", bdir)
                                self._axa_idle_turns = 0
                                self._axa_turret_target = None
                            elif result is None:
                                self._axa_turret_target = None
                            return

        status = self._axa_handle_turret_status(ct)
        if status in ("inactive", "reorient"):
            if self._axa_teardown_turret(ct):
                return

        vision = self._axa_scan_vision(ct)
        if vision.bots > 0 or vision.turrets > 0:
            etype = self._axa_pick_turret_type(ct, vision)
            if etype == EntityType.SENTINEL:
                bdir = self._axa_pick_sentinel_dir(ct)
                btype = "sentinel"
            else:
                bdir = self._axa_pick_breach_dir(ct)
                btype = "breach"
            px, py = ct.get_position()
            self._axa_turret_target = (px, py, btype, bdir)
            result = self._execute_build(ct, btype, px, py, build_dir=bdir)
            if result is True:
                self._axa_placed_turret = (px, py, btype, bdir)
                self._axa_idle_turns = 0
                self._axa_turret_target = None
            elif result is None:
                self._axa_turret_target = None
            return

        self._axa_step_conveyor_toward_enemy_core(ct)
