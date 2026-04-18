# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Scout mixin: determine map symmetry and report back via bulletin.

Map symmetry (rotation / vertical reflection / horizontal reflection) is needed
by attackers, random attackers, ore blockers, and conveyor attackers to locate
the enemy core. The scout's one job is to figure out which of the three symmetry
types this map uses, then overwrite the bulletin marker with a scout-report
(role bits=0, symmetry bits set) so the rest of the team learns it.

Algorithm (no "visit 3 candidates" exhaustive search — cheaper):
    1. Assume SYM_ROTATION. Head toward predicted enemy core.
    2. Each round, cross-check every visible terrain tile against its
       mirrored counterpart. If our tile=wall but mirror=non-wall (or vice
       versa), or ore/empty mismatch → current symmetry is wrong.
    3. On mismatch, remove from _scout_sym_attempts and switch to the next
       candidate (vertical then horizontal).
    4. Once 2 of 3 are eliminated → the remaining one is confirmed by elimination.
    5. If an enemy core is spotted along the way → symmetry is directly
       confirmed from the core-pair geometry (no elimination needed).
    6. Once confirmed (_scout_found_symmetry), return to bulletin-adjacent tile
       and place a marker with `value = symmetry << 4` (role bits=0 signals a
       scout report, not a role assignment).
    7. After reporting, the scout converts itself to ROLE_HARVESTER_AX and
       continues from there.

Public API (ScoutMixin):
    _run_scout(ct) — main dispatch from main.run() for ROLE_SCOUT.

Internal helpers:
    _scout_mirror(x,y,sym,w,h)             — mirror a coord under a symmetry.
    _scout_compute_enemy_core(ct)          — predict enemy core from current
                                              assumption.
    _scout_validate_symmetry(ct)           — cross-check visible terrain.
    _scout_invalidate(ct)                  — remove current sym, move to next.
    _scout_scan_for_enemy_core(ct)         — direct detection from vision.
    _scout_find_travel_goal(ct,px,py)      — passable tile just outside 3x3
                                              core (core_dist² in (2,25]).
    _scout_move_toward(ct,pos,gx,gy,w,h)   — A* walk with road building.
    _scout_return_and_report(ct,pos,w,h)   — navigate back + overwrite marker.
    _scout_pick_return_goal(pos,w,h)       — passable tile adjacent to bulletin.
    _scout_draw_debug(ct)                  — visualize assumption + goal.

State on self:
    _scout_assumed_sym        — current symmetry guess (starts at SYM_ROTATION).
    _scout_sym_attempts       — remaining [SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL].
    _scout_enemy_core         — (x,y) predicted enemy core.
    _scout_travel_goal        — (x,y) passable tile near enemy core.
    _scout_found_symmetry     — confirmed symmetry (set → transition to return phase).
    _scout_reported           — True after marker placed (→ convert to HARVESTER_AX).
    _scout_return_goal        — (x,y) passable tile adjacent to bulletin.

Interactions:
    - The core reads the bulletin in _run_core and sets self._known_symmetry
      + self._bulletin_has_symmetry once the scout has reported.
    - Other bots pick up symmetry via _refresh_symmetry in main._run_bot.
