# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — A* navigation harness: intermediate waypoints + resumable state.

Wraps the raw `astar()` implementation in pathfinding.py with higher-level
features used by every movement-capable role: an intermediate-waypoint
subdivision for very long paths, resumable state across rounds when the per-turn
A* budget is exhausted, and an optional enemy-core staging-tile picker.

Public API:
    NavigationMixin._astar_harness(sx, sy, gx, gy, terrain_map, entity_map,
                                   map_w, map_h, temp_entity_map=None,
                                   strict_goal=False, target_is_e_core=False)
        Returns one of three distinct values — callers MUST distinguish:
            (x, y) tuple — next step toward the goal; build road + move.
            False        — A* budget exhausted this round; will resume next
                           round. Caller MUST `return` without fallback.
            None         — A* truly failed (impassable/unreachable). Caller
                           runs role-specific recovery (mark unreachable,
                           invalidate cached path, pick new goal, etc.).

        When target_is_e_core=True, (gx, gy) is ignored and the harness picks
        the closest passable tile in the dist² ∈ (2, 25] band around
        self.enemy_core_pos as the actual goal (ensures attacker stages just
        outside the 3x3 core box).

Helpers (internal):
    _validate_goal(x, y, ...)         — rejects tiles in unreachable_tiles,
                                        visited_tiles, impassable terrain, or
                                        tiles with all 8 neighbors impassable.
    _calc_intermediate(...)           — picks a waypoint INTERMEDIATE_STEP_TILES
                                        toward the goal (~10 tiles).
    _handle_astar_result(...)         — decodes astar()'s return value. On code 5
                                        (budget exhausted) saves state and
                                        returns False. On codes 1-4/6 returns
                                        None. On tuple returns the tuple. DO
                                        NOT add role-specific recovery here.
    _pick_e_core_perimeter_tile(...)  — scan for the closest core-perimeter tile.

State on self:
    self._astar_saved          — (sx, sy, gx, gy, inner_state) or None. Keyed
                                 on start position; discarded if start differs.
    self._intermediate_goal    — (x, y) active waypoint, or None.
    self.unreachable_tiles     — set of tiles A* cannot reach.
    self._visited_tiles        — tiles the bot has stood on (used to prevent
                                 intermediate oscillation; cleared by defender).
    self.enemy_core_pos        — used when target_is_e_core=True.

Gotcha:
    `False` and `None` are both falsy — `if nxt:` incorrectly treats "budget
    exhausted" as "failed" and can trigger random-walk fallbacks that discard
    the saved A* state. Always distinguish explicitly: `if nxt is False: return`
    before the `is not None` branch. See CLAUDE.md "Important: Handling
    _astar_harness Return Values".
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, Position

from constants import (_DELTAS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
                       INTERMEDIATE_TRIGGER_DIST_SQ, INTERMEDIATE_ARRIVAL_DIST_SQ,
                       INTERMEDIATE_STEP_TILES,
                       E_NONE, E_BARRIER, ENEMY_OFFSET)
from pathfinding import astar

if TYPE_CHECKING:
    from typing import Optional


