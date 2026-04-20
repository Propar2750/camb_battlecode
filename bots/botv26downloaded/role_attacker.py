# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Bot v18 — Attacker (leader) mixin: break enemy supply chains near their core.

The attacker is the "leader" of the attack squad. Spawned after MAX_ATTACK_AMBUSH
+ MAX_ATTACK_SUPPORT + MAX_ATTACK_OUTER followers are already spawned, it travels
to the enemy core, then systematically destroys enemy conveyors within
gunner-strike range (dist²<=13 from enemy core, but outside the dist²<=8
barrier ring that the core's immediate perimeter conveyors occupy), replacing
each destroyed tile with a friendly gunner facing the enemy core.

Phase machine (self._atk_phase):
    "travel"        — move toward enemy core using A* with target_is_e_core=True
                      (so the harness picks a staging tile in the dist²∈(2,25]
                      band around enemy_core_pos). Pauses 2 turns every 5 steps
                      so followers keep up. Transitions to "attack" at
                      ATTACKER_CORE_ARRIVAL_DIST_SQ (16).
    "attack"        — scan entity_map for enemy conveyors feeding the core,
                      filter to upstream-useful targets (priorities: in gunner
                      range & outside barrier ring → in vision → from memory),
                      pathfind to one. On target reached, transition to
                      "attacking". When no target exists, circle the enemy base
                      via _attacker_circle_enemy_core and heal nearby friendlies.
    "attacking"     — standing on target, fire until destroyed. Once destroyed
                      AND can afford a gunner, step off and place a gunner
                      facing the enemy core. On relocation/displacement bug
                      handling: if displaced without destroying, go back to
                      "attack"; if conveyor vanished but we didn't destroy,
                      re-target.
    "placing_gunner" — if the step-off-and-build couldn't happen in one turn,
                       this phase uses _execute_build to retry. After placement,
                       trace upstream/downstream chains to protect them from
                       being re-targeted.

Public API (AttackerMixin):
    _run_attacker(ct)                — main entry from main.run() for ROLE_ATTACKER.

Helpers:
    _attacker_move_toward(ct, gx, gy, target_is_e_core=False)
                                     — A* walk + road building + debug line.
    _attacker_heal_nearby(ct)        — heal most-damaged friendly bot/gunner/
                                       sentinel/launcher in range (used while
                                       circling with no conveyor target).
    _attacker_reach_conveyor(ct, ...)— target acquisition and pathfinding.
                                       Tracks _atk_target_blocked_count — if a
                                       temp entity sits on the target 5 turns,
                                       permanently skip it.
    _attacker_place_gunner(ct, ...)  — build gunner on _atk_stepoff_pos facing
                                       enemy core.
    _trace_upstream_chain(ct, gx, gy)/_trace_downstream_chain(...)
                                     — BFS from destroyed tile following enemy
                                       conveyor output directions; adds all
                                       reached tiles to _atk_protected_tiles so
                                       we don't re-attack what's already cut off.
    _attacker_circle_enemy_core(ct,...)
                                     — rotate through 8 waypoints at dist~4-5
                                       to gain vision.
    _attacker_destroy_conveyor(ct)   — fire at the enemy supply on own tile.

State on self:
    _atk_wait_turn (skip first round for follower identification), _atk_phase,
    _atk_travel_goal, _atk_target, _atk_destroyed (set True once we've fired on
    the targeted conveyor and it's gone), _atk_stepoff_pos (destroyed tile where
    the gunner goes), _atk_protected_tiles (never re-target these), _atk_circle_idx,
    _atk_target_blocked_count, _atk_travel_steps.

Interactions:
    - Used by attack followers (role_attack_follower.py) as "the leader":
      followers track this bot by unit ID, walk behind it, heal it, and place
      barriers/launchers to support its attacks.
    - Outer attackers (role_outer_attacker.py) mirror the phase machine but
      target conveyors further out (dist²>36).
    - Random attackers (role_random_attack.py) share _ra_pick_sentinel_dir_validated
      and other helpers.
    - Calls SharedBotMixin._ensure_enemy_core, _execute_build, _check_ti_reserve.
"""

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
    """Mixin for attacker (leader) role: travel to enemy core, destroy supply chains, place gunners.

    Phase machine: _atk_phase ∈ {"travel","attack","attacking","placing_gunner"}.
    State: _atk_wait_turn, _atk_travel_goal, _atk_target, _atk_destroyed,
        _atk_stepoff_pos, _atk_protected_tiles, _atk_circle_idx,
        _atk_target_blocked_count, _atk_travel_steps.
    """

    core_pos: Optional[Position]
    known_symmetry: int
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _astar_saved: Optional[tuple]
    _intermediate_goal: Optional[tuple]
    enemy_core_pos: Optional[tuple]
    _atk_phase: str
    _atk_target: Optional[tuple]
    _atk_destroyed: bool
    _atk_stepoff_pos: Optional[tuple]
    _atk_protected_tiles: set

    def _attacker_move_toward(self, ct: Controller, gx, gy, target_is_e_core=False):
        """Move toward (gx, gy) using A* with intermediate waypoints. When
        target_is_e_core=True, the harness picks the staging tile from the
        dist² ∈ (2, 25] band around enemy_core_pos and (gx, gy) is ignored."""
        self._debug_goal = (gx, gy)
        self.walk_toward(ct, gx, gy, target_is_e_core=target_is_e_core)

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
                    self._visited_tiles.clear()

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
                    print(f"[AT r{ct.get_current_round()} ({px},{py})] new conveyor target, tx={tx}, ty={ty}")
                    break

        # Move toward the target
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if px == tx and py == ty:
                # Reached the conveyor — transition to attacking phase
                self._atk_phase = "attacking"
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_target_blocked_count = 0
                print(f"[AT r{ct.get_current_round()} ({px},{py})] phase=attacking, target=({tx},{ty})")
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
                        self._visited_tiles.clear()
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
            self._visited_tiles.clear()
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
        fired = ct.can_fire(pos)
        if fired:
            ct.fire(pos)
            print(f"[AT r{ct.get_current_round()} ({pos.x},{pos.y})] fire, target=({pos.x},{pos.y})")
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

        if not getattr(self, "_atk_logged_init", False):
            print(f"[AT r{rnd} ({px},{py})] init, phase={self._atk_phase}, enemy_core=({ecx},{ecy})")
            self._atk_logged_init = True

        # --- TRAVEL phase: move toward enemy core ---
        if self._atk_phase == "travel":
            dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
            if dist_sq <= ATTACKER_CORE_ARRIVAL_DIST_SQ:
                self._atk_phase = "attack"
                self._intermediate_goal = None
                self._astar_saved = None
                self._visited_tiles.clear()
                print(f"[AT r{rnd} ({px},{py})] phase=attack, from=travel, dist_sq={dist_sq}")
            else:
                # Pause 2 turns every 5 steps so followers can catch up
                cycle = self._atk_travel_steps % 7  # 5 move + 2 wait
                if cycle < 5:
                    self._attacker_move_toward(ct, 0, 0, target_is_e_core=True)
                self._atk_travel_steps += 1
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
                print(f"[AT r{rnd} ({px},{py})] phase=placing_gunner, from=attacking, stepoff=({tx},{ty})")
                return

            if not on_target and not self._atk_destroyed:
                # Got displaced without destroying — relocate to a new conveyor
                #print(f"ATK [R{rnd}] displaced from target -> phase=attack (relocate)", file=sys.stderr)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_destroyed = False
                print(f"[AT r{rnd} ({px},{py})] phase=attack, reason=displaced")
                return

            # We're on the target tile
            if not conveyor_here and not self._atk_destroyed:
                # Conveyor vanished but we didn't destroy it — relocate
                #print(f"ATK [R{rnd}] conveyor vanished at ({tx},{ty}) -> phase=attack", file=sys.stderr)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                print(f"[AT r{rnd} ({px},{py})] phase=attack, reason=conveyor_vanished, target=({tx},{ty})")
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
                            print(f"[AT r{rnd} ({px},{py})] build gunner=True, at=({gunner_pos.x},{gunner_pos.y}), dir={dir_to_core}")
                            self._trace_upstream_chain(ct, px, py)
                            self._trace_downstream_chain(ct, px, py)
                            self._atk_phase = "attack"
                            self._atk_target = None
                            self._astar_saved = None
                            self._visited_tiles.clear()
                            self._atk_destroyed = False
                            self._atk_stepoff_pos = None
                            print(f"[AT r{rnd} ({px},{py})] phase=attack, from=attacking, reason=gunner_placed")
                        else:
                            # Couldn't build same turn — _execute_build handles next round
                            self._atk_phase = "placing_gunner"
                            print(f"[AT r{rnd} ({px},{py})] phase=placing_gunner, reason=cannot_build_same_turn")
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
                print(f"[AT r{rnd} ({px},{py})] build gunner=True, at=({sx},{sy}), dir={dir_to_core}")
                self._trace_upstream_chain(ct, sx, sy)
                self._trace_downstream_chain(ct, sx, sy)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
                print(f"[AT r{rnd} ({px},{py})] phase=attack, from=placing_gunner, reason=build_ok")
            elif result is None:
                print(f"[AT r{rnd} ({px},{py})] build gunner=None, at=({sx},{sy}), dir={dir_to_core}")
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
                print(f"[AT r{rnd} ({px},{py})] phase=attack, from=placing_gunner, reason=build_failed")
            return
