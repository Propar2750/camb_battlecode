# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Axionite harvester mixin: target T_ORE_AX instead of T_ORE_TI.

Near-copy of HarvesterMixin._run_harvester, but searches for axionite ore.
Reuses the same conveyor-chain building machinery from HarvesterMixin
(_run_conveyor_build + phase helpers) — the only real difference is goal
selection (T_ORE_AX instead of T_ORE_TI) and that this role does NOT auto-switch
to ROLE_CONVEYOR_ATTACK based on enemy-core proximity (raw ax is too valuable
to donate).

Scouts convert themselves to ROLE_HARVESTER_AX after reporting symmetry
(_run_scout does `self.role = ROLE_HARVESTER_AX` on completion), so this role
is entered both from initial core spawning (MAX_HARVESTERS_AX=1 after round
HARVESTER_AX_ROUND_THRESHOLD) and from the scout's self-transition.

Raw axionite delivered to a foundry is refined; raw axionite delivered into
our core drops straight to the floor as waste. So this role's job is only
half-done on its own — the paired foundry builder (role_foundry.py) is what
actually converts raw ax into refined ax.

Public API (HarvesterAxMixin):
    _run_harvester_ax(ct)        — main dispatch from main.run() for ROLE_HARVESTER_AX.
    _calculate_goal_ax(ct)       — nearest reachable axionite tile, else
                                    exploration waypoint along init_dir.

State on self:
    goal, _ax_goal_is_ore (separate flag from _goal_is_ore), init_dir,
    unreachable_tiles, _stuck_pos/_stuck_count, _recalc_goal, _visited_tiles,
    _intermediate_goal, _astar_saved.
    Plus all conveyor-chain state from HarvesterMixin (_conveyor_mode,
    _conveyor_path, _my_chain_tiles, ...).

Interactions:
    - Delegates to DefenderMixin._run_defender for opportunistic heals.
    - Delegates to HarvesterMixin._run_conveyor_build for chain building.
    - Calls SharedBotMixin._check_ti_reserve, _astar_harness.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, Position

from pathfinding import dbg

from constants import (
    _CARDINAL_DELTAS,
    _ENEMY_IMPASSABLE_BUILDINGS,
    T_UNKNOWN, T_WALL, T_ORE_TI, T_ORE_AX,
    E_NONE, E_HARVESTER, E_BUILDER_BOT, E_BRIDGE, E_CONVEYOR, E_ROAD, E_MARKER, E_BARRIER,
    ENEMY_OFFSET,
)

if TYPE_CHECKING:
    from typing import Optional