"""

from __future__ import annotations

import sys
import random
from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import (
    DIRECTIONS,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
    T_WALL, T_EMPTY, T_ORE_TI, T_ORE_AX, T_UNKNOWN,
    E_NONE, E_MARKER, ENEMY_OFFSET, E_CORE,
    ROLE_HARVESTER_AX,
    _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
)
if TYPE_CHECKING:
    from typing import Optional


class ScoutMixin:
    """Mixin for scout role: find symmetry via terrain validation, report via marker.

    State: _scout_assumed_sym, _scout_sym_attempts, _scout_enemy_core,
        _scout_travel_goal, _scout_found_symmetry, _scout_reported,
        _scout_return_goal.
    """

    core_pos: Optional[Position]
    my_team: int
    bulletin_tile: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _scout_found_symmetry: Optional[int]
    _scout_reported: bool
    _intermediate_goal: Optional[tuple]
    _astar_saved: Optional[tuple]

    # ------------------------------------------------------------------ #
    # Symmetry helpers
    # ------------------------------------------------------------------ #

    def _scout_mirror(self, x, y, sym, w, h):
        if sym == SYM_ROTATION:
            return (w - 1 - x, h - 1 - y)
        elif sym == SYM_VERTICAL:
            return (x, h - 1 - y)
        elif sym == SYM_HORIZONTAL:
            return (w - 1 - x, y)
        return (x, y)

    def _scout_compute_enemy_core(self, ct):
        cx, cy = self.core_pos.x, self.core_pos.y
        w, h = ct.get_map_width(), ct.get_map_height()
        self._scout_enemy_core = self._scout_mirror(cx, cy, self._scout_assumed_sym, w, h)

    # ------------------------------------------------------------------ #
    # Symmetry validation (same logic as ore blocker)
    # ------------------------------------------------------------------ #

    def _scout_validate_symmetry(self, ct):
        """Cross-check visible terrain against mirrored positions.
        Returns True if symmetry was invalidated."""
        if self._scout_found_symmetry is not None:
            return False

        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._scout_assumed_sym

        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            mx, my = self._scout_mirror(tx, ty, sym, w, h)
            mirror_terrain = self.terrain_map.get((mx, my), 0)
            if mirror_terrain == 0:
                continue
            our_terrain = self.terrain_map.get((tx, ty), 0)
            if our_terrain == 0:
                continue

            mismatch = False
            if our_terrain == T_WALL and mirror_terrain != T_WALL:
                mismatch = True
            elif mirror_terrain == T_WALL and our_terrain != T_WALL:
                mismatch = True
            elif our_terrain in (T_ORE_TI, T_ORE_AX) and mirror_terrain == T_EMPTY:
                mismatch = True
            elif mirror_terrain in (T_ORE_TI, T_ORE_AX) and our_terrain == T_EMPTY:
                mismatch = True

            if mismatch:
                self._scout_invalidate(ct)
                return True

        return False

    def _scout_invalidate(self, ct):
        """Current symmetry wrong. Remove from attempts, try next."""
        old = self._scout_assumed_sym
        if old in self._scout_sym_attempts:
            self._scout_sym_attempts.remove(old)

        if not self._scout_sym_attempts:
            # Shouldn't happen on valid maps — keep last
            print(f"SCOUT: all symmetries exhausted", file=sys.stderr)
            return

        self._scout_assumed_sym = self._scout_sym_attempts[0]
        print(f"SCOUT: sym {old} invalidated -> trying sym={self._scout_assumed_sym}", file=sys.stderr)

        # Two eliminated → last one confirmed
        if len(self._scout_sym_attempts) == 1:
            self._scout_found_symmetry = self._scout_assumed_sym
            print(f"SCOUT: sym={self._scout_assumed_sym} confirmed by elimination", file=sys.stderr)

        # Recompute enemy core and reset navigation
        self._scout_compute_enemy_core(ct)
        self._scout_travel_goal = None
        self._astar_saved = None
        self._intermediate_goal = None

    # ------------------------------------------------------------------ #
    # Enemy core scanning
    # ------------------------------------------------------------------ #

    def _scout_scan_for_enemy_core(self, ct):
        """Scan vision for enemy core. If found, determine symmetry from position."""
        cx, cy = self.core_pos.x, self.core_pos.y
        w, h = ct.get_map_width(), ct.get_map_height()
        for bid in ct.get_nearby_buildings():
            if ct.get_entity_type(bid) == EntityType.CORE and ct.get_team(bid) != self.my_team:
                epos = ct.get_position(bid)
                ex, ey = epos.x, epos.y
                if ex == w - 1 - cx and ey == h - 1 - cy:
                    self._scout_found_symmetry = SYM_ROTATION
                elif ex == cx and ey == h - 1 - cy:
                    self._scout_found_symmetry = SYM_VERTICAL
                elif ex == w - 1 - cx and ey == cy:
                    self._scout_found_symmetry = SYM_HORIZONTAL
                else:
                    # Unexpected position — pick closest match
                    self._scout_found_symmetry = SYM_ROTATION
                print(f"SCOUT: enemy core at ({ex},{ey}), sym={self._scout_found_symmetry}", file=sys.stderr)
                return True
        return False

    # ------------------------------------------------------------------ #
    # Travel goal (same as attacker/ore_blocker — avoid 3x3 core)
    # ------------------------------------------------------------------ #

    def _scout_find_travel_goal(self, ct, px, py):
        """Find passable tile just outside the 3x3 enemy core tiles."""
        ecx, ecy = self._scout_enemy_core
        w, h = ct.get_map_width(), ct.get_map_height()
        best = None
        best_core_dist = float('inf')
        best_bot_dist = float('inf')
        for dx in range(-5, 6):
            for dy in range(-5, 6):
                core_dist = dx * dx + dy * dy
                if core_dist <= 2 or core_dist > 25:
                    continue
                nx, ny = ecx + dx, ecy + dy
                if nx < 0 or nx >= w or ny < 0 or ny >= h:
                    continue
                if self.terrain_map.get((nx, ny), 0) in _IMPASSABLE_TERRAIN:
                    continue
                if self.entity_map.get((nx, ny), 0) in _IMPASSABLE_ENTITIES:
                    continue
                bot_dist = (px - nx) ** 2 + (py - ny) ** 2
                if (core_dist < best_core_dist or
                        (core_dist == best_core_dist and bot_dist < best_bot_dist)):
                    best_core_dist = core_dist
                    best_bot_dist = bot_dist
                    best = (nx, ny)
        return best

    # ------------------------------------------------------------------ #
    # Movement
    # ------------------------------------------------------------------ #

    def _scout_move_toward(self, ct, pos, gx, gy, map_w, map_h):
        """Move toward (gx, gy) using A*."""
        self._debug_goal = (gx, gy)
        px, py = pos.x, pos.y

        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* budget exhausted, wait
        if nxt is not None:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        else:
            # A* truly failed — random walk to get unstuck
            dirs = list(DIRECTIONS)
            random.shuffle(dirs)
            for d in dirs:
                move_pos = pos.add(d)
                if self.entity_map.get((move_pos.x, move_pos.y), 0) == E_MARKER:
                    continue
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._intermediate_goal = None
                    break

    # ------------------------------------------------------------------ #
    # Return and report
    # ------------------------------------------------------------------ #

    def _scout_return_and_report(self, ct, pos, map_w, map_h):
        """Navigate back to core and overwrite bulletin marker with symmetry."""
        marker_value = self._scout_found_symmetry << 4  # role bits = 0 (scout report)

        dist_to_bulletin = (pos.x - self.bulletin_tile.x) ** 2 + (pos.y - self.bulletin_tile.y) ** 2
        if dist_to_bulletin <= 2:
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, marker_value)
                self._scout_reported = True
                return

        if self._scout_return_goal is None:
            self._scout_return_goal = self._scout_pick_return_goal(pos, map_w, map_h)
            if self._scout_return_goal is None:
                return

        goal_x, goal_y = self._scout_return_goal

        goal_pos = Position(goal_x, goal_y)
        if ct.is_in_vision(goal_pos):
            blocked = (self.entity_map.get((goal_x, goal_y), 0) in _IMPASSABLE_ENTITIES
                       or self.temp_entity_map.get((goal_x, goal_y), 0) != 0)
            if blocked:
                self._scout_return_goal = self._scout_pick_return_goal(pos, map_w, map_h)
                # Goal changed — drop saved A* state (keyed only on start pos) and
                # any intermediate aimed at the previous goal.
                self._astar_saved = None
                self._intermediate_goal = None
                if self._scout_return_goal is None:
                    return
                goal_x, goal_y = self._scout_return_goal

        self._scout_move_toward(ct, pos, goal_x, goal_y, map_w, map_h)

    def _scout_pick_return_goal(self, pos, map_w, map_h):
        """Pick a passable tile adjacent to bulletin, closest to scout."""
        bx, by = self.bulletin_tile.x, self.bulletin_tile.y
        candidates = []
        for d in DIRECTIONS:
            dx, dy = d.delta()
            nx, ny = bx + dx, by + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if self.terrain_map.get((nx, ny), 0) in _IMPASSABLE_TERRAIN:
                continue
            if self.entity_map.get((nx, ny), 0) in _IMPASSABLE_ENTITIES:
                continue
            # The scout itself is in temp_entity_map at its own position — don't
            # exclude a valid tile just because we're standing on it.
            if (nx, ny) != (pos.x, pos.y) and self.temp_entity_map.get((nx, ny), 0) != 0:
                continue
            dist = (pos.x - nx) ** 2 + (pos.y - ny) ** 2
            candidates.append((dist, nx, ny))
        if not candidates:
            return None
        candidates.sort()
        return (candidates[0][1], candidates[0][2])

    # ------------------------------------------------------------------ #
    # Debug drawing
    # ------------------------------------------------------------------ #

    def _scout_draw_debug(self, ct):
        pos = ct.get_position()
        # Magenta dot on predicted enemy core
        if self._scout_enemy_core is not None:
            ecx, ecy = self._scout_enemy_core
            ct.draw_indicator_dot(Position(ecx, ecy), 255, 0, 255)
            ct.draw_indicator_line(pos, Position(ecx, ecy), 255, 255, 255)
        # Green dot on travel goal
        if self._scout_travel_goal is not None:
            gx, gy = self._scout_travel_goal
            ct.draw_indicator_dot(Position(gx, gy), 0, 255, 0)
        # Cyan line to return goal when heading back
        if self._scout_found_symmetry is not None and self._scout_return_goal is not None:
            rx, ry = self._scout_return_goal
            ct.draw_indicator_line(pos, Position(rx, ry), 0, 255, 255)

    # ------------------------------------------------------------------ #
    # Main run method
    # ------------------------------------------------------------------ #

    def _run_scout(self, ct: Controller):
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Already reported → become harvester_ax ---
        if self._scout_reported:
            self.role = ROLE_HARVESTER_AX
            self._run_harvester_ax(ct)
            return

        # --- First-run init ---
        if self._scout_enemy_core is None:
            self._scout_compute_enemy_core(ct)
            print(f"SCOUT: init sym={self._scout_assumed_sym} "
                  f"enemy_core={self._scout_enemy_core}", file=sys.stderr)

        # --- Every round: scan for enemy core, validate symmetry ---
        if self._scout_found_symmetry is None:
            self._scout_scan_for_enemy_core(ct)
        if self._scout_found_symmetry is None:
            self._scout_validate_symmetry(ct)

        # --- Debug drawing ---
        self._scout_draw_debug(ct)

        # --- Symmetry found → return and report ---
        if self._scout_found_symmetry is not None:
            # One-shot cleanup on outbound→return transition: drop any A* state
            # aimed at the enemy-core outbound goal so we don't path back toward it.
            if self._scout_return_goal is None:
                self._astar_saved = None
                self._intermediate_goal = None
            print(f"SCOUT: symmetry={self._scout_found_symmetry}, returning to report", file=sys.stderr)
            self._scout_return_and_report(ct, pos, map_w, map_h)
            return

        # --- Travel toward predicted enemy core ---
        px, py = pos.x, pos.y
        ecx, ecy = self._scout_enemy_core

        # Find passable tile near enemy core (avoid 3x3)
        if self._scout_travel_goal is None:
            self._scout_travel_goal = self._scout_find_travel_goal(ct, px, py)

        if self._scout_travel_goal is not None:
            gx, gy = self._scout_travel_goal
            # Arrived at goal
            if px == gx and py == gy:
                self._scout_travel_goal = None
                self._astar_saved = None
                self._intermediate_goal = None
                # Predicted core should have been visible from here (builder bot
                # vision r²=20, travel goal is within core_dist²≤25 and usually
                # much closer). No core seen → current symmetry assumption is wrong.
                core_dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
                if core_dist_sq <= 20 and self._scout_found_symmetry is None:
                    print(f"SCOUT: arrived at predicted core area (dist²={core_dist_sq}), "
                          f"no enemy core visible → invalidating sym={self._scout_assumed_sym}",
                          file=sys.stderr)
                    self._scout_invalidate(ct)
                else:
                    print(f"SCOUT: arrived at predicted core area, no enemy core seen", file=sys.stderr)
                return
            # Goal became impassable
            if (self.terrain_map.get((gx, gy), 0) in _IMPASSABLE_TERRAIN
                    or self.entity_map.get((gx, gy), 0) in _IMPASSABLE_ENTITIES):
                self._scout_travel_goal = None
                self._astar_saved = None
                return
            self._scout_move_toward(ct, pos, gx, gy, map_w, map_h)
        else:
            # No passable tile found yet — move toward core to gain vision
            self._scout_move_toward(ct, pos, ecx, ecy, map_w, map_h)
