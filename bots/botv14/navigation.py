# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v11 — A* harness with intermediate waypoint and resumable state."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, Position

from constants import (_DELTAS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
                       INTERMEDIATE_TRIGGER_DIST_SQ, INTERMEDIATE_ARRIVAL_DIST_SQ,
                       INTERMEDIATE_STEP_TILES, E_BARRIER, E_NONE)
from pathfinding import astar

if TYPE_CHECKING:
    from typing import Optional


class NavigationMixin:
    """Mixin providing the A* harness (intermediate waypoints, resumable across rounds)."""

    unreachable_tiles: set
    _visited_tiles: set
    _intermediate_goal: Optional[tuple]
    _barrier_rebuild_tile: Optional[tuple]
    entity_map: dict

    def _try_rebuild_barrier(self, ct: Controller):
        """If we destroyed a barrier to pass through, rebuild it now.
        Call at the start of each round before movement."""
        if self._barrier_rebuild_tile is None:
            return
        bx, by = self._barrier_rebuild_tile
        pos = ct.get_position()
        dist_sq = (pos.x - bx) ** 2 + (pos.y - by) ** 2
        # Only rebuild if we've moved off the tile (dist > 0) and are still adjacent (dist² ≤ 2)
        if dist_sq == 0:
            return  # still on it, wait
        if dist_sq > 2:
            # Moved too far — abandon rebuild
            self._barrier_rebuild_tile = None
            return
        # Check tile is empty (we destroyed barrier + road was temporary)
        ent = self.entity_map.get((bx, by), E_NONE)
        if ent != E_NONE and ent != E_BARRIER:
            # Something else got built there — skip
            self._barrier_rebuild_tile = None
            return
        if ent == E_BARRIER:
            # Already rebuilt (by us or someone else)
            self._barrier_rebuild_tile = None
            return
        barrier_pos = Position(bx, by)
        # Destroy the road we built to walk through
        from constants import E_ROAD
        if self.entity_map.get((bx, by), E_NONE) == E_ROAD:
            if ct.can_destroy(barrier_pos):
                ct.destroy(barrier_pos)
        barrier_ti, _ = ct.get_barrier_cost()
        if self._check_ti_reserve(ct, barrier_ti) and ct.can_build_barrier(barrier_pos):
            ct.build_barrier(barrier_pos)
            self._barrier_rebuild_tile = None
        # If can't build yet (resources/cooldown), keep trying next round

    def _move_through_tile(self, ct: Controller, pos, move_pos, move_dir):
        """Move to move_pos, handling friendly barrier destruction + road building.
        Returns True if an action was taken (caller should return)."""
        mx, my = move_pos.x, move_pos.y
        ent = self.entity_map.get((mx, my), E_NONE)

        if ent == E_BARRIER:
            # Friendly barrier — destroy it, build road, move through, schedule rebuild
            if ct.can_destroy(move_pos):
                ct.destroy(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
                self._barrier_rebuild_tile = (mx, my)
            return True

        # Normal: build road if needed, move
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
        return True
    _astar_saved: Optional[tuple]

    def _validate_goal(self, x, y, terrain_map, entity_map, map_w, map_h):
        """Check if (x, y) is a valid goal: not in unreachable_tiles and not
        completely surrounded by impassable tiles."""
        if (x, y) in self.unreachable_tiles:
            return False
        if (x, y) in self._visited_tiles:
            return False
        if x < 0 or x >= map_w or y < 0 or y >= map_h:
            return False
        # Check if tile itself is impassable
        if terrain_map.get((x, y), 0) in _IMPASSABLE_TERRAIN:
            return False
        if entity_map.get((x, y), 0) in _IMPASSABLE_ENTITIES:
            return False
        # Check if all 8 neighbors are impassable (surrounded)
        all_blocked = True
        for dx, dy in _DELTAS:
            nx, ny = x + dx, y + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (terrain_map.get((nx, ny), 0) not in _IMPASSABLE_TERRAIN
                    and entity_map.get((nx, ny), 0) not in _IMPASSABLE_ENTITIES):
                all_blocked = False
                break
        if all_blocked:
            return False
        return True

    def _calc_intermediate(self, sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h):
        """Calculate an intermediate goal ~10 tiles toward (gx, gy).
        Returns (ix, iy) if valid, or None if the candidate is not passable."""
        dx = gx - sx
        dy = gy - sy
        mag = max(abs(dx), abs(dy), 1)
        ix = max(0, min(map_w - 1, sx + round(dx * INTERMEDIATE_STEP_TILES / mag)))
        iy = max(0, min(map_h - 1, sy + round(dy * INTERMEDIATE_STEP_TILES / mag)))
        if self._validate_goal(ix, iy, terrain_map, entity_map, map_w, map_h):
            return (ix, iy)
        return None

    def _handle_astar_result(self, result, sx, sy, target_x, target_y):
        """Process astar() return value."""
        if isinstance(result, tuple):
            if len(result) == 6:
                # Budget exhausted (code 5) — save state for next round
                self._astar_saved = (sx, sy, target_x, target_y, result)
                return False  # distinct from None: A* still in progress, don't recalculate goal
            # (x, y) next step
            self._astar_saved = None
            return result

        self._astar_saved = None
        if result == 1:
            return None
        elif result == 2:
            # goal tile is impassable — clear intermediate so a new one is picked
            if self._intermediate_goal is not None:
                self._intermediate_goal = None
            return None
        elif result == 3:
            return None
        elif result == 4:
            # goal is unreachable (walled off) — clear intermediate
            if self._intermediate_goal is not None:
                self._intermediate_goal = None
            return None
        elif result == 6:
            # Goal blocked by temp_entity, bot is adjacent — just wait
            return None
        return None

    def _astar_harness(self, sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h, temp_entity_map=None, strict_goal=False):
        """Wrapper around astar() with intermediate waypoint for long paths
        and resumable A* across rounds."""
        # --- Priority 1: resume saved A* state if it matches current start ---
        if self._astar_saved is not None:
            s_sx, s_sy, s_gx, s_gy, s_state = self._astar_saved
            if s_sx == sx and s_sy == sy:
                # Resume with the saved target — skip intermediate recalculation
                result = astar(sx, sy, s_gx, s_gy, terrain_map, entity_map,
                               map_w, map_h, temp_entity_map, s_state)
                return self._handle_astar_result(result, sx, sy, s_gx, s_gy)
            else:
                self._astar_saved = None  # start changed, discard

        # --- Priority 2: intermediate waypoint logic ---
        # If close to current intermediate, clear it
        if self._intermediate_goal is not None:
            ix, iy = self._intermediate_goal
            if (sx - ix) ** 2 + (sy - iy) ** 2 <= INTERMEDIATE_ARRIVAL_DIST_SQ:
                self._intermediate_goal = None

        # If goal is far, try intermediate waypoint
        dist_sq = (gx - sx) ** 2 + (gy - sy) ** 2
        if dist_sq > INTERMEDIATE_TRIGGER_DIST_SQ and self._intermediate_goal is None:
            self._intermediate_goal = self._calc_intermediate(
                sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h)

        if strict_goal:
            target_x, target_y = gx, gy
        elif self._intermediate_goal is not None:
            target_x, target_y = self._intermediate_goal
        else:
            if self._validate_goal(gx, gy, terrain_map, entity_map, map_w, map_h):
                target_x, target_y = gx, gy
            else:
                # Pick an adjacent tile to the goal as target in a predicatable manner
                for dx, dy in _DELTAS:
                    adj_x, adj_y = gx + dx, gy + dy
                    if self._validate_goal(adj_x, adj_y, terrain_map, entity_map, map_w, map_h):
                        target_x, target_y = adj_x, adj_y
                        break
                else:
                    return None  # no valid adjacent tile found

        # --- Run A* fresh ---
        result = astar(sx, sy, target_x, target_y, terrain_map, entity_map,
                       map_w, map_h, temp_entity_map)
        return self._handle_astar_result(result, sx, sy, target_x, target_y)
