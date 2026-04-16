# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v11 — Harvester mixin: ore exploration, harvester placement, conveyor chain building."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import (
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION, _CONV_IMPASSABLE,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    T_UNKNOWN, T_WALL, T_ORE_TI, T_ORE_AX,
    E_NONE, E_BUILDER_BOT, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_BRIDGE, E_ROAD, E_HARVESTER, E_MARKER, E_BARRIER,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER, E_FOUNDRY, E_SPLITTER,
    ENEMY_OFFSET,
    CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES,
    ROLE_CONVEYOR_ATTACK, ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER,
)
from pathfinding import conveyor_astar, _get_core_adjacent_goals

if TYPE_CHECKING:
    from typing import Optional

# ---------------------------------------------------------------------------
# Harvester interrupt (damage response) constants
# ---------------------------------------------------------------------------

# Fields saved/restored when a harvester interrupts to respond to damage
_HARV_SAVE_FIELDS = (
    '_conveyor_mode', '_conveyor_path', '_conveyor_cache_pos',
    '_conv_astar_saved', '_using_intermediate', '_intermediate_goal',
    '_is_merge_chain', '_my_chain_tiles', '_my_bridge_tiles',
    '_bad_merge_edges', '_conv_stuck_count', '_walk_waypoint',
    '_harvester_pos', '_conv_start_tile',
    '_barrier_phase', '_barrier_ore_pos', '_barrier_conv_tile',
    '_barrier_remaining', '_barrier_auto_merge',
    'goal', '_goal_is_ore', '_goal_is_steal', '_recalc_goal',
    '_stuck_pos', '_stuck_count',
    '_visited_tiles', 'init_dir',
    '_astar_saved',
)
# Set-type fields that need shallow copy to avoid aliasing
_HARV_SAVE_SETS = frozenset((
    '_my_chain_tiles', '_my_bridge_tiles', '_bad_merge_edges', '_visited_tiles',
))
# Conveyor-family entity types to scan for damage
_CHAIN_ETYPES = frozenset((
    EntityType.CONVEYOR, EntityType.SPLITTER,
    EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE,
))
_HARV_INTERRUPT_TIMEOUT = 30  # max rounds in interrupt before aborting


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
    known_symmetry: int
    bulletin_tile: Optional[Position]
    enemy_core_pos: Optional[tuple]
    _barrier_phase: bool
    _barrier_ore_pos: Optional[tuple]
    _barrier_conv_tile: Optional[tuple]
    _barrier_remaining: list
    _harv_interrupt_active: bool
    _harv_interrupt_phase: Optional[str]
    _harv_interrupt_target: Optional[tuple]
    _harv_saved_state: Optional[dict]
    _harv_interrupt_rounds: int

    # ------------------------------------------------------------------
    # Enemy core
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _reset_conveyor_state(self):
        """Reset all conveyor-building state and schedule goal recalculation."""
        self._conveyor_mode = False
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        self._is_merge_chain = False
        self._my_chain_tiles = set()
        # NOTE: _bad_merge_edges is intentionally NOT cleared here.
        # Clearing it causes an infinite loop: bot forgets the bad merge,
        # rediscovers the same path, hits the same merge, resets, repeats.
        # _bad_merge_edges is cleared when a NEW harvester chain starts (lines 238, 262).
        self._my_bridge_tiles = set()
        self._walk_waypoint = None
        self._harvester_pos = None
        self._conv_start_tile = None
        self._recalc_goal = True
        self._goal_is_ore = False

    def _invalidate_path_cache(self, clear_astar: bool = False):
        """Clear cached conveyor path so it's recomputed next round."""
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        if clear_astar:
            self._conv_astar_saved = None

    def _is_foreign_conveyor(self, x: int, y: int) -> bool:
        """Check if tile has a conveyor/bridge not built by this bot in the current chain."""
        ent = self.entity_map.get((x, y), E_NONE)
        return (ent in (E_CONVEYOR, E_BRIDGE)
                and (x, y) not in self._my_chain_tiles
                and (x, y) not in self._my_bridge_tiles)

    def _handle_auto_merge(self, px: int, py: int) -> bool:
        """Check if standing on a foreign conveyor/bridge and trigger auto-merge.
        Returns True if auto-merge was triggered (caller should return)."""
        if not self._is_foreign_conveyor(px, py):
            return False
        if not self._my_chain_tiles and not self._my_bridge_tiles:
            self._reset_conveyor_state()
            return True
        for ddx, ddy in _CARDINAL_DELTAS:
            if (px + ddx, py + ddy) in self._my_chain_tiles or (px + ddx, py + ddy) in self._my_bridge_tiles:
                self._reset_conveyor_state()
                return True
        return False

    def _compute_intermediate_goals(self, origin_x: int, origin_y: int,
                                     cx: int, cy: int,
                                     map_w: int, map_h: int,
                                     threshold: int, step_tiles: int) -> tuple:
        """Compute intermediate goal tiles for long-distance conveyor paths.
        Returns (goal_set, using_intermediate)."""
        manhattan = abs(origin_x - cx) + abs(origin_y - cy)
        if manhattan <= threshold:
            return (set(), False)
        dx = cx - origin_x
        dy = cy - origin_y
        mag = max(abs(dx), abs(dy), 1)
        int_x = origin_x + round(dx * step_tiles / mag)
        int_y = origin_y + round(dy * step_tiles / mag)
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
        return (temp_goals, bool(temp_goals))

    # ------------------------------------------------------------------
    # Barrier protection phase — place barriers around ore before harvester
    # ------------------------------------------------------------------

    # Entities that should NOT be destroyed on a barrier target tile.
    _BARRIER_SKIP_FRIENDLY = frozenset((
        E_BARRIER, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_BRIDGE, E_SPLITTER,
        E_HARVESTER, E_FOUNDRY, E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    ))

    def _enter_barrier_phase(self, ct: Controller, ore_x: int, ore_y: int):
        """Enter barrier placement phase. Bot must be cardinally adjacent to ore.
        Phase flow: walk_to_ore → place barriers → build harvester."""
        self._barrier_phase = "walk_to_ore"
        self._barrier_ore_pos = (ore_x, ore_y)
        self._barrier_conv_tile = None
        self._barrier_remaining = []
        self._barrier_auto_merge = False

    def _barrier_build_ore(self, ct: Controller, pos, px, py, ore_x, ore_y):
        """Shared helper: destroy road on ore and build harvester.
        Bot must be cardinally or diagonally adjacent (dist² ≤ 2).
        Returns False on success, True if still working, None if failed (abort)."""
        ore_pos = Position(ore_x, ore_y)
        ent_ore = self.entity_map.get((ore_x, ore_y), E_NONE)

        # Friendly harvester already placed by another bot — abort
        if ent_ore == E_HARVESTER:
            return None
        # Another builder bot on ore — wait
        if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
            return True
        # Enemy building on ore — attack it
        if ent_ore >= ENEMY_OFFSET and ent_ore != E_MARKER + ENEMY_OFFSET:
            if ct.can_fire(ore_pos):
                ct.fire(ore_pos)
            return True
        # Friendly conveyor/bridge/other non-destroyable building — abort
        if ent_ore != E_NONE and ent_ore != E_ROAD and ent_ore != E_BARRIER \
                and ent_ore != E_MARKER + ENEMY_OFFSET:
            return None
        # Destroy friendly road/barrier on ore
        if ent_ore == E_ROAD or ent_ore == E_BARRIER:
            if ct.can_destroy(ore_pos):
                ct.destroy(ore_pos)

        harv_ti, _ = ct.get_harvester_cost()
        if self._check_ti_reserve(ct, harv_ti) and ct.can_build_harvester(ore_pos):
            ct.build_harvester(ore_pos)
            return False  # success
        return True  # wait for resources

    def _barrier_build_fallback(self, ct, pos, px, py, ore_x, ore_y, map_w, map_h):
        """Conv tile has impassable entity. Break one of our barriers,
        move to that cardinal, build harvester, enter conveyor mode (old flow)."""
        ore_pos = Position(ore_x, ore_y)

        if px == ore_x and py == ore_y:
            # Still on ore — find a barrier we placed and destroy it
            for ddx, ddy in _CARDINAL_DELTAS:
                bx, by = ore_x + ddx, ore_y + ddy
                if bx < 0 or bx >= map_w or by < 0 or by >= map_h:
                    continue
                if (bx, by) == self._barrier_conv_tile:
                    continue  # that's the blocked tile
                ent = self.entity_map.get((bx, by), E_NONE)
                if ent == E_BARRIER:
                    barrier_pos = Position(bx, by)
                    if ct.can_destroy(barrier_pos):
                        ct.destroy(barrier_pos)
                    # Build road so we can walk there
                    road_ti, _ = ct.get_road_cost()
                    if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(barrier_pos):
                        ct.build_road(barrier_pos)
                    move_dir = pos.direction_to(barrier_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                    return True
            return True  # no barrier to break, wait

        # Off ore — build harvester
        result = self._barrier_build_ore(ct, pos, px, py, ore_x, ore_y)
        if result is None:
            # Ore blocked (another bot placed harvester, etc.) — abort
            self._barrier_phase = False
            self.unreachable_tiles.add((ore_x, ore_y))
            self._reset_conveyor_state()
            return True
        if result is False:
            self._barrier_phase = False
            # Check auto-merge after placing harvester
            for ddx, ddy in _CARDINAL_DELTAS:
                ax, ay = ore_x + ddx, ore_y + ddy
                adj_ent = self.entity_map.get((ax, ay), E_NONE)
                if adj_ent in (E_CONVEYOR, E_BRIDGE):
                    self._reset_conveyor_state()
                    return True
            # No auto-merge — enter conveyor mode
            self._conveyor_mode = True
            self._harvester_pos = (ore_x, ore_y)
            self._conv_start_tile = None
            self._my_chain_tiles = set()
            self._bad_merge_edges = set()
            self._my_bridge_tiles = set()
        return True

    def _run_barrier_phase(self, ct: Controller) -> bool:
        """Barrier protection state machine.
        Sub-phases:
          "walk_to_ore" -- build road on ore, walk onto it
          "place"       -- compute conveyor dir from ore, place barriers on other cardinals
          "build"       -- step off onto conveyor tile via _conv_navigate_to_start, build harvester
        Returns True if phase is still active (caller should return)."""
        if not self._barrier_phase:
            return False

        pos = ct.get_position()
        px, py = pos.x, pos.y
        ore_x, ore_y = self._barrier_ore_pos
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # ==============================================================
        # SUB-PHASE 1: Walk onto the ore tile
        # ==============================================================
        if self._barrier_phase == "walk_to_ore":
            if px == ore_x and py == ore_y:
                self._barrier_phase = "place"
                return self._run_barrier_phase(ct)

            ore_pos = Position(ore_x, ore_y)
            ent_ore = self.entity_map.get((ore_x, ore_y), E_NONE)

            # Re-validate: another bot placed harvester → abort
            if ent_ore == E_HARVESTER:
                self._barrier_phase = False
                self.unreachable_tiles.add((ore_x, ore_y))
                self._recalc_goal = True
                return True
            # Another builder bot on ore → wait
            if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
                return True
            # Friendly conveyor/bridge/other blocking → abort
            if ent_ore not in (E_NONE, E_ROAD, E_BARRIER) \
                    and ent_ore < ENEMY_OFFSET and ent_ore != E_MARKER + ENEMY_OFFSET:
                self._barrier_phase = False
                self.unreachable_tiles.add((ore_x, ore_y))
                self._recalc_goal = True
                return True

            if ent_ore >= ENEMY_OFFSET and ent_ore != E_MARKER + ENEMY_OFFSET:
                if ct.can_fire(ore_pos):
                    ct.fire(ore_pos)
                return True

            if ent_ore == E_BARRIER:
                if ct.can_destroy(ore_pos):
                    ct.destroy(ore_pos)

            # Build road on ore so we can walk onto it (if not already a road)
            if ent_ore != E_ROAD:
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(ore_pos):
                    ct.build_road(ore_pos)
                else:
                    return True

            move_dir = pos.direction_to(ore_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return True

        # ==============================================================
        # SUB-PHASE 2: Compute conveyor direction + place barriers
        # ==============================================================
        if self._barrier_phase == "place":
            # --- First entry: compute conveyor exit direction ---
            if self._barrier_conv_tile is None and not self._barrier_remaining:
                cx, cy = self.core_pos.x, self.core_pos.y
                goals = _get_core_adjacent_goals(cx, cy, self.terrain_map,
                                                  self.entity_map, map_w, map_h,
                                                  self.forbidden_tiles)
                merge_tiles = set()
                for tile_pos, ent in self.entity_map.items():
                    if ent in (E_CONVEYOR, E_BRIDGE):
                        merge_tiles.add(tile_pos)

                # --- Auto-merge: check if a cardinal neighbor already has
                #     a friendly conveyor/bridge. If so, skip A*. ---
                conv_tile = None
                auto_merge = False
                for ddx, ddy in _CARDINAL_DELTAS:
                    nx, ny = ore_x + ddx, ore_y + ddy
                    adj_ent = self.entity_map.get((nx, ny), E_NONE)
                    if adj_ent in (E_CONVEYOR, E_BRIDGE):
                        conv_tile = (nx, ny)
                        auto_merge = True
                        break

                # --- Pre-check: if all 4 cardinals are blocked by impassable
                #     entities, A* will fail. If a friendly barrier is among
                #     them, break it first to open a path for A*. ---
                if not auto_merge:
                    all_blocked = True
                    barrier_to_break = None
                    for ddx, ddy in _CARDINAL_DELTAS:
                        nx, ny = ore_x + ddx, ore_y + ddy
                        if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                            continue
                        adj_ent = self.entity_map.get((nx, ny), E_NONE)
                        t = self.terrain_map.get((nx, ny), T_UNKNOWN)
                        if t == T_WALL:
                            continue  # wall — blocked
                        if adj_ent in _CONV_IMPASSABLE:
                            # Blocked, but remember friendly barriers we can break
                            if adj_ent == E_BARRIER and barrier_to_break is None:
                                barrier_to_break = (nx, ny)
                            continue
                        # Found a free cardinal — A* can work
                        all_blocked = False
                        break

                    if all_blocked and barrier_to_break is not None:
                        bpos = Position(barrier_to_break[0], barrier_to_break[1])
                        if ct.can_destroy(bpos):
                            ct.destroy(bpos)
                        return True  # retry next round with barrier gone

                if not auto_merge and (goals or merge_tiles):
                    int_goals, _ = self._compute_intermediate_goals(
                        ore_x, ore_y, cx, cy, map_w, map_h, 10, 10)
                    use_goals = int_goals if int_goals else goals

                    # If open cardinals exist, forbid adjacent barrier tiles
                    # so A* doesn't route through them unnecessarily
                    conv_forbidden = set(self.forbidden_tiles)
                    if not all_blocked:
                        for ddx, ddy in _CARDINAL_DELTAS:
                            bx, by = ore_x + ddx, ore_y + ddy
                            if self.entity_map.get((bx, by), E_NONE) == E_BARRIER:
                                conv_forbidden.add((bx, by))

                    conv_saved = None
                    if self._conv_astar_saved is not None:
                        if self._conv_astar_saved[0] == (ore_x, ore_y):
                            conv_saved = self._conv_astar_saved[1]
                        else:
                            self._conv_astar_saved = None

                    path, is_merge = conveyor_astar(
                        ore_x, ore_y, use_goals, self.terrain_map,
                        self.entity_map, map_w, map_h,
                        conv_forbidden, cx, cy,
                        merge_tiles=merge_tiles,
                        saved_state=conv_saved,
                        bad_merge_edges=getattr(self, '_bad_merge_edges', set()))

                    if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                        self._conv_astar_saved = ((ore_x, ore_y), path)
                        return True
                    self._conv_astar_saved = None

                    if path and len(path) > 0:
                        conv_tile = (path[0][0], path[0][1])

                if conv_tile is None:
                    self._barrier_phase = False
                    return False

                self._barrier_auto_merge = auto_merge

                self._barrier_conv_tile = conv_tile

                remaining = []
                for ddx, ddy in _CARDINAL_DELTAS:
                    nx, ny = ore_x + ddx, ore_y + ddy
                    if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                        continue
                    if (nx, ny) == conv_tile:
                        continue
                    t = self.terrain_map.get((nx, ny), T_UNKNOWN)
                    if t == T_WALL:
                        continue
                    remaining.append((nx, ny))
                self._barrier_remaining = remaining

            # --- Place barriers (bot is on ore, targets are cardinal-adjacent) ---
            while self._barrier_remaining:
                bx, by = self._barrier_remaining[0]
                target_pos = Position(bx, by)
                ent = self.entity_map.get((bx, by), E_NONE)

                if ent == E_BARRIER:
                    self._barrier_remaining.pop(0)
                    continue
                if ent in self._BARRIER_SKIP_FRIENDLY:
                    self._barrier_remaining.pop(0)
                    continue

                if self.temp_entity_map.get((bx, by), E_NONE) == E_BUILDER_BOT:
                    self._barrier_remaining.append(self._barrier_remaining.pop(0))
                    return True

                if ent == E_ROAD:
                    if ct.can_destroy(target_pos):
                        ct.destroy(target_pos)

                elif ent >= ENEMY_OFFSET:
                    enemy_base = ent - ENEMY_OFFSET
                    if enemy_base == E_MARKER:
                        pass
                    elif enemy_base in (E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR,
                                         E_BRIDGE, E_ROAD):
                        if px == bx and py == by:
                            if ct.can_fire(target_pos):
                                ct.fire(target_pos)
                            return True
                        else:
                            move_dir = pos.direction_to(target_pos)
                            if ct.can_move(move_dir):
                                ct.move(move_dir)
                            return True
                    else:
                        self._barrier_remaining.pop(0)
                        continue

                elif ent != E_NONE:
                    self._barrier_remaining.pop(0)
                    continue

                # If we moved off ore to destroy enemy building, step back
                if px != ore_x or py != ore_y:
                    ore_dir = pos.direction_to(Position(ore_x, ore_y))
                    if ct.can_move(ore_dir):
                        ct.move(ore_dir)
                    return True

                barrier_ti, _ = ct.get_barrier_cost()
                if self._check_ti_reserve(ct, barrier_ti) and ct.can_build_barrier(target_pos):
                    ct.build_barrier(target_pos)
                    self._barrier_remaining.pop(0)
                    continue
                else:
                    return True

            # All barriers placed
            self._barrier_phase = "build"
            return self._run_barrier_phase(ct)

        # ==============================================================
        # SUB-PHASE 3: Step off onto conveyor tile + build harvester
        # ==============================================================
        if self._barrier_phase == "build":
            cvx, cvy = self._barrier_conv_tile
            conv_ent = self.entity_map.get((cvx, cvy), E_NONE)
            conv_temp = self.temp_entity_map.get((cvx, cvy), E_NONE)

            # --- Auto-merge: conv tile has friendly conveyor/bridge ---
            # Move diagonally off ore, destroy road on ore, place harvester.
            # Harvester auto-feeds into the existing chain.
            if self._barrier_auto_merge:
                if px == ore_x and py == ore_y:
                    # Still on ore — move to a diagonal neighbor
                    for ddx, ddy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                        nx, ny = ore_x + ddx, ore_y + ddy
                        if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                            continue
                        step_pos = Position(nx, ny)
                        road_ti, _ = ct.get_road_cost()
                        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(step_pos):
                            ct.build_road(step_pos)
                        move_dir = pos.direction_to(step_pos)
                        if ct.can_move(move_dir):
                            ct.move(move_dir)
                            return True
                    return True  # no diagonal available, wait

                # Off ore — destroy road, build harvester
                result = self._barrier_build_ore(ct, pos, px, py, ore_x, ore_y)
                if result is None:
                    self._barrier_phase = False
                    self.unreachable_tiles.add((ore_x, ore_y))
                    self._reset_conveyor_state()
                elif result is False:
                    self._barrier_phase = False
                    self._reset_conveyor_state()
                return True

            # --- Case 1: Temporary entity (another bot) → wait ---
            if conv_temp == E_BUILDER_BOT and not (px == cvx and py == cvy):
                return True

            # --- Case 2: Enemy walkable building → move onto and destroy ---
            if conv_ent in (E_CONVEYOR + ENEMY_OFFSET, E_SPLITTER + ENEMY_OFFSET,
                            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
                            E_BRIDGE + ENEMY_OFFSET, E_ROAD + ENEMY_OFFSET):
                conv_pos = Position(cvx, cvy)
                if px == cvx and py == cvy:
                    if ct.can_fire(conv_pos):
                        ct.fire(conv_pos)
                    return True
                else:
                    move_dir = pos.direction_to(conv_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                    return True

            # --- Case 3: Impassable entity (not friendly barrier) → fallback ---
            if conv_ent != E_NONE and conv_ent != E_ROAD and conv_ent != E_BARRIER \
                    and conv_ent != E_MARKER and conv_ent != E_MARKER + ENEMY_OFFSET:
                return self._barrier_build_fallback(ct, pos, px, py,
                                                     ore_x, ore_y, map_w, map_h)

            # --- Case 4: Clear tile → normal navigate + build harvester ---
            self._conv_start_tile = self._barrier_conv_tile
            if self._conv_navigate_to_start(ct, pos, px, py, map_w, map_h):
                return True

            # Arrived at conveyor start tile -- build harvester on ore
            result = self._barrier_build_ore(ct, pos, px, py, ore_x, ore_y)
            if result is None:
                # Ore blocked — abort
                self._barrier_phase = False
                self.unreachable_tiles.add((ore_x, ore_y))
                self._reset_conveyor_state()
                return True
            if result is False:
                # Harvester placed successfully
                self._barrier_phase = False
                # Check if harvester auto-feeds into existing conveyor/bridge
                for ddx, ddy in _CARDINAL_DELTAS:
                    ax, ay = ore_x + ddx, ore_y + ddy
                    adj_ent = self.entity_map.get((ax, ay), E_NONE)
                    if adj_ent in (E_CONVEYOR, E_BRIDGE):
                        self._reset_conveyor_state()
                        return True
                # No auto-merge — enter conveyor mode
                self._conveyor_mode = True
                self._harvester_pos = (ore_x, ore_y)
                self._conv_start_tile = None
                self._my_chain_tiles = set()
                self._bad_merge_edges = set()
                self._my_bridge_tiles = set()
                return True
            return True  # still working (attacking enemy, waiting for bot, resources)

        # Unknown sub-phase
        self._barrier_phase = False
        return False

    # ------------------------------------------------------------------
    # Harvester interrupt — damage response system
    # ------------------------------------------------------------------

    def _harv_scan_damaged(self, ct):
        """Scan visible friendly conveyors/bridges for damage.
        Returns (x, y) of the nearest damaged chain building, or None."""
        my_team = ct.get_team()
        pos = ct.get_position()
        best = None
        best_dist = float('inf')

        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in _CHAIN_ETYPES:
                continue
            hp = ct.get_hp(bid)
            max_hp = ct.get_max_hp(bid)
            if hp >= max_hp:
                continue
            epos = ct.get_position(bid)
            d = pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best = (epos.x, epos.y)

        return best

    def _harv_save_state(self):
        """Save all harvester state into _harv_saved_state dict."""
        saved = {}
        for field in _HARV_SAVE_FIELDS:
            val = getattr(self, field)
            if field in _HARV_SAVE_SETS:
                saved[field] = set(val) if val else set()
            elif isinstance(val, list):
                saved[field] = list(val)
            else:
                saved[field] = val
        self._harv_saved_state = saved
        # Reset navigation state so interrupt can use fresh A*
        self._astar_saved = None
        self._visited_tiles = set()

    def _harv_restore_state(self):
        """Restore all harvester state from _harv_saved_state and end interrupt."""
        if self._harv_saved_state is not None:
            for field, val in self._harv_saved_state.items():
                setattr(self, field, val)
        self._harv_saved_state = None
        self._harv_interrupt_active = False
        self._harv_interrupt_phase = None
        self._harv_interrupt_target = None
        self._harv_interrupt_rounds = 0
        # Invalidate stale A* (position changed during interrupt)
        self._astar_saved = None
        self._conv_astar_saved = None

    def _harv_check_enemies_nearby(self, ct):
        """Return (x, y) of the nearest visible enemy unit, or None."""
        my_team = ct.get_team()
        pos = ct.get_position()
        best = None
        best_dist = float('inf')

        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                epos = ct.get_position(uid)
                d = pos.distance_squared(epos)
                if d < best_dist:
                    best_dist = d
                    best = (epos.x, epos.y)

        return best

    def _harv_find_damaged_nearby(self, ct):
        """Find nearest damaged friendly conveyor/bridge in vision.
        Returns (x, y) or None."""
        my_team = ct.get_team()
        pos = ct.get_position()
        best = None
        best_dist = float('inf')

        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in _CHAIN_ETYPES:
                continue
            hp = ct.get_hp(bid)
            max_hp = ct.get_max_hp(bid)
            if hp >= max_hp:
                continue
            epos = ct.get_position(bid)
            d = pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best = (epos.x, epos.y)

        return best

    def _run_harvester_interrupt(self, ct):
        """Handle the damage response interrupt.

        Phases:
          "navigate" — A* toward damaged conveyor/bridge
          "fight"    — chase and attack visible enemy units (offensive defense)
          "heal"     — heal damaged conveyors/bridges (defender behavior)

        Transitions:
          navigate → fight (if enemy spotted)
          navigate → heal  (arrived at target)
          fight    → heal  (no enemies left)
          heal     → fight (enemy reappears)
          heal     → done  (nothing left to heal)
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Timeout: abort if stuck too long
        self._harv_interrupt_rounds += 1
        if self._harv_interrupt_rounds > _HARV_INTERRUPT_TIMEOUT:
            self._harv_restore_state()
            return

        # Debug indicator: red during fight, blue during heal, orange during navigate
        if self._harv_interrupt_target is not None:
            tx, ty = self._harv_interrupt_target
            if self._harv_interrupt_phase == "fight":
                ct.draw_indicator_dot(pos, 255, 0, 0)
                ct.draw_indicator_line(pos, Position(tx, ty), 255, 0, 0)
            elif self._harv_interrupt_phase == "heal":
                ct.draw_indicator_dot(pos, 0, 100, 255)
                ct.draw_indicator_line(pos, Position(tx, ty), 0, 100, 255)
            else:
                ct.draw_indicator_dot(pos, 255, 165, 0)
                ct.draw_indicator_line(pos, Position(tx, ty), 255, 165, 0)
            self._debug_goal = (tx, ty)

        # ── Phase: NAVIGATE to damaged building ──
        if self._harv_interrupt_phase == "navigate":
            # Check for enemies en route — switch to fight immediately
            enemy = self._harv_check_enemies_nearby(ct)
            if enemy is not None:
                self._harv_interrupt_phase = "fight"
                # Fall through to fight phase below

            else:
                tx, ty = self._harv_interrupt_target
                target_pos = Position(tx, ty)

                # If target is in vision and no longer damaged, cancel interrupt
                if ct.is_in_vision(target_pos):
                    bid = ct.get_tile_building_id(target_pos)
                    if bid is None or ct.get_hp(bid) >= ct.get_max_hp(bid):
                        self._harv_restore_state()
                        return

                dist_sq = (px - tx) ** 2 + (py - ty) ** 2
                if dist_sq <= 2:
                    # Adjacent — transition to heal
                    self._harv_interrupt_phase = "heal"
                    # Fall through to heal phase below
                else:
                    # Walk toward target
                    self._visited_tiles.clear()
                    nxt = self._astar_harness(px, py, tx, ty,
                                              self.terrain_map, self.entity_map,
                                              map_w, map_h, self.temp_entity_map)
                    if nxt is False:
                        return  # A* budget exhausted, resume next round
                    if nxt is not None:
                        move_pos = Position(nxt[0], nxt[1])
                        move_dir = pos.direction_to(move_pos)
                        road_ti, _ = ct.get_road_cost()
                        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                            ct.build_road(move_pos)
                        if ct.can_move(move_dir):
                            ct.move(move_dir)
                    else:
                        # Can't reach target — abort interrupt
                        self._harv_restore_state()
                    return

        # ── Phase: FIGHT — chase and attack enemy units ──
        if self._harv_interrupt_phase == "fight":
            enemy = self._harv_check_enemies_nearby(ct)
            if enemy is None:
                # No more enemies visible — transition to heal
                self._harv_interrupt_phase = "heal"
                # Fall through to heal phase below
            else:
                ex, ey = enemy
                enemy_pos = Position(ex, ey)
                dist_sq = (px - ex) ** 2 + (py - ey) ** 2

                if dist_sq <= 2:
                    # In attack range — fire at enemy
                    if ct.can_fire(enemy_pos):
                        ct.fire(enemy_pos)
                    return
                else:
                    # Walk toward enemy
                    self._visited_tiles.clear()
                    nxt = self._astar_harness(px, py, ex, ey,
                                              self.terrain_map, self.entity_map,
                                              map_w, map_h, self.temp_entity_map)
                    if nxt is False:
                        return  # A* computing
                    if nxt is not None:
                        move_pos = Position(nxt[0], nxt[1])
                        move_dir = pos.direction_to(move_pos)
                        road_ti, _ = ct.get_road_cost()
                        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                            ct.build_road(move_pos)
                        if ct.can_move(move_dir):
                            ct.move(move_dir)
                    # If A* failed, stay in fight phase and retry next round
                    return

        # ── Phase: HEAL — heal damaged conveyors/bridges ──
        if self._harv_interrupt_phase == "heal":
            # Re-check for enemies — switch back to fight if any appear
            enemy = self._harv_check_enemies_nearby(ct)
            if enemy is not None:
                self._harv_interrupt_phase = "fight"
                return

            # Find nearest damaged friendly chain building
            damaged = self._harv_find_damaged_nearby(ct)
            if damaged is None:
                # Nothing left to heal — interrupt complete, restore harvester state
                self._harv_restore_state()
                return

            dx, dy = damaged
            damaged_pos = Position(dx, dy)
            # Update interrupt target for debug drawing
            self._harv_interrupt_target = (dx, dy)
            dist_sq = (px - dx) ** 2 + (py - dy) ** 2

            if dist_sq <= 2:
                # In heal range — heal the building
                if ct.can_heal(damaged_pos):
                    ct.heal(damaged_pos)
                return
            else:
                # Walk toward damaged building
                self._visited_tiles.clear()
                nxt = self._astar_harness(px, py, dx, dy,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt is False:
                    return  # A* computing
                if nxt is not None:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    road_ti, _ = ct.get_road_cost()
                    if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                else:
                    # Can't reach this damaged building — check for others or abort
                    self._harv_restore_state()
                return

    # ------------------------------------------------------------------
    # Main harvester entry point
    # ------------------------------------------------------------------

    def _run_harvester(self, ct: Controller):
        """Harvester state machine:
        1. Explore outward to find titanium ore (A* toward init_dir).
        2. Once ore is found, walk to a cardinal neighbor and build a harvester.
        3. Switch to conveyor-building mode to chain resources back to core.
        4. After chain is complete, loop back to step 1."""
        # --- Damage response interrupt ---
        if self._harv_interrupt_active:
            self._run_harvester_interrupt(ct)
            return

        # Scan visible conveyors/bridges for damage every turn
        damaged = self._harv_scan_damaged(ct)
        if damaged is not None:
            # Save complete harvester state before interrupting
            self._harv_save_state()
            self._harv_interrupt_active = True
            self._harv_interrupt_target = damaged
            self._harv_interrupt_phase = "navigate"
            self._harv_interrupt_rounds = 0
            self._run_harvester_interrupt(ct)
            return

        # --- Conveyor building mode ---
        if self._conveyor_mode:
            self._run_conveyor_build(ct)
            return

        # --- Barrier protection phase ---
        if self._barrier_phase:
            if self._run_barrier_phase(ct):
                return
            # Barrier phase done or failed — fall through to normal logic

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
                if ent >= ENEMY_OFFSET and ent != E_MARKER + ENEMY_OFFSET:
                    if ct.can_fire(ore_pos):
                        ct.fire(ore_pos)
                    return  # takes multiple rounds to destroy; retry next round
                # Friendly building (conveyor/bridge/etc.) blocking — skip this ore
                if ent != E_NONE and ent != E_ROAD and ent != E_BARRIER and ent != E_MARKER + ENEMY_OFFSET:
                    self.unreachable_tiles.add(self.goal)
                    self._goal_is_ore = False
                    self._recalc_goal = True
                    return
                # Enter barrier phase: plan conveyor direction, place barriers, then build harvester
                self._enter_barrier_phase(ct, ore_x, ore_y)
                self._goal_is_ore = False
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

        if self._conv_navigate_to_start(ct, pos, px, py, map_w, map_h):
            return
        if self._conv_plan_from_harvester(ct, px, py, map_w, map_h, cx, cy):
            return
        if self._conv_walk_to_waypoint(ct, pos, px, py, map_w, map_h):
            return

        # --- Early auto-merge: standing on another bot's conveyor/bridge ---
        if self._handle_auto_merge(px, py):
            return

        # --- Compute core-adjacent goal tiles ---
        goals = _get_core_adjacent_goals(cx, cy, self.terrain_map,
                                          self.entity_map, map_w, map_h,
                                          self.forbidden_tiles)

        # --- Intermediate targets for long distances ---
        int_goals, using_intermediate = self._compute_intermediate_goals(
            px, py, cx, cy, map_w, map_h, CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES)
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
        # Don't merge into a tile we're standing on
        merge_tiles.discard((px, py))
        # Don't merge into conveyors/bridges this bot built in the current chain
        merge_tiles -= self._my_chain_tiles
        merge_tiles -= self._my_bridge_tiles

        if not use_goals and not merge_tiles:
            return

        # --- Cache path, only recompute when position changes ---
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
                self._reset_conveyor_state()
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
                self._invalidate_path_cache()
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

        # --- Check if next conveyor tile is closer to enemy core → switch role ---
        if conv_dir is not None and self.role not in (ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER):
            self._ensure_enemy_core(ct)
            if self.enemy_core_pos is not None:
                ex, ey = self.enemy_core_pos
                dist_sq_enemy = (next_x - ex) ** 2 + (next_y - ey) ** 2
                dist_sq_friendly = (next_x - cx) ** 2 + (next_y - cy) ** 2
                if 4 * dist_sq_enemy < dist_sq_friendly:
                    self.role = ROLE_CONVEYOR_ATTACK
                    self._reset_conveyor_state()
                    return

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
                            self._invalidate_path_cache(clear_astar=True)
                            return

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
                self._invalidate_path_cache()
                # If at real goal (core-adjacent), chain is complete
                if len(path) == 0 and not using_intermediate:
                    self._reset_conveyor_state()
                    return
                # Merge: last remaining tile is the existing conveyor/bridge — chain complete
                if self._is_merge_chain and len(path) == 1:
                    merge_x, merge_y = path[0][0], path[0][1]
                    merge_ent = self.entity_map.get((merge_x, merge_y), E_NONE)
                    if merge_ent in (E_CONVEYOR, E_BRIDGE):
                        self._reset_conveyor_state()
                        return
                # Auto-merge: next tile already has another bot's conveyor/bridge
                if len(path) > 0 and self._is_foreign_conveyor(path[0][0], path[0][1]):
                    self._reset_conveyor_state()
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
        if self._handle_auto_merge(px, py):
            return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._invalidate_path_cache()
                return
            # At goal and already has conveyor — done
            self._reset_conveyor_state()
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]

        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h)

    # ------------------------------------------------------------------
    # Conveyor build phase methods
    # ------------------------------------------------------------------

    def _conv_navigate_to_start(self, ct, pos, px, py, map_w, map_h):
        """Navigate to optimal chain start tile. Returns True if this phase is active."""
        if self._conv_start_tile is None:
            return False
        sx, sy = self._conv_start_tile
        if px == sx and py == sy:
            self._conv_start_tile = None
            self._harvester_pos = None
            return False
        # If start tile has a friendly barrier, destroy it when adjacent
        start_ent = self.entity_map.get((sx, sy), E_NONE)
        if start_ent == E_BARRIER:
            dist_sq = (px - sx) ** 2 + (py - sy) ** 2
            if dist_sq <= 2:
                start_pos = Position(sx, sy)
                if ct.can_destroy(start_pos):
                    ct.destroy(start_pos)
                return True  # next round tile clear, can path + move
        nxt = self._astar_harness(px, py, sx, sy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return True  # A* still computing
        if nxt is None:
            # Can't reach start tile — fall back to normal conveyor from here
            self._conv_start_tile = None
            self._harvester_pos = None
            return True
        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        # Destroy friendly barrier if in the way (no rebuild — conveyor will replace)
        if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
            if ct.can_destroy(move_pos):
                ct.destroy(move_pos)
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
        return True

    def _conv_plan_from_harvester(self, ct, px, py, map_w, map_h, cx, cy):
        """Plan conveyor path from harvester position. Returns True if this phase is active."""
        if self._harvester_pos is None:
            return False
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
            int_goals, _ = self._compute_intermediate_goals(
                hx, hy, cx, cy, map_w, map_h, 10, 10)
            if int_goals:
                use_goals = int_goals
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
                return True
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
        return True

    def _conv_walk_to_waypoint(self, ct, pos, px, py, map_w, map_h):
        """Walk to bridge target waypoint. Returns True if this phase is active."""
        if self._walk_waypoint is None:
            return False
        wx, wy = self._walk_waypoint
        if px == wx and py == wy:
            self._walk_waypoint = None
            return False
        # If waypoint has a friendly barrier, destroy it so A* can reach it
        wp_ent = self.entity_map.get((wx, wy), E_NONE)
        if wp_ent == E_BARRIER:
            wp_pos = Position(wx, wy)
            dist_sq = (px - wx) ** 2 + (py - wy) ** 2
            if dist_sq <= 2:
                # Adjacent — destroy directly
                if ct.can_destroy(wp_pos):
                    ct.destroy(wp_pos)
                return True  # next round tile will be clear, A* can path
            # Not adjacent — path toward a neighbor of the waypoint
            best_adj = None
            best_d = float('inf')
            for ddx, ddy in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
                ax, ay = wx + ddx, wy + ddy
                if ax < 0 or ax >= map_w or ay < 0 or ay >= map_h:
                    continue
                t = self.terrain_map.get((ax, ay), 0)
                if t in (T_WALL,):
                    continue
                e = self.entity_map.get((ax, ay), E_NONE)
                if e in (E_BARRIER, E_HARVESTER, E_FOUNDRY) or (e >= ENEMY_OFFSET and e != E_MARKER + ENEMY_OFFSET):
                    continue
                d = (px - ax) ** 2 + (py - ay) ** 2
                if d < best_d:
                    best_d = d
                    best_adj = (ax, ay)
            if best_adj is not None:
                nxt = self._astar_harness(px, py, best_adj[0], best_adj[1],
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt and nxt is not False:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
                        if ct.can_destroy(move_pos):
                            ct.destroy(move_pos)
                    road_ti, _ = ct.get_road_cost()
                    if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            return True
        nxt = self._astar_harness(px, py, wx, wy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map,
                                  strict_goal=True)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            # Destroy friendly barrier in the way (no rebuild — conveyor will replace)
            if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
                if ct.can_destroy(move_pos):
                    ct.destroy(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        elif nxt is None:
            self._invalidate_path_cache()
            self._walk_waypoint = None
        return True

    # ------------------------------------------------------------------
    # Conveyor step execution
    # ------------------------------------------------------------------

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
                # Destroy friendly barrier in the way (no rebuild — conveyor will replace)
                if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
                    if ct.can_destroy(move_pos):
                        ct.destroy(move_pos)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            elif nxt is None:
                self._invalidate_path_cache()
            return

        ent = self.entity_map.get((step_x, step_y), E_NONE)
        # Enemy marker → treat as empty (can build over it)
        if ent == E_MARKER + ENEMY_OFFSET:
            ent = E_NONE

        # Friendly barrier — destroy to make way for conveyor (no rebuild)
        if ent == E_BARRIER:
            if ct.can_destroy(target_pos):
                ct.destroy(target_pos)
            ent = E_NONE  # treat as empty after destroy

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
                # Destroy friendly barrier in the way (no rebuild — conveyor will replace)
                if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
                    if ct.can_destroy(move_pos):
                        ct.destroy(move_pos)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            elif nxt is None:
                self._invalidate_path_cache()
            return

        ent = self.entity_map.get((bridge_x, bridge_y), E_NONE)

        # Friendly barrier on bridge tile — destroy it
        if ent == E_BARRIER:
            if ct.can_destroy(bridge_pos):
                ct.destroy(bridge_pos)
            return  # next round tile will be clear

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
        if self._is_foreign_conveyor(bridge_x, bridge_y):
            self._reset_conveyor_state()
            return

        # Build bridge
        bridge_ti, _ = ct.get_bridge_cost()
        if self._check_ti_reserve(ct, bridge_ti) and ct.can_build_bridge(bridge_pos, target_pos):
            ct.build_bridge(bridge_pos, target_pos)
            self._my_bridge_tiles.add((bridge_x, bridge_y))
            # If bridge target is an existing friendly conveyor/bridge, chain is complete
            if self._is_foreign_conveyor(target_x, target_y):
                self._reset_conveyor_state()
                return
            self._walk_waypoint = (target_x, target_y)
        else:
            # Check if resource shortage — wait for resources
            bridge_ti, bridge_ax = ct.get_bridge_cost()
            ti, ax = ct.get_global_resources()
            if ti < bridge_ti or ax < bridge_ax:
                return  # wait for resources
