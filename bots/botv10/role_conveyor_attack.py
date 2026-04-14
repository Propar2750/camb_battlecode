# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Conveyor Attack mixin: build conveyor chain toward enemy core, stop at dist² ≤ 32."""

from __future__ import annotations

from cambc import Controller, Position

from constants import (
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION, _CONV_IMPASSABLE,
    DIRECTIONS,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    T_UNKNOWN, T_WALL,
    E_NONE, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_BRIDGE, E_ROAD, E_MARKER,
    ENEMY_OFFSET,
    CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES,
    CONV_ATTACK_STOP_DIST_SQ,
)
from pathfinding import conveyor_astar


def _get_enemy_core_adjacent_goals(ex, ey, terrain_map, entity_map, map_w, map_h, forbidden):
    """Return set of (x, y) tiles cardinally adjacent to the enemy core 3x3 that can receive conveyors."""
    core_tiles = set()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            core_tiles.add((ex + dx, ey + dy))

    goals = set()
    for (tx, ty) in core_tiles:
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = tx + ddx, ty + ddy
            if (nx, ny) in core_tiles:
                continue
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in forbidden:
                continue
            t = terrain_map.get((nx, ny), T_UNKNOWN)
            if t == T_WALL:
                continue
            e = entity_map.get((nx, ny), E_NONE)
            if e in _CONV_IMPASSABLE:
                continue
            goals.add((nx, ny))
    return goals


