# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Bot v6 — Attacker mixin: navigate to enemy core, destroy conveyors, place gunners."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, Position

from constants import (
    DIRECTIONS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    _DIRECTION_TO_DELTA,
    E_NONE, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_SPLITTER, E_BRIDGE,
    ENEMY_OFFSET,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
    ATTACKER_CORE_ARRIVAL_DIST_SQ,
)

if TYPE_CHECKING:
    from typing import Optional


class AttackerMixin:
    """Mixin for attacker role: travel to enemy core, destroy supply chains, place gunners."""

    core_pos: Optional[Position]
    known_symmetry: int
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _astar_saved: Optional[tuple]
    _intermediate_goal: Optional[tuple]
    _atk_enemy_core: Optional[tuple]
    _atk_phase: str
    _atk_travel_goal: Optional[tuple]
    _atk_target: Optional[tuple]
    _atk_destroyed: bool
    _atk_stepoff_pos: Optional[tuple]
    _atk_protected_tiles: set

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> object: ...

    def _compute_enemy_core(self, ct: Controller):
        """Derive enemy core position from known symmetry (or assume rotation)."""
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        cx, cy = self.core_pos.x, self.core_pos.y
        sym = self.known_symmetry if self.known_symmetry != 0 else SYM_ROTATION
        if sym == SYM_ROTATION:
            self._atk_enemy_core = (map_w - 1 - cx, map_h - 1 - cy)
        elif sym == SYM_VERTICAL:
            self._atk_enemy_core = (cx, map_h - 1 - cy)
        elif sym == SYM_HORIZONTAL:
            self._atk_enemy_core = (map_w - 1 - cx, cy)
        else:
            self._atk_enemy_core = (map_w - 1 - cx, map_h - 1 - cy)

    def _attacker_move_toward(self, ct: Controller, gx, gy):
        """Move toward (gx, gy) using A* with intermediate waypoints."""
        self._debug_goal = (gx, gy)
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is not None and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)

    def _find_attacker_goal(self, ct: Controller, px, py):
        """Find a passable tile just outside the 9 core tiles (core + 8 adjacent).
        Never targets the 9 core tiles (dist² <= 2 from core centre).
        Picks the closest passable tile to the core outside that zone,
        breaking ties by distance to the attacker."""
        ecx, ecy = self._atk_enemy_core
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        impass_t = _IMPASSABLE_TERRAIN
        impass_e = _IMPASSABLE_ENTITIES
        t_get = self.terrain_map.get
        e_get = self.entity_map.get

        best = None
        best_core_dist = float('inf')
        best_atk_dist = float('inf')
        for dx in range(-5, 6):
            for dy in range(-5, 6):
                core_dist = dx * dx + dy * dy
                # Skip the 9 core tiles (dist² <= 2) and tiles too far out
                if core_dist <= 2 or core_dist > 25:
                    continue
                nx, ny = ecx + dx, ecy + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                key = (nx, ny)
                if t_get(key, 0) in impass_t:
                    continue
                if e_get(key, 0) in impass_e:
                    continue
                atk_dist = (px - nx) ** 2 + (py - ny) ** 2
                if core_dist < best_core_dist or (core_dist == best_core_dist and atk_dist < best_atk_dist):
                    best_core_dist = core_dist
                    best_atk_dist = atk_dist
                    best = (nx, ny)
        return best

    def _attacker_reach_conveyor(self, ct: Controller, px, py, ecx, ecy):
        """Find and pathfind to the nearest enemy conveyor/bridge feeding the core."""
        enemy_supply_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))

        # Check if current target is still valid
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if ct.is_in_vision(Position(tx, ty)):
                if self.entity_map.get((tx, ty), 0) not in enemy_supply_codes:
                    self._atk_target = None
                    self._astar_saved = None

        # Acquire target — priority:
        #   1. Upstream & in gunner range: visible, dist²>4 from core (outside barrier ring),
        #      dist²<=13 from core (gunner can still hit core area). Sorted by dist to core
        #      descending (further upstream = more disruption).
        #   2. In gunner range: visible, dist²<=13 from core. Sorted by dist to core desc.
        #   3. In vision: any visible enemy supply. Closest to attacker.
        #   4. From memory: closest to attacker.
        if self._atk_target is None:
            in_gunner_range = []  # priority 1: outside barrier ring, inside gunner range
            in_vision = []        # priority 2: visible, outside barrier ring
            from_memory = []      # priority 3: from entity_map cache, outside barrier ring
            for (ex, ey), ecode in self.entity_map.items():
                if ecode not in enemy_supply_codes:
                    continue
                if (ex, ey) in self._atk_protected_tiles:
                    continue
                dist_to_atk = (px - ex) ** 2 + (py - ey) ** 2
                dist_to_core = (ex - ecx) ** 2 + (ey - ecy) ** 2
                # Never target conveyors in the barrier ring (dist²<=8 from core centre
                # covers the full ring around the 3x3 core: cardinal=4, knight=5, diagonal=8)
                if dist_to_core <= 8:
                    continue
                visible = ct.is_in_vision(Position(ex, ey))
                if visible and dist_to_core <= 13:
                    in_gunner_range.append((dist_to_atk, ex, ey))
                elif visible:
                    in_vision.append((dist_to_atk, ex, ey))
                else:
                    from_memory.append((dist_to_atk, ex, ey))
            for candidates in (in_gunner_range, in_vision, from_memory):
                if candidates:
                    candidates.sort()
                    _, tx, ty = candidates[0]
                    self._atk_target = (tx, ty)
                    break

        # Move toward the target
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if px == tx and py == ty:
                # Reached the conveyor — transition to attacking phase
                self._atk_phase = "attacking"
                self._astar_saved = None
            else:
                self._attacker_move_toward(ct, tx, ty)

    def _attacker_place_gunner(self, ct: Controller, ecx, ecy):
        """Place a gunner on the step-off tile facing the enemy core. Returns True if placed."""
        sx, sy = self._atk_stepoff_pos
        gunner_pos = Position(sx, sy)
        dir_to_core = gunner_pos.direction_to(Position(ecx, ecy))
        gunner_ti, _ = ct.get_gunner_cost()
        if self._check_ti_reserve(ct, gunner_ti) and ct.can_build_gunner(gunner_pos, dir_to_core):
            ct.build_gunner(gunner_pos, dir_to_core)
            return True
        return False

    def _trace_upstream_chain(self, ct: Controller, gx, gy):
        """BFS from (gx, gy) to find upstream enemy conveyors feeding into this tile."""
        enemy_conv_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
        ))
        queue = [(gx, gy)]
        visited = {(gx, gy)}
        count = 0
        while queue and count < 20:
            cx, cy = queue.pop(0)
            for dx, dy in ((0, -1), (0, 1), (1, 0), (-1, 0)):
                nx, ny = cx + dx, cy + dy
                if (nx, ny) in visited:
                    continue
                if self.entity_map.get((nx, ny), E_NONE) not in enemy_conv_codes:
                    continue
                npos = Position(nx, ny)
                if not ct.is_in_vision(npos):
                    continue
                bid = ct.get_tile_building_id(npos)
                if bid is None:
                    continue
                direction = ct.get_direction(bid)
                delta = _DIRECTION_TO_DELTA.get(direction)
                if delta is None:
                    continue
                # Check if this conveyor outputs to the tile we're examining
                out_x, out_y = nx + delta[0], ny + delta[1]
                if out_x == cx and out_y == cy:
                    visited.add((nx, ny))
                    self._atk_protected_tiles.add((nx, ny))
                    queue.append((nx, ny))
                    count += 1

    def _trace_downstream_chain(self, ct: Controller, gx, gy):
        """BFS from (gx, gy) following conveyor output directions toward the core.
        Protects downstream tiles — they're already cut off, the gunner handles them."""
        enemy_conv_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))
        queue = [(gx, gy)]
        visited = {(gx, gy)}
        count = 0
        while queue and count < 20:
            cx, cy = queue.pop(0)
            # Check what's on this tile and where it outputs
            cpos = Position(cx, cy)
            if not ct.is_in_vision(cpos):
                continue
            bid = ct.get_tile_building_id(cpos)
            if bid is None:
                continue
            direction = ct.get_direction(bid)
            delta = _DIRECTION_TO_DELTA.get(direction)
            if delta is None:
                continue
            # Follow the output direction
            nx, ny = cx + delta[0], cy + delta[1]
            if (nx, ny) in visited:
                continue
            if self.entity_map.get((nx, ny), E_NONE) not in enemy_conv_codes:
                continue
            visited.add((nx, ny))
            self._atk_protected_tiles.add((nx, ny))
            queue.append((nx, ny))
            count += 1

    def _attacker_circle_enemy_core(self, ct: Controller, px, py):
        """Circle around the enemy core to gain vision and find conveyors.
        Uses waypoints at roughly dist²=9-25 from the enemy core, rotating clockwise."""
        ecx, ecy = self._atk_enemy_core
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        offsets = [
            (4, 0), (3, 3), (0, 4), (-3, 3),
            (-4, 0), (-3, -3), (0, -4), (3, -3),
        ]

        waypoints = []
        for dx, dy in offsets:
            wx, wy = ecx + dx, ecy + dy
            if wx < 0 or wx >= map_w or wy < 0 or wy >= map_h:
                continue
            if self.terrain_map.get((wx, wy), 0) in _IMPASSABLE_TERRAIN:
                continue
            if self.entity_map.get((wx, wy), 0) in _IMPASSABLE_ENTITIES:
                continue
            waypoints.append((wx, wy))

        if not waypoints:
            self._attacker_move_toward(ct, ecx, ecy)
            return

        if self._atk_circle_idx is None:
            best_idx = 0
            best_dist = float('inf')
            for i, (wx, wy) in enumerate(waypoints):
                d = (px - wx) ** 2 + (py - wy) ** 2
                if d < best_dist:
                    best_dist = d
                    best_idx = i
            self._atk_circle_idx = best_idx

        if self._atk_circle_idx >= len(waypoints):
            self._atk_circle_idx = 0

        wx, wy = waypoints[self._atk_circle_idx]

        ct.draw_indicator_line(ct.get_position(), Position(wx, wy), 255, 128, 0)

        dist_sq = (px - wx) ** 2 + (py - wy) ** 2
        if dist_sq <= 4:
            self._atk_circle_idx = (self._atk_circle_idx + 1) % len(waypoints)
            self._astar_saved = None
            wx, wy = waypoints[self._atk_circle_idx]
        self._attacker_move_toward(ct, wx, wy)

    def _attacker_destroy_conveyor(self, ct: Controller):
        """Attack the enemy conveyor/bridge on the bot's current tile. Returns True if destroyed."""
        pos = ct.get_position()
        enemy_supply_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))
        ecode = self.entity_map.get((pos.x, pos.y), E_NONE)
        if ecode not in enemy_supply_codes:
            return True  # already gone
        if ct.can_fire(pos):
            ct.fire(pos)
        return False

    def _run_attacker(self, ct: Controller):
        """Attacker: navigate to enemy core, then destroy enemy conveyors."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        cur_round = ct.get_current_round()

        # First call: compute enemy core position
        if self._atk_enemy_core is None:
            self._compute_enemy_core(ct)

        ecx, ecy = self._atk_enemy_core

        # --- TRAVEL phase: move toward enemy core ---
        if self._atk_phase == "travel":
            dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
            if dist_sq <= ATTACKER_CORE_ARRIVAL_DIST_SQ:
                self._atk_phase = "attack"
                self._intermediate_goal = None
                self._astar_saved = None
            else:
                # Find a passable tile just outside the 9 core tiles
                if self._atk_travel_goal is None:
                    self._atk_travel_goal = self._find_attacker_goal(ct, px, py)
                if self._atk_travel_goal:
                    gx, gy = self._atk_travel_goal
                    # If bot arrived at goal, or goal turned out impassable, recompute
                    if px == gx and py == gy:
                        self._atk_travel_goal = None
                    elif (self.terrain_map.get((gx, gy), 0) in _IMPASSABLE_TERRAIN
                          or self.entity_map.get((gx, gy), 0) in _IMPASSABLE_ENTITIES):
                        self._atk_travel_goal = None
                        self._astar_saved = None
                    else:
                        self._attacker_move_toward(ct, gx, gy)
                else:
                    # No known passable tile yet — path toward core area to gain vision
                    self._attacker_move_toward(ct, ecx, ecy)
                return

        # --- REACHING CONVEYOR phase ---
        if self._atk_phase == "attack":
            self._attacker_reach_conveyor(ct, px, py, ecx, ecy)
            # No target found — circle around enemy base to gain vision
            if self._atk_target is None:
                self._attacker_circle_enemy_core(ct, px, py)
            else:
                # Found a target, reset circling state
                self._atk_circle_idx = None
            return

        # --- ATTACKING phase: destroy the enemy conveyor/bridge
        if self._atk_phase == "attacking":
            tx, ty = self._atk_target
            enemy_supply_codes = frozenset((
                E_CONVEYOR + ENEMY_OFFSET,
                E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
                E_SPLITTER + ENEMY_OFFSET,
                E_BRIDGE + ENEMY_OFFSET,
            ))
            on_target = (px == tx and py == ty)
            conveyor_here = self.entity_map.get((tx, ty), E_NONE) in enemy_supply_codes

            if not on_target and self._atk_destroyed:
                # We destroyed it and already stepped off — place gunner
                self._atk_phase = "placing_gunner"
                return

            if not on_target and not self._atk_destroyed:
                # Got displaced without destroying — relocate to a new conveyor
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._atk_destroyed = False
                return

            # We're on the target tile
            if not conveyor_here and not self._atk_destroyed:
                # Conveyor vanished but we didn't destroy it — relocate
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                return

            if not conveyor_here and self._atk_destroyed:
                # We destroyed it, now step off so we can place gunner
                self._atk_stepoff_pos = (px, py)  # store destroyed conveyor tile
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        self._atk_phase = "placing_gunner"
                        return
                return  # can't move yet, retry next round

            # Conveyor still here — destroy it
            self._attacker_destroy_conveyor(ct)
            self._atk_destroyed = True
            return

        # --- PLACING GUNNER phase ---
        if self._atk_phase == "placing_gunner":
            if self._attacker_place_gunner(ct, ecx, ecy):
                self._trace_upstream_chain(ct, *self._atk_stepoff_pos)
                self._trace_downstream_chain(ct, *self._atk_stepoff_pos)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
            # Otherwise wait — retry next round
