# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v6 — Harvester mixin: ore exploration, harvester placement, conveyor chain building."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, Position

from constants import (
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION, _CONV_IMPASSABLE,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    T_UNKNOWN, T_WALL, T_ORE_TI, T_ORE_AX,
    E_NONE, E_BUILDER_BOT, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_BRIDGE, E_ROAD, E_HARVESTER, E_MARKER,
    ENEMY_OFFSET,
    CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES,
)
from pathfinding import conveyor_astar, _get_core_adjacent_goals

if TYPE_CHECKING:
    from typing import Optional


class HarvesterMixin:
    """Mixin for harvester role: explore, build harvesters, chain conveyors to core."""

    core_pos: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    goal: Optional[tuple]
    _goal_is_ore: bool
    _goal_is_steal: bool
    _conveyor_mode: bool
    _stuck_pos: Optional[tuple]
    _stuck_count: int
    _recalc_goal: bool
    _visited_tiles: set
    _intermediate_goal: Optional[tuple]
    _astar_saved: Optional[tuple]
    _my_bridge_tiles: set
    _conveyor_path: Optional[list]
    _conveyor_cache_pos: Optional[tuple]
    _using_intermediate: bool
    _conv_astar_saved: Optional[tuple]
    _is_merge_chain: bool
    _my_chain_tiles: set
    _conv_stuck_count: int
    _walk_waypoint: Optional[tuple]
    _harvester_pos: Optional[tuple]
    _conv_start_tile: Optional[tuple]
    unreachable_tiles: set
    forbidden_tiles: set
    init_dir: tuple

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> object: ...
    def _least_explored_dir(self, px: int, py: int, map_w: int, map_h: int) -> tuple: ...
    def _calculate_goal(self, ct: Controller, pos: Position, map_w: int, map_h: int,
                        ore_type: int = ...) -> None: ...
    def update_goal_check(self, ct: Controller, pos: Position, map_w: int, map_h: int) -> None: ...

    def _run_harvester(self, ct: Controller):
        """Harvester state machine:
        1. Explore outward to find titanium ore (A* toward init_dir).
        2. Once ore is found, walk to a cardinal neighbor and build a harvester.
        3. Switch to conveyor-building mode to chain resources back to core.
        4. After chain is complete, loop back to step 1."""
        # --- Conveyor building mode ---
        if self._conveyor_mode:
            self._run_conveyor_build(ct)
            return

        # --- Stuck detection ---
        pos = ct.get_position()
        cur = (pos.x, pos.y)
        if cur == self._stuck_pos:
            self._stuck_count += 1
        else:
            self._stuck_pos = cur
            self._stuck_count = 0
        if self._stuck_count >= 8:
            self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            self._stuck_count = 0

        #TODO : Change logic to recalculate goal when you see an ore in the way
        if self.goal is None or self._recalc_goal:
            self._calculate_goal(ct)
            self._recalc_goal = False
            self._visited_tiles.clear()
            self._intermediate_goal = None
            self._astar_saved = None
            self._my_bridge_tiles = set()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        goal_x, goal_y = self.goal

        # --- If goal is ore and we're cardinally adjacent, build harvester ---
        if self._goal_is_ore:
            ore_x, ore_y = goal_x, goal_y
            ent = self.entity_map.get((ore_x, ore_y), E_NONE)

            # --- Steal target: enemy harvester gone → recalculate ---
            if self._goal_is_steal:
                if ent != E_HARVESTER + ENEMY_OFFSET:
                    self._goal_is_ore = False
                    self._goal_is_steal = False
                    self._recalc_goal = True
                    return
            else:
                # If a friendly harvester already exists on the target ore, abandon and recalculate
                if ent == E_HARVESTER:
                    self._goal_is_ore = False
                    self.unreachable_tiles.add(self.goal)
                    self._recalc_goal = True
                    return
                if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
                    self._goal_is_ore = False
                    self._recalc_goal = True
                    return

            dx, dy = ore_x - pos.x, ore_y - pos.y
            is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
            if is_cardinal_adj:
                if self._goal_is_steal:
                    # Stealing: enter conveyor mode directly — no harvester build
                    self._conveyor_mode = True
                    self._harvester_pos = (ore_x, ore_y)
                    self._conv_start_tile = None
                    self._my_chain_tiles = set()
                    self._bad_merge_edges = set()
                    self._my_bridge_tiles = set()
                    self._goal_is_ore = False
                    self._goal_is_steal = False
                    return

                ore_pos = Position(ore_x, ore_y)
                # Enemy building on ore — attack it (2 damage for 2 Ti)
                if ent >= ENEMY_OFFSET:
                    if ct.can_fire(ore_pos):
                        ct.fire(ore_pos)
                    return  # takes multiple rounds to destroy; retry next round
                # Destroy friendly road on ore if one was built accidentally
                # Don't destroy conveyors/bridges — they may be active chains
                if ent == E_ROAD:
                    if ct.can_destroy(ore_pos):
                        ct.destroy(ore_pos)
                harv_ti, _ = ct.get_harvester_cost()
                if self._check_ti_reserve(ct, harv_ti) and ct.can_build_harvester(ore_pos):
                    ct.build_harvester(ore_pos)
                    self._conveyor_mode = True
                    self._harvester_pos = (ore_x, ore_y)
                    self._conv_start_tile = None
                    self._my_chain_tiles = set()
                    self._bad_merge_edges = set()
                    self._my_bridge_tiles = set()
                    self._goal_is_ore = False
                elif ent != E_NONE and ent != E_ROAD:
                    # Friendly building (conveyor/bridge/etc.) blocking — skip this ore
                    self.unreachable_tiles.add(self.goal)
                    self._goal_is_ore = False
                    self._recalc_goal = True
                return

            # Retarget A* to nearest cardinal neighbor of the ore
            best_adj = None
            best_dist = float('inf')
            for ddx, ddy in _CARDINAL_DELTAS:
                ax, ay = ore_x + ddx, ore_y + ddy
                if ax < 0 or ax >= map_w or ay < 0 or ay >= map_h:
                    continue
                t = self.terrain_map.get((ax, ay), T_UNKNOWN)
                if t in (T_WALL, T_ORE_TI, T_ORE_AX):
                    continue
                dist = (ax - pos.x) ** 2 + (ay - pos.y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best_adj = (ax, ay)
            if best_adj is None:
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            goal_x, goal_y = best_adj

        # --- Reached non-ore goal ---
        if pos.x == goal_x and pos.y == goal_y:
            self.update_goal_check(ct)
            return

        nxt = self._astar_harness(pos.x, pos.y, goal_x, goal_y,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing across rounds, wait
        if nxt is None:
            if not self._goal_is_steal:
                self.unreachable_tiles.add(self.goal)
            if not self._goal_is_ore:
                self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        self.update_goal_check(ct)

        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        elif not ct.can_move(move_dir):
            # Can't build road and can't move — check if insufficient funds
            ti, _ax = ct.get_global_resources()
            road_ti, road_ax = ct.get_road_cost()
            if ti < road_ti or _ax < road_ax:
                if self._stuck_count > 0:
                    self._stuck_count -= 1
            return
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Conveyor chain building (RETURN_TO_CORE)
    # ------------------------------------------------------------------

    def _run_conveyor_build(self, ct: Controller):
        """Build a conveyor chain from the harvester tile back to the core.
        Uses conveyor A* to plan an optimal path (cardinal conveyors + bridges).
        For long distances, uses intermediate waypoints to stay within the A*
        expansion limit (800 nodes). Can merge into existing friendly conveyor chains."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        cx, cy = self.core_pos.x, self.core_pos.y

        # --- Navigate to optimal chain start tile ---
        if self._conv_start_tile is not None:
            sx, sy = self._conv_start_tile
            if px == sx and py == sy:
                self._conv_start_tile = None
                self._harvester_pos = None
            else:
                nxt = self._astar_harness(px, py, sx, sy,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt is False:
                    return  # A* still computing
                if nxt is None:
                    # Can't reach start tile — fall back to normal conveyor from here
                    self._conv_start_tile = None
                    self._harvester_pos = None
                    return
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                return

        if self._harvester_pos is not None:
            hx, hy = self._harvester_pos
            goals = _get_core_adjacent_goals(cx, cy, self.terrain_map,
                                              self.entity_map, map_w, map_h,
                                              self.forbidden_tiles)
            merge_tiles = set()
            for tile_pos, ent in self.entity_map.items():
                if ent in (E_CONVEYOR, E_BRIDGE):
                    merge_tiles.add(tile_pos)
            merge_tiles.discard((px, py))

            if not goals and not merge_tiles:
                self._harvester_pos = None
                self._conv_astar_saved = None
            else:
                manhattan = abs(hx - cx) + abs(hy - cy)
                if manhattan > 10:
                    dx = cx - hx
                    dy = cy - hy
                    mag = max(abs(dx), abs(dy), 1)
                    int_x = hx + round(dx * 10 / mag)
                    int_y = hy + round(dy * 10 / mag)
                    # TODO : Fallback intermediate
                    temp_goals = set()
                    for ddx in range(-2, 3):
                        for ddy in range(-2, 3):
                            tx, ty = int_x + ddx, int_y + ddy
                            if 0 <= tx < map_w and 0 <= ty < map_h:
                                t = self.terrain_map.get((tx, ty), T_UNKNOWN)
                                if t == T_WALL:
                                    continue
                                e = self.entity_map.get((tx, ty), E_NONE)
                                if e in _CONV_IMPASSABLE:
                                    continue
                                if (tx, ty) in self.forbidden_tiles:
                                    continue
                                temp_goals.add((tx, ty))
                    if temp_goals:
                        use_goals = temp_goals
                    else:
                        use_goals = goals
                else:
                    use_goals = goals

                conv_saved = None
                if self._conv_astar_saved is not None:
                    if self._conv_astar_saved[0] == (hx, hy):
                        conv_saved = self._conv_astar_saved[1]
                    else:
                        self._conv_astar_saved = None

                path, is_merge = conveyor_astar(hx, hy, use_goals, self.terrain_map,
                                                self.entity_map, map_w, map_h,
                                                self.forbidden_tiles, cx, cy,
                                                merge_tiles=merge_tiles,
                                                saved_state=conv_saved,
                                                bad_merge_edges=self._bad_merge_edges)

                if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                    self._conv_astar_saved = ((hx, hy), path)
                    return
                self._conv_astar_saved = None

                if path and len(path) > 0 and path[0][2] == EDGE_CONVEYOR:
                    # First step must be cardinal to harvester (not a bridge)
                    self._conv_start_tile = (path[0][0], path[0][1])
                    self._harvester_pos = None
                    if px == self._conv_start_tile[0] and py == self._conv_start_tile[1]:
                        self._conv_start_tile = None
                else:
                    # No path, or first step is a bridge — fall back to normal
                    self._harvester_pos = None
            return

        # --- Walking to bridge target ---
        if self._walk_waypoint is not None:
            wx, wy = self._walk_waypoint
            if px == wx and py == wy:
                self._walk_waypoint = None
            else:
                nxt = self._astar_harness(px, py, wx, wy,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map,
                                          strict_goal=True)
                if nxt and nxt is not False:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    road_ti, _ = ct.get_road_cost()
                    if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                elif nxt is None:
                    self._conveyor_path = None
                    self._conveyor_cache_pos = None
                    self._walk_waypoint = None
                return

        # --- Early auto-merge: standing on another bot's conveyor/bridge ---
        cur_ent_early = self.entity_map.get((px, py), E_NONE)
        if (cur_ent_early in (E_CONVEYOR, E_BRIDGE)
                and (px, py) not in self._my_chain_tiles
                and (px, py) not in self._my_bridge_tiles):
            if not self._my_chain_tiles and not self._my_bridge_tiles:
                self._conveyor_mode = False
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                self._is_merge_chain = False
                self._walk_waypoint = None
                self._harvester_pos = None
                self._conv_start_tile = None
                self._recalc_goal = True
                self._goal_is_ore = False
                return
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = px + ddx, py + ddy
                if (nx, ny) in self._my_chain_tiles or (nx, ny) in self._my_bridge_tiles:
                    self._conveyor_mode = False
                    self._conveyor_path = None
                    self._conveyor_cache_pos = None
                    self._is_merge_chain = False
                    self._my_chain_tiles = set()
                    self._bad_merge_edges = set()
                    self._my_bridge_tiles = set()
                    self._walk_waypoint = None
                    self._harvester_pos = None
                    self._conv_start_tile = None
                    self._recalc_goal = True
                    self._goal_is_ore = False
                    return

        # --- Compute core-adjacent goal tiles ---
        goals = _get_core_adjacent_goals(cx, cy, self.terrain_map,
                                          self.entity_map, map_w, map_h,
                                          self.forbidden_tiles)

        # --- Fix 4: Intermediate targets for long distances ---
        manhattan = abs(px - cx) + abs(py - cy)
        using_intermediate = False
        if manhattan > CONV_INTERMEDIATE_MANHATTAN:
            dx = cx - px
            dy = cy - py
            mag = max(abs(dx), abs(dy), 1)
            int_x = px + round(dx * INTERMEDIATE_STEP_TILES / mag)
            int_y = py + round(dy * INTERMEDIATE_STEP_TILES / mag)
            # TODO : Fallback intermediate
            temp_goals = set()
            for ddx in range(-2, 3):
                for ddy in range(-2, 3):
                    tx, ty = int_x + ddx, int_y + ddy
                    if 0 <= tx < map_w and 0 <= ty < map_h:
                        t = self.terrain_map.get((tx, ty), T_UNKNOWN)
                        if t == T_WALL:
                            continue
                        e = self.entity_map.get((tx, ty), E_NONE)
                        if e in _CONV_IMPASSABLE:
                            continue
                        if (tx, ty) in self.forbidden_tiles:
                            continue
                        temp_goals.add((tx, ty))
            if temp_goals:
                use_goals = temp_goals
                using_intermediate = True
            else:
                use_goals = goals
        else:
            use_goals = goals
        self._using_intermediate = using_intermediate

        # --- Build merge_tiles: known friendly conveyors/bridges ---
        merge_tiles = set()
        for tile_pos, ent in self.entity_map.items():
            if ent in (E_CONVEYOR, E_BRIDGE):
                merge_tiles.add(tile_pos)
        # Don't merge into a tile we're standing on
        merge_tiles.discard((px, py))
        # Don't merge into conveyors/bridges this bot built in the current chain
        merge_tiles -= self._my_chain_tiles
        merge_tiles -= self._my_bridge_tiles

        if not use_goals and not merge_tiles:
            return

        # --- Fix 3b: Cache path, only recompute when position changes ---
        if (self._conveyor_path is not None
                and self._conveyor_cache_pos == (px, py)):
            path = self._conveyor_path
        else:
            # Check for saved conveyor A* state to resume
            conv_saved = None
            if self._conv_astar_saved is not None:
                if self._conv_astar_saved[0] == (px, py):
                    conv_saved = self._conv_astar_saved[1]
                else:
                    self._conv_astar_saved = None

            path, is_merge = conveyor_astar(px, py, use_goals, self.terrain_map,
                                   self.entity_map, map_w, map_h,
                                   self.forbidden_tiles, cx, cy,
                                   merge_tiles=merge_tiles,
                                   saved_state=conv_saved,
                                   bad_merge_edges=self._bad_merge_edges)

            # Check if conveyor A* needs to resume next round
            if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                self._conv_astar_saved = ((px, py), path)
                return  # wait for next round
            self._conv_astar_saved = None

            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)
            self._is_merge_chain = is_merge
        if path is None:
            self._conv_stuck_count += 1
            if self._conv_stuck_count >= 5:
                self._conveyor_mode = False
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                self._is_merge_chain = False
                self._my_chain_tiles = set()
                self._bad_merge_edges = set()
                self._my_bridge_tiles = set()
                self._walk_waypoint = None
                self._harvester_pos = None
                self._conv_start_tile = None
                self._recalc_goal = True
                self._goal_is_ore = False
                self._conv_stuck_count = 0
            return
        self._conv_stuck_count = 0

        # --- Determine direction for conveyor at current tile ---
        # path[0] is the next tile toward core; if at goal, point at core/merge tile
        if len(path) > 0:
            next_x, next_y = path[0][0], path[0][1]
        else:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                return
            if self._is_merge_chain:
                # At last tile before merge — find the adjacent merge conveyor/bridge
                # (must NOT be one we built ourselves in this chain)
                next_x, next_y = px, py
                for ddx_m, ddy_m in _CARDINAL_DELTAS:
                    mx, my = px + ddx_m, py + ddy_m
                    merge_e = self.entity_map.get((mx, my), E_NONE)
                    if (merge_e in (E_CONVEYOR, E_BRIDGE)
                            and (mx, my) not in self._my_chain_tiles):
                        next_x, next_y = mx, my
                        break
            else:
                # At goal tile — find adjacent core tile to point at
                next_x, next_y = px, py
                for ddx, ddy in _CARDINAL_DELTAS:
                    ct_x, ct_y = px + ddx, py + ddy
                    if cx - 1 <= ct_x <= cx + 1 and cy - 1 <= ct_y <= cy + 1:
                        next_x, next_y = ct_x, ct_y
                        break

        ddx = next_x - px
        ddy = next_y - py
        conv_dir = _DELTA_TO_DIRECTION.get((ddx, ddy))

        # --- Reject merge if our direction is opposite to the target conveyor ---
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
                            self._conveyor_path = None
                            self._conveyor_cache_pos = None
                            self._conv_astar_saved = None
                            return

        # --- Flow measurement before merge ---
        if self._is_merge_chain and len(path) == 1:
            merge_x, merge_y = path[0][0], path[0][1]
            merge_ent = self.entity_map.get((merge_x, merge_y), E_NONE)
            if merge_ent in (E_CONVEYOR, E_BRIDGE):
                flow_rate = None
                # Check cache for recent result (within 100 rounds)
                cached = self.conv_flow_rates.get((merge_x, merge_y))
                if cached is not None and ct.get_current_round() - cached[1] <= 100:
                    flow_rate = cached[0]
                else:
                    if not self._flow_calc_active:
                        self._flow_calc_active = True
                        self._flow_calc_tile = (merge_x, merge_y)
                        self._flow_reset()
                        return  # start measuring next round
                    result = self._measure_conveyor_flow(ct, merge_x, merge_y, no_pathfind=True)
                    if result is None:
                        return  # still measuring, idle
                    self._flow_calc_active = False
                    self._flow_calc_tile = None
                    flow_rate = result
                # Reject merge if flow is negative (overloaded)
                if flow_rate is not None and flow_rate < 0:
                    self._bad_merge_edges.add((px, py, merge_x, merge_y))
                    self._conveyor_path = None
                    self._conveyor_cache_pos = None
                    self._conv_astar_saved = None
                    return
            # Proceed with building

        # --- Build conveyor at current tile if needed ---
        cur_ent = self.entity_map.get((px, py), E_NONE)
        needs_build = cur_ent not in (E_CONVEYOR, E_BRIDGE)
        if needs_build and conv_dir is not None:
            my_pos = Position(px, py)
            # Clear existing building first (enemy markers can be built over)
            if cur_ent != E_NONE:
                if cur_ent == E_MARKER + ENEMY_OFFSET:
                    pass  # enemy marker — build over it
                elif cur_ent >= ENEMY_OFFSET:
                    # Enemy building — attack it (2 damage for 2 Ti)
                    if ct.can_fire(my_pos):
                        ct.fire(my_pos)
                    return  # will take multiple rounds to destroy; retry next round
                else:
                    # Friendly building — instant destroy
                    if ct.can_destroy(my_pos):
                        ct.destroy(my_pos)
                    else:
                        return
            conv_ti, _ = ct.get_conveyor_cost()
            if self._check_ti_reserve(ct, conv_ti) and ct.can_build_conveyor(my_pos, conv_dir):
                ct.build_conveyor(my_pos, conv_dir)
                self._my_chain_tiles.add((px, py))
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                # If at real goal (core-adjacent), chain is complete
                if len(path) == 0 and not using_intermediate:
                    self._conveyor_mode = False
                    self._is_merge_chain = False
                    self._my_chain_tiles = set()
                    self._bad_merge_edges = set()
                    self._my_bridge_tiles = set()
                    self._walk_waypoint = None
                    self._harvester_pos = None
                    self._conv_start_tile = None
                    self._recalc_goal = True
                    self._goal_is_ore = False
                    return
                # Merge: last remaining tile is the existing conveyor/bridge — chain complete
                if self._is_merge_chain and len(path) == 1:
                    merge_x, merge_y = path[0][0], path[0][1]
                    merge_ent = self.entity_map.get((merge_x, merge_y), E_NONE)
                    if merge_ent in (E_CONVEYOR, E_BRIDGE):
                        self._conveyor_mode = False
                        self._is_merge_chain = False
                        self._my_chain_tiles = set()
                        self._bad_merge_edges = set()
                        self._my_bridge_tiles = set()
                        self._walk_waypoint = None
                        self._harvester_pos = None
                        self._conv_start_tile = None
                        self._recalc_goal = True
                        self._goal_is_ore = False
                        return
                # Auto-merge: next tile already has another bot's conveyor/bridge
                if len(path) > 0:
                    nxt_x, nxt_y = path[0][0], path[0][1]
                    nxt_ent = self.entity_map.get((nxt_x, nxt_y), E_NONE)
                    if (nxt_ent in (E_CONVEYOR, E_BRIDGE)
                            and (nxt_x, nxt_y) not in self._my_chain_tiles
                            and (nxt_x, nxt_y) not in self._my_bridge_tiles):
                        self._conveyor_mode = False
                        self._is_merge_chain = False
                        self._my_chain_tiles = set()
                        self._bad_merge_edges = set()
                        self._my_bridge_tiles = set()
                        self._walk_waypoint = None
                        self._harvester_pos = None
                        self._conv_start_tile = None
                        self._recalc_goal = True
                        self._goal_is_ore = False
                        return
                # Fix 3a: After building conveyor, also try to move forward
                if len(path) > 0 and path[0][2] == EDGE_CONVEYOR:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            else:
                # can_build_conveyor failed — check if resource shortage
                conv_ti, conv_ax = ct.get_conveyor_cost()
                ti, ax = ct.get_global_resources()
                if ti < conv_ti or ax < conv_ax:
                    return  # wait for resources
            return

        # --- Auto-merge detection: standing on another bot's conveyor/bridge ---
        if (cur_ent in (E_CONVEYOR, E_BRIDGE)
                and (px, py) not in self._my_chain_tiles
                and (px, py) not in self._my_bridge_tiles):
            # First tile of chain — existing conveyor/bridge already here, no need to build
            if not self._my_chain_tiles and not self._my_bridge_tiles:
                self._conveyor_mode = False
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                self._is_merge_chain = False
                self._walk_waypoint = None
                self._harvester_pos = None
                self._conv_start_tile = None
                self._recalc_goal = True
                self._goal_is_ore = False
                return
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = px + ddx, py + ddy
                if (nx, ny) in self._my_chain_tiles or (nx, ny) in self._my_bridge_tiles:
                    self._conveyor_mode = False
                    self._conveyor_path = None
                    self._conveyor_cache_pos = None
                    self._is_merge_chain = False
                    self._my_chain_tiles = set()
                    self._bad_merge_edges = set()
                    self._my_bridge_tiles = set()
                    self._walk_waypoint = None
                    self._harvester_pos = None
                    self._conv_start_tile = None
                    self._recalc_goal = True
                    self._goal_is_ore = False
                    return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                return
            # At goal and already has conveyor — done
            self._conveyor_mode = False
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._is_merge_chain = False
            self._my_chain_tiles = set()
            self._bad_merge_edges = set()
            self._my_bridge_tiles = set()
            self._walk_waypoint = None
            self._harvester_pos = None
            self._conv_start_tile = None
            self._recalc_goal = True
            self._goal_is_ore = False
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]

        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h)

    def _advance_to_next(self, ct, pos, step, map_w, map_h):
        """Move toward the next tile in the conveyor path. Build road if needed."""
        step_x, step_y = step[0], step[1]
        target_pos = Position(step_x, step_y)

        # Check adjacency (action radius² ≤ 2)
        dist_sq = (pos.x - step_x) ** 2 + (pos.y - step_y) ** 2
        if dist_sq > 2:
            nxt = self._astar_harness(pos.x, pos.y, step_x, step_y,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt and nxt is not False:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            elif nxt is None:
                self._conveyor_path = None
                self._conveyor_cache_pos = None
            return

        ent = self.entity_map.get((step_x, step_y), E_NONE)

        # Enemy building on target — walkable (conveyors), move onto it
        # Next round, _run_conveyor_build will detect enemy building and attack
        if ent >= ENEMY_OFFSET:
            move_dir = pos.direction_to(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # Need a walkable surface to move onto
        if ent == E_NONE:
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(target_pos):
                ct.build_road(target_pos)
            else:
                # Check if resource shortage — wait for resources
                road_ti, road_ax = ct.get_road_cost()
                ti, ax = ct.get_global_resources()
                if ti < road_ti or ax < road_ax:
                    return  # wait for resources
            # Move onto road in same turn (move uses move_cooldown, not action_cooldown)
            move_dir = pos.direction_to(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # Tile already walkable (road, conveyor, etc.) — just move
        move_dir = pos.direction_to(target_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _execute_bridge_step(self, ct, pos, step, path, map_w, map_h):
        # Bridge step: (bridge_x, bridge_y, EDGE_BRIDGE, target_x, target_y)
        bridge_x, bridge_y = step[0], step[1]
        target_x, target_y = step[3], step[4]
        bridge_pos = Position(bridge_x, bridge_y)
        target_pos = Position(target_x, target_y)

        # Check adjacency to bridge position
        dist_sq = (pos.x - bridge_x) ** 2 + (pos.y - bridge_y) ** 2
        if dist_sq > 2:
            nxt = self._astar_harness(pos.x, pos.y, bridge_x, bridge_y,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt and nxt is not False:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            elif nxt is None:
                self._conveyor_path = None
                self._conveyor_cache_pos = None
            return

        ent = self.entity_map.get((bridge_x, bridge_y), E_NONE)

        # Enemy building on bridge tile — move onto it first, then fire next round
        if ent >= ENEMY_OFFSET and ent != E_MARKER + ENEMY_OFFSET:
            if pos.x == bridge_x and pos.y == bridge_y:
                # Standing on enemy building — fire to destroy
                if ct.can_fire(bridge_pos):
                    ct.fire(bridge_pos)
            else:
                # Adjacent — move onto it first
                move_dir = pos.direction_to(bridge_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return
        # Destroy friendly road on bridge tile if needed
        if ent == E_ROAD:
            if ct.can_destroy(bridge_pos):
                ct.destroy(bridge_pos)
            else:
                return
        # Existing friendly conveyor/bridge — don't destroy, treat as auto-merge
        if (ent in (E_CONVEYOR, E_BRIDGE)
                and (bridge_x, bridge_y) not in self._my_chain_tiles
                and (bridge_x, bridge_y) not in self._my_bridge_tiles):
            self._conveyor_mode = False
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._is_merge_chain = False
            self._my_chain_tiles = set()
            self._bad_merge_edges = set()
            self._my_bridge_tiles = set()
            self._walk_waypoint = None
            self._harvester_pos = None
            self._conv_start_tile = None
            self._recalc_goal = True
            self._goal_is_ore = False
            return

        # --- Flow measurement before bridge merge ---
        target_ent_pre = self.entity_map.get((target_x, target_y), E_NONE)
        if (target_ent_pre in (E_CONVEYOR, E_BRIDGE)
                and (target_x, target_y) not in self._my_chain_tiles
                and (target_x, target_y) not in self._my_bridge_tiles):
            flow_rate = None
            # Check cache for recent result (within 100 rounds)
            cached = self.conv_flow_rates.get((target_x, target_y))
            if cached is not None and ct.get_current_round() - cached[1] <= 100:
                flow_rate = cached[0]
            else:
                if not self._flow_calc_active:
                    self._flow_calc_active = True
                    self._flow_calc_tile = (target_x, target_y)
                    self._flow_reset()
                    return
                result = self._measure_conveyor_flow(ct, target_x, target_y, no_pathfind=True)
                if result is None:
                    return  # still measuring, idle
                self._flow_calc_active = False
                self._flow_calc_tile = None
                flow_rate = result
            # Reject merge if flow is negative (overloaded)
            if flow_rate is not None and flow_rate < 0:
                self._bad_merge_edges.add((pos.x, pos.y, target_x, target_y))
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                self._conv_astar_saved = None
                return

        # Build bridge
        bridge_ti, _ = ct.get_bridge_cost()
        if self._check_ti_reserve(ct, bridge_ti) and ct.can_build_bridge(bridge_pos, target_pos):
            ct.build_bridge(bridge_pos, target_pos)
            self._my_bridge_tiles.add((bridge_x, bridge_y))
            # If bridge target is an existing friendly conveyor/bridge, chain is complete
            target_ent = self.entity_map.get((target_x, target_y), E_NONE)
            if (target_ent in (E_CONVEYOR, E_BRIDGE)
                    and (target_x, target_y) not in self._my_chain_tiles
                    and (target_x, target_y) not in self._my_bridge_tiles):
                self._conveyor_mode = False
                self._is_merge_chain = False
                self._my_chain_tiles = set()
                self._bad_merge_edges = set()
                self._my_bridge_tiles = set()
                self._walk_waypoint = None
                self._harvester_pos = None
                self._conv_start_tile = None
                self._recalc_goal = True
                self._goal_is_ore = False
                return
            self._walk_waypoint = (target_x, target_y)
        else:
            # Check if resource shortage — wait for resources
            bridge_ti, bridge_ax = ct.get_bridge_cost()
            ti, ax = ct.get_global_resources()
            if ti < bridge_ti or ax < bridge_ax:
                return  # wait for resources