class NavigationMixin:
    """Mixin providing the A* harness (intermediate waypoints, resumable across rounds).

    State touched: _astar_saved, _intermediate_goal, unreachable_tiles,
        _visited_tiles, enemy_core_pos.

    Entry point: `_astar_harness()`. See module docstring for return contract
    — three distinct values (tuple, False, None) that callers MUST distinguish.
    """

    unreachable_tiles: set
    _visited_tiles: set
    dangerous_tiles: dict
    _broken_barrier_pos: Optional[tuple]
    _intermediate_goal: Optional[tuple]
    _astar_saved: Optional[tuple]
    enemy_core_pos: Optional[tuple]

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
                if self._astar_saved is None:
                    print(f"[NAV ({sx},{sy})] astar_budget_pause goal=({target_x},{target_y})")
                self._astar_saved = (sx, sy, target_x, target_y, result)
                return False  # distinct from None: A* still in progress, don't recalculate goal
            # (x, y) next step
            self._astar_saved = None
            return result

        self._astar_saved = None
        print(f"[NAV ({sx},{sy})] astar_fail code={result} goal=({target_x},{target_y})")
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

    def _pick_e_core_perimeter_tile(self, sx, sy, terrain_map, entity_map, map_w, map_h):
        """Closest passable tile in the band dist² ∈ (2, 25] around self.enemy_core_pos
        (just outside the 3x3 core box, out to dist 5). Ranks by core-distance first,
        bot-distance second."""
        if self.enemy_core_pos is None:
            return None
        ecx, ecy = self.enemy_core_pos
        impass_t = _IMPASSABLE_TERRAIN
        impass_e = _IMPASSABLE_ENTITIES
        t_get = terrain_map.get
        e_get = entity_map.get

        best = None
        best_core_d = None
        best_bot_d = None
        for dx in range(-5, 6):
            for dy in range(-5, 6):
                core_d = dx * dx + dy * dy
                if core_d <= 2 or core_d > 25:
                    continue
                nx, ny = ecx + dx, ecy + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                if t_get((nx, ny), 0) in impass_t:
                    continue
                if e_get((nx, ny), 0) in impass_e:
                    continue
                bot_d = (sx - nx) * (sx - nx) + (sy - ny) * (sy - ny)
                if (best_core_d is None
                        or core_d < best_core_d
                        or (core_d == best_core_d and bot_d < best_bot_d)):
                    best_core_d = core_d
                    best_bot_d = bot_d
                    best = (nx, ny)
        return best

    def _astar_harness(self, sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h, temp_entity_map=None, strict_goal=False, target_is_e_core=False):
        """Wrapper around astar() with intermediate waypoint for long paths
        and resumable A* across rounds.

        If target_is_e_core=True, the supplied (gx, gy) is ignored and the goal
        is set to the closest passable tile just outside the 3x3 box around
        self.enemy_core_pos. Returns None if no such tile exists yet."""
        if target_is_e_core:
            picked = self._pick_e_core_perimeter_tile(
                sx, sy, terrain_map, entity_map, map_w, map_h)
            if picked is None:
                return None
            pgx, pgy = picked
            if self._astar_saved is not None:
                _, _, s_gx, s_gy, _ = self._astar_saved
                if (s_gx, s_gy) != (pgx, pgy):
                    self._astar_saved = None
            gx, gy = pgx, pgy

        # --- Priority 1: resume saved A* state if it matches current start ---
        if self._astar_saved is not None:
            s_sx, s_sy, s_gx, s_gy, s_state = self._astar_saved
            if s_sx == sx and s_sy == sy:
                # Resume with the saved target — skip intermediate recalculation
                result = astar(sx, sy, s_gx, s_gy, terrain_map, entity_map,
                               map_w, map_h, temp_entity_map, s_state,
                               dangerous_tiles=self.dangerous_tiles,
                               ct=self._current_ct)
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
                       map_w, map_h, temp_entity_map,
                       dangerous_tiles=self.dangerous_tiles,
                       ct=self._current_ct)
        return self._handle_astar_result(result, sx, sy, target_x, target_y)

    def _try_move_step(self, ct: Controller, nxt, reserve_discount: float = 0.0):
        """Consume an `_astar_harness` return value and execute one step.

        If the next tile holds a friendly barrier, destroy it first and wait;
        if it holds an enemy barrier (impassable and unattackable from
        adjacent), mark unreachable so A* replans.

        Returns:
            True   — movement happened this round
            False  — waiting: A* still computing, barrier being broken,
                     cooldown, missing Ti for road/destroy, or transient block
            None   — A* truly failed (caller runs its own fallback) or the
                     next step is an enemy barrier we cannot break
        """
        if nxt is False:
            return False
        if nxt is None:
            return None

        nx, ny = nxt
        pos = ct.get_position()
        target = Position(nx, ny)
        ent = self.entity_map.get((nx, ny), E_NONE)

        # Next tile is a barrier — break it instead of moving.
        if ent == E_BARRIER:
            if ct.can_destroy(target):
                ct.destroy(target)
                self._broken_barrier_pos = (nx, ny)
            return False  # retry next round after cooldown / more Ti
        if ent == E_BARRIER + ENEMY_OFFSET:
            # Enemy barrier: builder bots can't attack impassable enemy
            # buildings from an adjacent tile, and can't stand on them. Give up
            # on this path so A* routes around next time.
            self.unreachable_tiles.add((nx, ny))
            return None

        # Normal tile — build a road in-place if affordable, then move.
        move_dir = pos.direction_to(target)
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti, discount=reserve_discount) and ct.can_build_road(target):
            ct.build_road(target)
        if ct.can_move(move_dir):
            ct.move(move_dir)
            return True
        return False