class ConveyorAttackMixin:
    """Mixin for conveyor attack role: build conveyors toward enemy core, stop at dist² ≤ 32."""

    def _ca_reset(self):
        """Reset conveyor chain-building state. Preserves sentinel/guardian state."""
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        self._is_merge_chain = False
        self._my_chain_tiles = set()
        self._my_bridge_tiles = set()
        self._walk_waypoint = None
        self._conv_astar_saved = None

    def _run_ca_guardian(self, ct: Controller):
        """Guardian mode: scan for damaged friendly buildings, walk to them, heal."""
        pos = ct.get_position()

        # Phase: actively healing
        if self._ca_heal_phase == "heal":
            tx, ty = self._ca_heal_target
            target_pos = Position(tx, ty)
            if ct.can_heal(target_pos):
                ct.heal(target_pos)
                return
            # Target fully healed or gone
            self._ca_heal_phase = None
            self._ca_heal_target = None

        # Phase: walking to damaged entity
        if self._ca_heal_phase == "heal_walk":
            tx, ty = self._ca_heal_target
            target_pos = Position(tx, ty)
            hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2
            if ct.is_in_vision(target_pos):
                bid = ct.get_tile_building_id(target_pos)
                uid = ct.get_tile_builder_bot_id(target_pos)
                target_id = bid or uid
                if target_id is None or ct.get_hp(target_id) >= ct.get_max_hp(target_id):
                    self._ca_heal_phase = None
                    self._ca_heal_target = None
                elif hdist <= 2:
                    self._ca_heal_phase = "heal"
                    if ct.can_heal(target_pos):
                        ct.heal(target_pos)
                    return
                else:
                    self._defender_walk_toward(ct, tx, ty)
                    return
            else:
                self._defender_walk_toward(ct, tx, ty)
                return

        # Scan for damaged friendlies
        target = self._find_damaged_friendly(ct)
        if target:
            dx, dy = target
            hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
            self._ca_heal_target = target
            if hdist <= 2:
                self._ca_heal_phase = "heal"
                target_pos = Position(dx, dy)
                if ct.can_heal(target_pos):
                    ct.heal(target_pos)
            else:
                self._ca_heal_phase = "heal_walk"
                self._defender_walk_toward(ct, dx, dy)

    def _run_conveyor_attack(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Ensure we know the enemy core position
        self._ensure_enemy_core(ct)
        if self.enemy_core_pos is None:
            return
        ex, ey = self.enemy_core_pos

        # --- Pending sentinel placement ---
        if self._ca_sentinel_target is not None:
            sx, sy = self._ca_sentinel_target
            sentinel_pos = Position(sx, sy)
            sdist = (px - sx) ** 2 + (py - sy) ** 2

            if sdist == 0:
                # On the tile — step off
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        return
                return  # stuck, retry next round

            if sdist > 2:
                # Too far — walk closer
                nxt = self._astar_harness(px, py, sx, sy,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt is False:
                    return
                if nxt is not None:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    road_ti, _ = ct.get_road_cost()
                    if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                return

            # Adjacent (0 < dist² ≤ 2) — build sentinel
            sentinel_dir = sentinel_pos.direction_to(Position(ex, ey))
            if ct.can_build_sentinel(sentinel_pos, sentinel_dir):
                ct.build_sentinel(sentinel_pos, sentinel_dir)
                self._ca_sentinel_target = None
                self._ca_guardian = True
            return

        # --- Guardian mode: heal damaged friendly buildings nearby ---
        if self._ca_guardian:
            self._run_ca_guardian(ct)
            return

        self._debug_goal = (ex, ey)

        # --- Walk to waypoint after bridge ---
        if self._conv_walk_to_waypoint(ct, pos, px, py, map_w, map_h):
            return

        # --- Auto-merge: standing on another bot's conveyor/bridge ---
        if self._handle_auto_merge(px, py):
            return

        # --- Compute enemy-core-adjacent goal tiles ---
        goals = _get_enemy_core_adjacent_goals(ex, ey, self.terrain_map,
                                                self.entity_map, map_w, map_h,
                                                self.forbidden_tiles)

        # --- Intermediate targets for long distances ---
        int_goals, using_intermediate = self._compute_intermediate_goals(
            px, py, ex, ey, map_w, map_h, CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES)
        if int_goals:
            use_goals = int_goals
        else:
            use_goals = goals
            using_intermediate = False
        self._using_intermediate = using_intermediate

        # --- Build merge_tiles: known friendly conveyors/bridges ---
        merge_tiles = set()
        for tile_pos, ent in self.entity_map.items():
            if ent in (E_CONVEYOR, E_BRIDGE):
                merge_tiles.add(tile_pos)
        merge_tiles.discard((px, py))
        merge_tiles -= self._my_chain_tiles
        merge_tiles -= self._my_bridge_tiles

        if not use_goals and not merge_tiles:
            return

        # --- Cache path, only recompute when position changes ---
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

            path, is_merge = conveyor_astar(px, py, use_goals, self.terrain_map,
                                            self.entity_map, map_w, map_h,
                                            self.forbidden_tiles, ex, ey,
                                            merge_tiles=merge_tiles,
                                            saved_state=conv_saved,
                                            bad_merge_edges=self._bad_merge_edges)

            if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                self._conv_astar_saved = ((px, py), path)
                return
            self._conv_astar_saved = None

            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)
            self._is_merge_chain = is_merge
        if path is None:
            self._conv_stuck_count += 1
            if self._conv_stuck_count >= 5:
                self._ca_reset()
                self._conv_stuck_count = 0
            return
        self._conv_stuck_count = 0

        # --- Determine direction for conveyor at current tile ---
        if len(path) > 0:
            next_x, next_y = path[0][0], path[0][1]
        else:
            if using_intermediate:
                self._invalidate_path_cache()
                return
            if self._is_merge_chain:
                next_x, next_y = px, py
                for ddx_m, ddy_m in _CARDINAL_DELTAS:
                    mx, my = px + ddx_m, py + ddy_m
                    merge_e = self.entity_map.get((mx, my), E_NONE)
                    if (merge_e in (E_CONVEYOR, E_BRIDGE)
                            and (mx, my) not in self._my_chain_tiles):
                        next_x, next_y = mx, my
                        break
            else:
                # At goal tile — find adjacent enemy core tile to point at
                next_x, next_y = px, py
                for ddx, ddy in _CARDINAL_DELTAS:
                    ct_x, ct_y = px + ddx, py + ddy
                    if ex - 1 <= ct_x <= ex + 1 and ey - 1 <= ct_y <= ey + 1:
                        next_x, next_y = ct_x, ct_y
                        break

        ddx = next_x - px
        ddy = next_y - py
        conv_dir = _DELTA_TO_DIRECTION.get((ddx, ddy))

        # --- Stop condition: next conveyor tile too close to enemy core ---
        next_dist_sq = (next_x - ex) ** 2 + (next_y - ey) ** 2
        if next_dist_sq < CONV_ATTACK_STOP_DIST_SQ:
            self._ca_sentinel_target = (next_x, next_y)

        # --- Reject merge if direction is opposite to target conveyor ---
        if conv_dir is not None and (next_x, next_y) not in self._my_chain_tiles:
            merge_ent = self.entity_map.get((next_x, next_y), E_NONE)
            if merge_ent in (E_CONVEYOR, E_ARMOURED_CONVEYOR):
                merge_pos = Position(next_x, next_y)
                if ct.is_in_vision(merge_pos):
                    merge_bid = ct.get_tile_building_id(merge_pos)
                    if merge_bid is not None:
                        existing_dir = ct.get_direction(merge_bid)
                        if existing_dir == conv_dir.opposite():
                            self._bad_merge_edges.add((px, py, next_x, next_y))
                            self._invalidate_path_cache(clear_astar=True)
                            return

        # --- Build conveyor at current tile if needed ---
        cur_ent = self.entity_map.get((px, py), E_NONE)
        needs_build = cur_ent not in (E_CONVEYOR, E_BRIDGE)
        if needs_build and conv_dir is not None:
            my_pos = Position(px, py)
            if cur_ent != E_NONE:
                if cur_ent == E_MARKER + ENEMY_OFFSET:
                    pass  # enemy marker — build over it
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
                # Chain complete at real goal (enemy-core-adjacent)
                if len(path) == 0 and not using_intermediate:
                    self._ca_reset()
                    return
                # Merge complete
                if self._is_merge_chain and len(path) == 1:
                    merge_x, merge_y = path[0][0], path[0][1]
                    merge_ent = self.entity_map.get((merge_x, merge_y), E_NONE)
                    if merge_ent in (E_CONVEYOR, E_BRIDGE):
                        self._ca_reset()
                        return
                # Auto-merge: next tile already has another bot's conveyor/bridge
                if len(path) > 0 and self._is_foreign_conveyor(path[0][0], path[0][1]):
                    self._ca_reset()
                    return
                # After building conveyor, also try to move forward
                if len(path) > 0 and path[0][2] == EDGE_CONVEYOR and self._ca_sentinel_target is None:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            return

        # --- Auto-merge detection ---
        if self._handle_auto_merge(px, py):
            return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            if using_intermediate:
                self._invalidate_path_cache()
                return
            self._ca_reset()
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]

        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h)
            # Bridge landed in stop zone → place sentinel at bridge target
            if self._walk_waypoint is not None:
                wx, wy = self._walk_waypoint
                wd = (wx - ex) ** 2 + (wy - ey) ** 2
                if wd <= CONV_ATTACK_STOP_DIST_SQ:
                    self._ca_sentinel_target = (wx, wy)
                    self._walk_waypoint = None