class HarvesterAxMixin:
    """Mixin for axionite harvester: same as HarvesterMixin but targets T_ORE_AX.

    State: _ax_goal_is_ore plus all _conveyor_* / _walk_* fields from HarvesterMixin.
    """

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
                if ent in _ENEMY_IMPASSABLE_BUILDINGS:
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
            print(f"[AX R{ct.get_current_round()} @({pos.x},{pos.y})] goal=ORE {best} dist²={best_dist}")
            print(f"[HA r{ct.get_current_round()} ({pos.x},{pos.y})] phase=goalcalc new_ax_ore_target={best}, dist_sq={best_dist}")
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
        print(f"[AX R{ct.get_current_round()} @({pos.x},{pos.y})] goal=EXPLORE ({gx},{gy}) dir={self.init_dir}")
        print(f"[HA r{ct.get_current_round()} ({pos.x},{pos.y})] phase=goalcalc explore_target=({gx},{gy}), init_dir={self.init_dir}")

    def _run_harvester_ax(self, ct: Controller):
        """Axionite harvester: find ax ore → build harvester → conveyor back to core → foundry setup.
        Same pattern as _run_harvester but targets T_ORE_AX, with an extra foundry phase."""
        _rnd = ct.get_current_round()
        _p = ct.get_position()
        print(f"[AX R{_rnd} @({_p.x},{_p.y})] tick goal={self.goal} is_ore={self._ax_goal_is_ore} "
            f"conv_mode={self._conveyor_mode} stuck={self._stuck_count}")
        if not getattr(self, "_ha_entry_logged", False):
            self._ha_entry_logged = True
            print(f"[HA r{_rnd} ({_p.x},{_p.y})] phase=entry first_run role=HARVESTER_AX goal={self.goal} conv_mode={self._conveyor_mode}")

        # --- Conveyor building mode ---
        if self._conveyor_mode:
            if self._def_phase is not None:
                self._def_phase = None
                self._def_heal_target = None
            print(f"[AX R{_rnd} @({_p.x},{_p.y})] -> conveyor_build "
                f"harvester_pos={self._harvester_pos} start_tile={self._conv_start_tile} "
                f"path_len={len(self._conveyor_path) if self._conveyor_path else 'None'}")
            self._run_conveyor_build(ct, prefer_merge_only=True)
            return

        # --- Opportunistic heal: damaged friendlies within dist² ≤ 13 ---
        pos = ct.get_position()
        should_heal = False
        if self._def_phase is not None:
            should_heal = True
        else:
            target = self._find_damaged_friendly(ct)
            if target is not None and target != (pos.x, pos.y):
                tx, ty = target
                hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2
                if hdist <= 13:
                    self._def_heal_target = target
                    self._def_phase = "heal" if hdist <= 2 else "heal_walk"
                    should_heal = True
        if should_heal:
            self._run_defender(ct)
            return

        # --- Stuck detection ---
        cur = (pos.x, pos.y)
        if cur == self._stuck_pos:
            self._stuck_count += 1
        else:
            self._stuck_pos = cur
            self._stuck_count = 0
        if self._stuck_count >= 10:
            new_dir = self._least_explored_dir(ct)
            if self.goal is not None:
                self._temp_unreachable_until[self.goal] = ct.get_current_round() + 30
                print(f"[AX R{_rnd} @({pos.x},{pos.y})] STUCK>=10 temp_block={self.goal} until+30 dir={new_dir}")
            else:
                print(f"[AX R{_rnd} @({pos.x},{pos.y})] STUCK>=10 dir={new_dir}")
            self.init_dir = new_dir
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

        # --- If goal is ore, delegate placement to _execute_build ---
        if self._ax_goal_is_ore:
            ore_x, ore_y = goal_x, goal_y
            ent = self.entity_map.get((ore_x, ore_y), E_NONE)
            if ent == E_HARVESTER or ent == E_HARVESTER + ENEMY_OFFSET:
                print(f"[AX R{_rnd} @({pos.x},{pos.y})] ore {self.goal} already has HARVESTER -> unreachable")
                self._ax_goal_is_ore = False
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
                print(f"[AX R{_rnd} @({pos.x},{pos.y})] ore {self.goal} blocked by friendly BOT -> unreachable")
                self.unreachable_tiles.add(self.goal)
                self._ax_goal_is_ore = False
                self._recalc_goal = True
                return
            if ent in _ENEMY_IMPASSABLE_BUILDINGS:
                print(f"[AX R{_rnd} @({pos.x},{pos.y})] ore {self.goal} has enemy impassable bldg -> unreachable")
                self.unreachable_tiles.add(self.goal)
                self._ax_goal_is_ore = False
                self._recalc_goal = True
                return

            result = self._execute_build(ct, "harvester", ore_x, ore_y)
            if result is True:
                print(f"[AX MINE SUCCESS] round={_rnd} ore=({ore_x},{ore_y})")
                print(f"[HA r{_rnd} ({pos.x},{pos.y})] phase=build harvester OK ore=({ore_x},{ore_y}) -> conveyor_mode=True")
                self._conveyor_mode = True
                self._harvester_pos = (ore_x, ore_y)
                self._conv_start_tile = None
                self._my_chain_tiles = set()
                self._bad_merge_edges = set()
                self._my_bridge_tiles = set()
                self._ax_goal_is_ore = False
            elif result is None:
                print(f"[AX R{_rnd} @({pos.x},{pos.y})] _execute_build UNREACHABLE ore={self.goal}")
                print(f"[HA r{_rnd} ({pos.x},{pos.y})] phase=build harvester FAIL ore=({ore_x},{ore_y}) -> unreachable+recalc")
                self.unreachable_tiles.add(self.goal)
                self._ax_goal_is_ore = False
                self._recalc_goal = True
            # result False: still working (navigating / waiting) — just return
            return

        # --- Reached non-ore goal ---
        if pos.x == goal_x and pos.y == goal_y:
            self.update_goal_check(ct)
            return

        nxt = self._astar_harness(pos.x, pos.y, goal_x, goal_y,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            print(f"[AX R{_rnd} @({pos.x},{pos.y})] A* resuming to ({goal_x},{goal_y})")
            return
        if nxt is None:
            print(f"[AX R{_rnd} @({pos.x},{pos.y})] A* FAILED to ({goal_x},{goal_y}) goal={self.goal} -> unreachable")
            print(f"[HA r{_rnd} ({pos.x},{pos.y})] phase=move astar=None goal=({goal_x},{goal_y}) -> unreachable+recalc")
            self.unreachable_tiles.add(self.goal)
            if not self._ax_goal_is_ore:
                self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            return

        # Friendly barrier on next step → break it before proceeding.
        if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
            bpos = Position(nxt[0], nxt[1])
            if ct.can_destroy(bpos):
                ct.destroy(bpos)
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        self.update_goal_check(ct)

        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
            print(f"[AX R{_rnd} @({pos.x},{pos.y})] build_road {nxt} goal={self.goal}")
        elif not ct.can_move(move_dir):
            ti, _ax = ct.get_global_resources()
            road_ti, road_ax = ct.get_road_cost()
            print(f"[AX R{_rnd} @({pos.x},{pos.y})] BLOCKED can't move {move_dir.name} to {nxt} "
                f"ti={ti}/{road_ti} ax={_ax}/{road_ax} goal={self.goal}")
            if ti < road_ti or _ax < road_ax:
                if self._stuck_count > 0:
                    self._stuck_count -= 1
            return
        if ct.can_move(move_dir):
            ct.move(move_dir)
            print(f"[AX R{_rnd} @({pos.x},{pos.y})] move {move_dir.name} -> {nxt} goal={self.goal}")
