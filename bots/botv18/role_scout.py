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
       and place a marker with `value = symmetry << 5` (role bits=0 signals a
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
    _scout_return_and_report(ct,pos,w,h)   — A* to bulletin + overwrite marker.
    _scout_draw_debug(ct)                  — visualize assumption + goal.

State on self:
    _scout_assumed_sym        — current symmetry guess (starts at SYM_ROTATION).
    _scout_sym_attempts       — remaining [SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL].
    _scout_enemy_core         — (x,y) predicted enemy core.
    _scout_travel_goal        — (x,y) passable tile near enemy core.
    _scout_found_symmetry     — confirmed symmetry (set → transition to return phase).
    _scout_reported           — True after marker placed (→ convert to AX_CONVEYOR).
    _scout_returning          — True once symmetry confirmed and heading back.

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
    SCOUT_GIVEUP_STALL_LIMIT, SCOUT_GIVEUP_TOTAL_LIMIT,
    _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
)
if TYPE_CHECKING:
    from typing import Optional


class ScoutMixin:
    """Mixin for scout role: find symmetry via terrain validation, report via marker.

    State: _scout_assumed_sym, _scout_sym_attempts, _scout_enemy_core,
        _scout_travel_goal, _scout_found_symmetry, _scout_reported,
        _scout_returning.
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

        pos = ct.get_position()
        r = ct.get_current_round()

        if not self._scout_sym_attempts:
            # Shouldn't happen on valid maps — keep last
            print(f"[SCT r{r} ({pos.x},{pos.y})] phase=validate invalidate old_sym={old} attempts_exhausted keeping={old}")
            return

        self._scout_assumed_sym = self._scout_sym_attempts[0]
        print(f"[SCT r{r} ({pos.x},{pos.y})] phase=validate invalidate old_sym={old} new_sym={self._scout_assumed_sym} remaining={self._scout_sym_attempts}")

        # Two eliminated → last one confirmed
        if len(self._scout_sym_attempts) == 1:
            self._scout_found_symmetry = self._scout_assumed_sym
            print(f"[SCT r{r} ({pos.x},{pos.y})] phase=validate symmetry={self._scout_found_symmetry} found_via=elimination")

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
                pos = ct.get_position()
                r = ct.get_current_round()
                print(f"[SCT r{r} ({pos.x},{pos.y})] phase=scan symmetry={self._scout_found_symmetry} found_via=enemy_core_visible")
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

        if self.walk_toward(ct, gx, gy) is not None:
            return
        # A* truly failed — random walk to get unstuck
        r = ct.get_current_round()
        print(f"[SCT r{r} ({pos.x},{pos.y})] phase=travel walk_toward=None goal=({gx},{gy}) -> random_walk fallback")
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
        from constants import BULLETIN_SYM_SHIFT
        assert self._scout_found_symmetry is not None
        marker_value = self._scout_found_symmetry << BULLETIN_SYM_SHIFT  # role bits = 0 (scout report)

        dist_to_bulletin = (pos.x - self.bulletin_tile.x) ** 2 + (pos.y - self.bulletin_tile.y) ** 2
        if dist_to_bulletin <= 2:
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, marker_value)
                r = ct.get_current_round()
                print(f"[SCT r{r} ({pos.x},{pos.y})] phase=returning marker_placed @({self.bulletin_tile.x},{self.bulletin_tile.y}) value={marker_value}")
                self._scout_reported = True
                return

        self._scout_move_toward(ct, pos, self.bulletin_tile.x, self.bulletin_tile.y, map_w, map_h)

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
        # Cyan line to bulletin when heading back
        if self._scout_found_symmetry is not None and self.bulletin_tile is not None:
            ct.draw_indicator_line(pos, self.bulletin_tile, 0, 255, 255)

    # ------------------------------------------------------------------ #
    # Main run method
    # ------------------------------------------------------------------ #

    def _run_scout(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Already reported → become harvester_ax ---
        if self._scout_reported:
            if not getattr(self, "_scout_handoff_logged", False):
                print(f"[SCT r{r} ({px},{py})] phase=done handoff->HARVESTER_AX")
                self._scout_handoff_logged = True
            self.role = ROLE_HARVESTER_AX
            self._run_harvester_ax(ct)
            return

        # --- First-run init ---
        if self._scout_enemy_core is None:
            self._scout_compute_enemy_core(ct)
            print(f"[SCT r{r} ({px},{py})] phase=init sym={self._scout_assumed_sym} enemy_core={self._scout_enemy_core}")
        if self._scout_spawn_round is None:
            self._scout_spawn_round = r

        # --- Give-up check: stall or total-rounds while symmetry unknown ---
        if self._scout_found_symmetry is None:
            if self._scout_stall_pos == (px, py):
                self._scout_stall_count += 1
            else:
                self._scout_stall_pos = (px, py)
                self._scout_stall_count = 0
            rounds_alive = r - self._scout_spawn_round
            if (self._scout_stall_count >= SCOUT_GIVEUP_STALL_LIMIT
                    or rounds_alive >= SCOUT_GIVEUP_TOTAL_LIMIT):
                print(f"[SCT r{r} ({px},{py})] GIVE_UP stall={self._scout_stall_count} "
                      f"rounds_alive={rounds_alive} -> HARVESTER_AX")
                self.role = ROLE_HARVESTER_AX
                self._astar_saved = None
                self._intermediate_goal = None
                self._run_harvester_ax(ct)
                return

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
            if not self._scout_returning:
                self._astar_saved = None
                self._intermediate_goal = None
                # Outbound-visited tiles near the core would block _validate_goal
                # when picking a fallback adjacent to the bulletin (bulletin_tile
                # itself is impassable because a marker sits on it).
                self._visited_tiles.clear()
                self._scout_returning = True
                print(f"[SCT r{r} ({px},{py})] phase=*->returning bulletin={self.bulletin_tile}")
            self._scout_return_and_report(ct, pos, map_w, map_h)
            return

        # --- Travel toward predicted enemy core ---
        px, py = pos.x, pos.y
        ecx, ecy = self._scout_enemy_core

        # Find passable tile near enemy core (avoid 3x3)
        if self._scout_travel_goal is None:
            self._scout_travel_goal = self._scout_find_travel_goal(ct, px, py)
            if self._scout_travel_goal is not None:
                print(f"[SCT r{r} ({px},{py})] phase=travel new_goal={self._scout_travel_goal} sym={self._scout_assumed_sym} enemy_core={self._scout_enemy_core}")
                self._scout_no_goal_logged = False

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
                    print(f"[SCT r{r} ({px},{py})] phase=travel arrived goal=({gx},{gy}) core_dist²={core_dist_sq} no_core_seen -> invalidate sym={self._scout_assumed_sym}")
                    self._scout_invalidate(ct)
                else:
                    print(f"[SCT r{r} ({px},{py})] phase=travel arrived goal=({gx},{gy}) core_dist²={core_dist_sq} -> clear goal")
                return
            # Goal became impassable
            if (self.terrain_map.get((gx, gy), 0) in _IMPASSABLE_TERRAIN
                    or self.entity_map.get((gx, gy), 0) in _IMPASSABLE_ENTITIES):
                print(f"[SCT r{r} ({px},{py})] phase=travel goal=({gx},{gy}) became impassable -> clear goal")
                self._scout_travel_goal = None
                self._astar_saved = None
                return
            self._scout_move_toward(ct, pos, gx, gy, map_w, map_h)
        else:
            # No passable tile found yet — move toward core to gain vision
            if not getattr(self, "_scout_no_goal_logged", False):
                print(f"[SCT r{r} ({px},{py})] phase=travel no_passable_goal_found -> move toward predicted core={self._scout_enemy_core}")
                self._scout_no_goal_logged = True
            self._scout_move_toward(ct, pos, ecx, ecy, map_w, map_h)
