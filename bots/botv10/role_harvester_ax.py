# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v6 — Axionite harvester mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, Position

from constants import (
    _CARDINAL_DELTAS,
    T_UNKNOWN, T_WALL, T_ORE_TI, T_ORE_AX,
    E_NONE, E_HARVESTER, E_BUILDER_BOT, E_BRIDGE, E_CONVEYOR, E_ROAD,
    ENEMY_OFFSET,
)

if TYPE_CHECKING:
    from typing import Optional


class HarvesterAxMixin:
    """Mixin for axionite harvester role: find ax ore, build harvester, chain to core."""

    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    goal: Optional[tuple]
    _ax_goal_is_ore: bool
    unreachable_tiles: set
    init_dir: tuple
    _stuck_pos: Optional[tuple]
    _stuck_count: int
    _recalc_goal: bool
    _visited_tiles: set
    _intermediate_goal: Optional[tuple]
    _astar_saved: Optional[tuple]
    _my_bridge_tiles: set
    _conveyor_mode: bool
    _my_chain_tiles: set

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> object: ...
    def _least_explored_dir(self, px: int, py: int, map_w: int, map_h: int) -> tuple: ...
    def update_goal_check(self, ct: Controller, pos: Position, map_w: int, map_h: int) -> None: ...
    def _run_conveyor_build(self, ct: Controller) -> None: ...

    def _calculate_goal_ax(self, ct: Controller):
        """Calculate goal: nearest axionite tile, or extend direction from core outward."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Core-adjacent exclusion zone (12 cardinal tiles around 3x3 core)
        core_adj = set()
        if self.core_pos is not None:
            cx, cy = self.core_pos.x, self.core_pos.y
            for dx in range(-1, 2):
                core_adj.add((cx + dx, cy - 2))
                core_adj.add((cx + dx, cy + 2))
            for dy in range(-1, 2):
                core_adj.add((cx - 2, cy + dy))
                core_adj.add((cx + 2, cy + dy))

        best = None
        best_dist = float('inf')
        for (tx, ty), t_code in self.terrain_map.items():
            if t_code == T_ORE_AX:
                if (tx, ty) in self.unreachable_tiles:
                    continue
                if (tx, ty) in core_adj:
                    continue
                ent = self.entity_map.get((tx, ty), E_NONE)
                if ent == E_HARVESTER or ent == E_HARVESTER + ENEMY_OFFSET:
                    continue
                if ent == E_BRIDGE or ent == E_CONVEYOR:
                    continue
                if self.temp_entity_map.get((tx, ty), E_NONE) == E_BUILDER_BOT:
                    continue
                dist = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best = (tx, ty)

        if best is not None:
            self.goal = best
            self._ax_goal_is_ore = True
            return

        # Fallback: extend init_dir from current position outward
        dx, dy = self.init_dir
        if dx == 0 and dy == 0:
            dx, dy = 1, 0

        gx, gy = pos.x, pos.y
        n = 0
        all_explored = True
        while True:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                break
            gx, gy = nx, ny
            if (gx, gy) not in self.terrain_map:
                all_explored = False
            n += 1
            if n > 10:
                break

        if all_explored or n == 0:
            self.init_dir = self._least_explored_dir(ct)
            dx, dy = self.init_dir
            gx, gy = pos.x, pos.y
            n = 0
            while True:
                nx, ny = gx + dx, gy + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    break
                gx, gy = nx, ny
                n += 1
                if n > 10:
                    break

        self.goal = (gx, gy)
        self._ax_goal_is_ore = False

    def _run_harvester_ax(self, ct: Controller):
        """Axionite harvester: find ax ore → build harvester → conveyor back to core → foundry setup.
        Same pattern as _run_harvester but targets T_ORE_AX, with an extra foundry phase."""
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

        if self.goal is None or self._recalc_goal:
            self._calculate_goal_ax(ct)
            self._recalc_goal = False
            self._visited_tiles.clear()
            self._intermediate_goal = None
            self._astar_saved = None
            self._my_bridge_tiles = set()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        goal_x, goal_y = self.goal

        # --- If goal is ore and we're cardinally adjacent, build harvester ---
        if self._ax_goal_is_ore:
            ore_x, ore_y = goal_x, goal_y
            ent = self.entity_map.get((ore_x, ore_y), E_NONE)
            if ent == E_HARVESTER:
                self._ax_goal_is_ore = False
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
                self._ax_goal_is_ore = False
                self._recalc_goal = True
                return
            dx, dy = ore_x - pos.x, ore_y - pos.y
            is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
            if is_cardinal_adj:
                ore_pos = Position(ore_x, ore_y)
                if ent >= ENEMY_OFFSET:
                    if ct.can_fire(ore_pos):
                        ct.fire(ore_pos)
                    return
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
                    self._ax_goal_is_ore = False
                elif ent != E_NONE and ent != E_ROAD:
                    self.unreachable_tiles.add(self.goal)
                    self._ax_goal_is_ore = False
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
            return
        if nxt is None:
            self.unreachable_tiles.add(self.goal)
            if not self._ax_goal_is_ore:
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
            ti, _ax = ct.get_global_resources()
            road_ti, road_ax = ct.get_road_cost()
            if ti < road_ti or _ax < road_ax:
                if self._stuck_count > 0:
                    self._stuck_count -= 1
            return
        if ct.can_move(move_dir):
            ct.move(move_dir)
