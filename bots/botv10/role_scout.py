# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v6 — Scout mixin: symmetry detection and reporting."""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import (
    DIRECTIONS, SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
    ROLE_HARVESTER_AX, E_MARKER,
    _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
)
if TYPE_CHECKING:
    from typing import Optional


class ScoutMixin:
    """Mixin for scout role: visit symmetry candidates, report via marker."""

    core_pos: Optional[Position]
    my_team: int
    bulletin_tile: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _scout_candidates: list
    _scout_candidate_idx: int
    _scout_found_symmetry: Optional[int]
    _scout_reported: bool
    _intermediate_goal: Optional[tuple]
    _astar_saved: Optional[tuple]

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> object: ...

    def _run_scout(self, ct: Controller):
        """Scout role — visit candidate enemy core positions, report symmetry via marker."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Phase 0: already reported, switch to harvester_ax ---
        if self._scout_reported:
            self.role = ROLE_HARVESTER_AX
            self._run_harvester_ax(ct)
            return

        # --- Phase 1: init candidates on first call ---
        if not self._scout_candidates:
            cx, cy = self.core_pos.x, self.core_pos.y
            raw = [
                (map_w - 1 - cx, map_h - 1 - cy, SYM_ROTATION),
                (cx, map_h - 1 - cy, SYM_VERTICAL),
                (map_w - 1 - cx, cy, SYM_HORIZONTAL),
            ]
            seen = set()
            deduped = []
            for x, y, sym in raw:
                if (x, y) not in seen:
                    seen.add((x, y))
                    deduped.append((x, y, sym))
            deduped.sort(key=lambda c: (c[0] - cx) ** 2 + (c[1] - cy) ** 2)
            self._scout_candidates = deduped
            self._scout_candidate_idx = 0

        # --- Every round: scan for enemy core in vision ---
        if self._scout_found_symmetry is None:
            for uid in ct.get_nearby_units():
                if (ct.get_entity_type(uid) == EntityType.CORE
                        and ct.get_team(uid) != self.my_team):
                    enemy_pos = ct.get_position(uid)
                    ex, ey = enemy_pos.x, enemy_pos.y
                    cx, cy = self.core_pos.x, self.core_pos.y
                    if ex == map_w - 1 - cx and ey == map_h - 1 - cy:
                        self._scout_found_symmetry = SYM_ROTATION
                    elif ex == cx and ey == map_h - 1 - cy:
                        self._scout_found_symmetry = SYM_VERTICAL
                    elif ex == map_w - 1 - cx and ey == cy:
                        self._scout_found_symmetry = SYM_HORIZONTAL
                    break

        # --- Phase 3: return to core and place marker ---
        if self._scout_found_symmetry is not None:
            self._scout_return_and_report(ct, pos, map_w, map_h)
            return

        # --- Phase 2: travel toward current candidate ---
        if self._scout_candidate_idx >= len(self._scout_candidates):
            return  # all candidates checked, no core found (shouldn't happen)

        gx, gy, _sym = self._scout_candidates[self._scout_candidate_idx]

        # If current candidate is within vision and no enemy core found, skip to next
        dist_sq = (pos.x - gx) ** 2 + (pos.y - gy) ** 2
        if dist_sq <= 20:  # builder bot vision radius²
            self._scout_candidate_idx += 1
            if self._scout_candidate_idx >= len(self._scout_candidates):
                return
            gx, gy, _sym = self._scout_candidates[self._scout_candidate_idx]

        # Navigate toward candidate (with intermediate waypoint for long distances)
        self._scout_move_toward(ct, pos, gx, gy, map_w, map_h)

    def _scout_return_and_report(self, ct, pos, map_w, map_h):
        """Navigate back to core and overwrite bulletin marker with symmetry."""
        marker_value = self._scout_found_symmetry << 4  # role bits = 0 (scout report)

        # If bulletin tile is in range, place the marker
        dist_to_bulletin = (pos.x - self.bulletin_tile.x) ** 2 + (pos.y - self.bulletin_tile.y) ** 2
        if dist_to_bulletin <= 2:  # within action radius
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, marker_value)
                self._scout_reported = True
                return

        # Pick return goal once — passable tile adjacent to bulletin, closest to scout
        if self._scout_return_goal is None:
            self._scout_return_goal = self._scout_pick_return_goal(pos, map_w, map_h)
            if self._scout_return_goal is None:
                return

        goal_x, goal_y = self._scout_return_goal

        # If goal is visible and blocked (entity or bot appeared), repick
        goal_pos = Position(goal_x, goal_y)
        if ct.is_in_vision(goal_pos):
            blocked = (self.entity_map.get((goal_x, goal_y), 0) in _IMPASSABLE_ENTITIES
                       or self.temp_entity_map.get((goal_x, goal_y), 0) != 0)
            if blocked:
                self._scout_return_goal = self._scout_pick_return_goal(pos, map_w, map_h)
                if self._scout_return_goal is None:
                    return
                goal_x, goal_y = self._scout_return_goal

        self._scout_move_toward(ct, pos, goal_x, goal_y, map_w, map_h)

    def _scout_pick_return_goal(self, pos, map_w, map_h):
        """Pick a passable tile adjacent to bulletin, closest to scout. Skips walls."""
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
            if self.temp_entity_map.get((nx, ny), 0) != 0:
                continue
            dist = (pos.x - nx) ** 2 + (pos.y - ny) ** 2
            candidates.append((dist, nx, ny))
        if not candidates:
            return None
        candidates.sort()
        return (candidates[0][1], candidates[0][2])

    def _scout_move_toward(self, ct, pos, gx, gy, map_w, map_h):
        """Move toward (gx, gy) using A* with intermediate waypoints."""
        self._debug_goal = (gx, gy)
        px, py = pos.x, pos.y

        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing across rounds, wait
        if nxt is not None:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        else:
            # A* truly failed (not just in progress) — random walk to get unstuck
            dirs = list(DIRECTIONS)
            random.shuffle(dirs)
            for d in dirs:
                move_pos = pos.add(d)
                # Avoid stepping on markers
                if self.entity_map.get((move_pos.x, move_pos.y), 0) == E_MARKER:
                    continue
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(d):
                    ct.move(d)
                    # Reset intermediate so it recalculates from new position
                    self._intermediate_goal = None
                    break
