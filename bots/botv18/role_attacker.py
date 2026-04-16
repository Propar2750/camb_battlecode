# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Bot v11 — Attacker mixin: navigate to enemy core, destroy conveyors, place gunners."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import (
    DIRECTIONS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    _DIRECTION_TO_DELTA,
    E_NONE, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_SPLITTER, E_BRIDGE,
    ENEMY_OFFSET,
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
    enemy_core_pos: Optional[tuple]
    _atk_phase: str
    _atk_travel_goal: Optional[tuple]
    _atk_target: Optional[tuple]
    _atk_destroyed: bool
    _atk_stepoff_pos: Optional[tuple]
    _atk_protected_tiles: set

    def _attacker_move_toward(self, ct: Controller, gx, gy):
        """Move toward (gx, gy) using A* with intermediate waypoints."""
        self._debug_goal = (gx, gy)
        pos = ct.get_position()
        px, py = pos.x, pos.y
        rnd = ct.get_current_round()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            #print(f"ATK [R{rnd}] move_toward ({gx},{gy}): A* budget exhausted, waiting", file=sys.stderr)
            return
        if nxt is None:
            #print(f"ATK [R{rnd}] move_toward ({gx},{gy}): A* returned None (unreachable)", file=sys.stderr)
            return
        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        road_ti, _ = ct.get_road_cost()
        reserve_ok = self._check_ti_reserve(ct, road_ti)
        can_road = ct.can_build_road(move_pos)
        if reserve_ok and can_road:
            ct.build_road(move_pos)
        elif not reserve_ok:
            pass
            #ti, _ = ct.get_global_resources()
            #print(f"ATK [R{rnd}] move_toward: Ti reserve BLOCKED road (ti={ti}, road_cost={road_ti})", file=sys.stderr)
        if ct.can_move(move_dir):
            ct.move(move_dir)
        else:
            pass
            #print(f"ATK [R{rnd}] move_toward: can_move({move_dir}) FAILED at ({px},{py})->({nxt[0]},{nxt[1]})", file=sys.stderr)

    _HEALABLE_BUILDING_ETYPES = frozenset((
        EntityType.GUNNER, EntityType.SENTINEL, EntityType.LAUNCHER,
    ))

    def _attacker_heal_nearby(self, ct: Controller):
        """Heal the most damaged friendly bot, gunner, sentinel, or launcher in action range.
        Called when circling with no conveyor targets left."""
        my_team = ct.get_team()
        best_pos = None
        best_missing = 0

        # Check friendly builder bots
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                continue
            hp = ct.get_hp(uid)
            max_hp = ct.get_max_hp(uid)
            if hp >= max_hp:
                continue
            missing = max_hp - hp
            if missing > best_missing:
                best_missing = missing
                best_pos = ct.get_position(uid)

        # Check friendly gunners, sentinels, launchers
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            if ct.get_entity_type(bid) not in self._HEALABLE_BUILDING_ETYPES:
                continue
            hp = ct.get_hp(bid)
            max_hp = ct.get_max_hp(bid)
            if hp >= max_hp:
                continue
            missing = max_hp - hp
            if missing > best_missing:
                best_missing = missing
                best_pos = ct.get_position(bid)

        if best_pos is not None and ct.can_heal(best_pos):
            ct.heal(best_pos)

    def _find_attacker_goal(self, ct: Controller, px, py):
        """Find a passable tile just outside the 9 core tiles (core + 8 adjacent).
        Never targets the 9 core tiles (dist² <= 2 from core centre).
        Picks the closest passable tile to the core outside that zone,
        breaking ties by distance to the attacker."""
        ecx, ecy = self.enemy_core_pos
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
        #print(f"ATK _find_attacker_goal from ({px},{py}) enemy_core=({ecx},{ecy}) -> {best} (core_dist²={best_core_dist})", file=sys.stderr)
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
                # Never target conveyors too far from core — outer attacker handles those
                if dist_to_core > 25:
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
                    self._atk_target_blocked_count = 0
                    break

        # Move toward the target
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if px == tx and py == ty:
                # Reached the conveyor — transition to attacking phase
                self._atk_phase = "attacking"
                self._astar_saved = None
                self._atk_target_blocked_count = 0
            else:
                # Check if a bot is sitting on our target tile
                te = self.temp_entity_map.get((tx, ty), 0)
                if te != 0:
                    self._atk_target_blocked_count += 1
                    if self._atk_target_blocked_count >= 5:
                        # Bot won't move — skip this target permanently
                        self._atk_protected_tiles.add((tx, ty))
                        self._atk_target = None
                        self._astar_saved = None
                        self._atk_target_blocked_count = 0
                        return
                    return  # wait for it to move
                else:
                    self._atk_target_blocked_count = 0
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
            etype = ct.get_entity_type(bid)
            if etype == EntityType.BRIDGE:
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
        ecx, ecy = self.enemy_core_pos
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
        # Stay on spawn tile for 1 round so followers can identify us
        if self._atk_wait_turn:
            self._atk_wait_turn = False
            return

        pos = ct.get_position()
        px, py = pos.x, pos.y
        rnd = ct.get_current_round()

        # First call: compute enemy core position
        if self.enemy_core_pos is None:
            #print(f"ATK [R{rnd}] enemy_core unknown, known_symmetry={self.known_symmetry}", file=sys.stderr)
            self._ensure_enemy_core(ct)
        if self.enemy_core_pos is None:
            #print(f"ATK [R{rnd}] STILL no enemy_core (symmetry={self.known_symmetry}) — idle", file=sys.stderr)
            return

        ecx, ecy = self.enemy_core_pos
        #print(f"ATK [R{rnd}] pos=({px},{py}) phase={self._atk_phase} enemy_core=({ecx},{ecy})", file=sys.stderr)

        # --- TRAVEL phase: move toward enemy core ---
        if self._atk_phase == "travel":
            dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
            if dist_sq <= ATTACKER_CORE_ARRIVAL_DIST_SQ:
                #print(f"ATK [R{rnd}] ARRIVED near enemy core (dist²={dist_sq}) -> phase=attack", file=sys.stderr)
                self._atk_phase = "attack"
                self._intermediate_goal = None
                self._astar_saved = None
            else:
                # Find a passable tile just outside the 9 core tiles
                if self._atk_travel_goal is None:
                    self._atk_travel_goal = self._find_attacker_goal(ct, px, py)
                    #print(f"ATK [R{rnd}] computed travel_goal={self._atk_travel_goal}", file=sys.stderr)
                if self._atk_travel_goal:
                    gx, gy = self._atk_travel_goal
                    # If bot arrived at goal, or goal turned out impassable, recompute
                    if px == gx and py == gy:
                        #print(f"ATK [R{rnd}] ON travel_goal ({gx},{gy}), clearing for recompute", file=sys.stderr)
                        self._atk_travel_goal = None
                    elif (self.terrain_map.get((gx, gy), 0) in _IMPASSABLE_TERRAIN
                          or self.entity_map.get((gx, gy), 0) in _IMPASSABLE_ENTITIES):
                        #print(f"ATK [R{rnd}] travel_goal ({gx},{gy}) became impassable (t={self.terrain_map.get((gx,gy),0)} e={self.entity_map.get((gx,gy),0)}), clearing", file=sys.stderr)
                        self._atk_travel_goal = None
                        self._astar_saved = None
                    else:
                        # Pause 2 turns every 5 steps so followers can catch up
                        cycle = self._atk_travel_steps % 7  # 5 move + 2 wait
                        if cycle >= 5:
                            self._atk_travel_steps += 1
                            #print(f"ATK [R{rnd}] waiting for followers (step {self._atk_travel_steps})", file=sys.stderr)
                        else:
                            #print(f"ATK [R{rnd}] traveling to ({gx},{gy}), dist²={dist_sq}", file=sys.stderr)
                            self._attacker_move_toward(ct, gx, gy)
                            self._atk_travel_steps += 1
                else:
                    # No known passable tile yet — path toward core area to gain vision
                    #print(f"ATK [R{rnd}] no travel_goal, moving directly toward enemy core ({ecx},{ecy})", file=sys.stderr)
                    self._attacker_move_toward(ct, ecx, ecy)
                return

        # --- REACHING CONVEYOR phase ---
        if self._atk_phase == "attack":
            self._attacker_reach_conveyor(ct, px, py, ecx, ecy)
            # No target found — circle around enemy base, heal friendlies
            if self._atk_target is None:
                self._attacker_heal_nearby(ct)
                self._attacker_circle_enemy_core(ct, px, py)
            else:
                #print(f"ATK [R{rnd}] conveyor target=({self._atk_target[0]},{self._atk_target[1]})", file=sys.stderr)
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
            #print(f"ATK [R{rnd}] attacking target=({tx},{ty}) on_target={on_target} conv_here={conveyor_here} destroyed={self._atk_destroyed}", file=sys.stderr)

            if not on_target and self._atk_destroyed:
                # We destroyed it and already stepped off — place gunner
                #print(f"ATK [R{rnd}] destroyed & stepped off -> phase=placing_gunner", file=sys.stderr)
                self._atk_phase = "placing_gunner"
                return

            if not on_target and not self._atk_destroyed:
                # Got displaced without destroying — relocate to a new conveyor
                #print(f"ATK [R{rnd}] displaced from target -> phase=attack (relocate)", file=sys.stderr)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._atk_destroyed = False
                return

            # We're on the target tile
            if not conveyor_here and not self._atk_destroyed:
                # Conveyor vanished but we didn't destroy it — relocate
                #print(f"ATK [R{rnd}] conveyor vanished at ({tx},{ty}) -> phase=attack", file=sys.stderr)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                return

            if not conveyor_here and self._atk_destroyed:
                # We destroyed it — wait until we can afford gunner before stepping off
                gunner_ti, _ = ct.get_gunner_cost()
                ti, _ = ct.get_global_resources()
                if ct.get_action_cooldown() != 0 or ti < gunner_ti:
                    return  # wait until ready
                self._atk_stepoff_pos = (px, py)  # store destroyed conveyor tile
                dir_to_core = Position(px, py).direction_to(Position(ecx, ecy))
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        # Try to build gunner same turn (move ≠ action cooldown)
                        gunner_pos = Position(px, py)
                        if ct.can_build_gunner(gunner_pos, dir_to_core):
                            ct.build_gunner(gunner_pos, dir_to_core)
                            self._trace_upstream_chain(ct, px, py)
                            self._trace_downstream_chain(ct, px, py)
                            self._atk_phase = "attack"
                            self._atk_target = None
                            self._astar_saved = None
                            self._atk_destroyed = False
                            self._atk_stepoff_pos = None
                        else:
                            # Couldn't build same turn — _execute_build handles next round
                            self._atk_phase = "placing_gunner"
                        return
                return  # can't move yet, retry next round

            # Conveyor still here — destroy it
            #print(f"ATK [R{rnd}] firing at conveyor ({tx},{ty})", file=sys.stderr)
            self._attacker_destroy_conveyor(ct)
            self._atk_destroyed = True
            return

        # --- PLACING GUNNER phase ---
        if self._atk_phase == "placing_gunner":
            sx, sy = self._atk_stepoff_pos
            dir_to_core = Position(sx, sy).direction_to(Position(ecx, ecy))
            result = self._execute_build(ct, "gunner", sx, sy, build_dir=dir_to_core)
            if result is True:
                self._trace_upstream_chain(ct, sx, sy)
                self._trace_downstream_chain(ct, sx, sy)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
            elif result is None:
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
            return
