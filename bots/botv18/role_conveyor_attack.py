# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Conveyor Attack mixin: extend a conveyor chain into enemy territory.

Triggered mid-run from HarvesterMixin when a planned conveyor tile sits 4× closer
to the enemy core than to ours — the chain is crossing the map, so instead of
completing it as a supply line, we flip self.role = ROLE_CONVEYOR_ATTACK and
redirect it toward the enemy core. The bot keeps building cardinal conveyors +
bridges toward the enemy, stops within CONV_ATTACK_STOP_DIST_SQ (32) of the
enemy core, places a sentinel there (pointed at enemy core), and then enters
"guardian" mode to heal friendly buildings in the area.

Phases (driven by multiple flags, no single enum):
    • Building chain — extend conveyor_astar path toward enemy core; stop when
      the next tile would be within dist²<=32 of enemy core. Uses HarvesterMixin's
      _conv_walk_to_waypoint for post-bridge walks.
    • Pending sentinel (self._ca_sentinel_target set) — use _execute_build to
      navigate to the step-off tile and place a sentinel facing the enemy core.
      On success, flip self.role = ROLE_HARVESTER (goes back to normal harvesting)
      and set self._ca_guardian=True via ... no, role change resets. In current
      code, guardian mode is entered by setting _ca_guardian=True separately.
    • Guardian (self._ca_guardian=True) — scan for damaged friendly buildings,
      walk to them via DefenderMixin helpers, heal them, drives
      _ca_heal_phase ∈ {None, "heal_walk", "heal"}.

Public API (ConveyorAttackMixin):
    _run_conveyor_attack(ct) — main dispatch from main.run() for ROLE_CONVEYOR_ATTACK.

Helpers:
    _ca_reset()                — clear conveyor chain state (path cache,
                                  my_chain_tiles, walk waypoint) but keep
                                  sentinel/guardian state intact.
    _run_ca_guardian(ct)       — heal-patrol FSM.
    _get_enemy_core_adjacent_goals(...)  — module-level function analogous to
                                           _get_core_adjacent_goals, for
                                           cardinal neighbors of the 3x3 enemy
                                           core.

State on self:
    _ca_sentinel_target   — (x, y) pending sentinel placement.
    _ca_guardian          — True once sentinel placed, enter heal patrol.
    _ca_heal_target       — (x, y) current heal target.
    _ca_heal_phase        — None | "heal_walk" | "heal".
    (inherits HarvesterMixin conveyor state: _conveyor_path, _my_chain_tiles,
     _walk_waypoint, _walk_phase, _conv_astar_saved, etc.)

Interactions:
    - Reuses HarvesterMixin._conv_walk_to_waypoint and _compute_intermediate_goals.
    - Reuses DefenderMixin._defender_walk_toward, _find_damaged_friendly.
    - Calls _execute_build (shared.py) for sentinel placement.
    - Mid-run role transition from HarvesterMixin._run_conveyor_build.
"""

from __future__ import annotations

from cambc import Controller, Position

from constants import (
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION, _CONV_IMPASSABLE,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    T_UNKNOWN, T_WALL,
    E_NONE, E_CONVEYOR, E_BRIDGE, E_MARKER,
    ENEMY_OFFSET,
    CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES,
    CONV_ATTACK_STOP_DIST_SQ,
    ROLE_HARVESTER,
)
from pathfinding import conveyor_astar


def _get_enemy_core_adjacent_goals(ex, ey, terrain_map, entity_map, map_w, map_h, forbidden):
    """Return set of (x, y) tiles cardinally adjacent to the enemy core 3x3 that can receive conveyors."""
    core_tiles = set()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            core_tiles.add((ex + dx, ey + dy))

    goals = set()
    for (tx, ty) in core_tiles:
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = tx + ddx, ty + ddy
            if (nx, ny) in core_tiles:
                continue
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in forbidden:
                continue
            t = terrain_map.get((nx, ny), T_UNKNOWN)
            if t == T_WALL:
                continue
            e = entity_map.get((nx, ny), E_NONE)
            if e in _CONV_IMPASSABLE:
                continue
            goals.add((nx, ny))
    return goals


class ConveyorAttackMixin:
    """Mixin for conveyor attack role: extend conveyor chain toward enemy, sentinel, guardian-heal.

    State: _ca_sentinel_target, _ca_guardian, _ca_heal_target, _ca_heal_phase;
    plus inherited HarvesterMixin conveyor-build state.
    """

    def _ca_reset(self):
        """Reset conveyor chain-building state. Preserves sentinel/guardian state."""
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        self._my_chain_tiles = set()
        self._my_bridge_tiles = set()
        self._walk_waypoint = None
        self._conv_astar_saved = None

    def _run_ca_guardian(self, ct: Controller):
        """Guardian mode: scan for damaged friendly buildings, walk to them, heal."""
        pos = ct.get_position()

        # Phase: actively healing
        if self._ca_heal_phase == "heal":
            tx, ty = self._ca_heal_target
            target_pos = Position(tx, ty)
            if ct.can_heal(target_pos):
                ct.heal(target_pos)
                return
            # Target fully healed or gone
            self._ca_heal_phase = None
            self._ca_heal_target = None

        # Phase: walking to damaged entity
        if self._ca_heal_phase == "heal_walk":
            tx, ty = self._ca_heal_target
            target_pos = Position(tx, ty)
            hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2
            if ct.is_in_vision(target_pos):
                bid = ct.get_tile_building_id(target_pos)
                uid = ct.get_tile_builder_bot_id(target_pos)
                target_id = bid or uid
                if target_id is None or ct.get_hp(target_id) >= ct.get_max_hp(target_id):
                    self._ca_heal_phase = None
                    self._ca_heal_target = None
                elif hdist <= 2:
                    self._ca_heal_phase = "heal"
                    if ct.can_heal(target_pos):
                        ct.heal(target_pos)
                    return
                else:
                    self._defender_walk_toward(ct, tx, ty)
                    return
            else:
                self._defender_walk_toward(ct, tx, ty)
                return

        # Scan for damaged friendlies
        target = self._find_damaged_friendly(ct)
        if target:
            dx, dy = target
            hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
            self._ca_heal_target = target
            if hdist <= 2:
                self._ca_heal_phase = "heal"
                target_pos = Position(dx, dy)
                if ct.can_heal(target_pos):
                    ct.heal(target_pos)
            else:
                self._ca_heal_phase = "heal_walk"
                self._defender_walk_toward(ct, dx, dy)

    def _run_conveyor_attack(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Ensure we know the enemy core position
        self._ensure_enemy_core(ct)
        if self.enemy_core_pos is None:
            return
        ex, ey = self.enemy_core_pos

        # --- Pending sentinel placement ---
        if self._ca_sentinel_target is not None:
            sx, sy = self._ca_sentinel_target
            sentinel_dir = Position(sx, sy).direction_to(Position(ex, ey))
            result = self._execute_build(ct, "sentinel", sx, sy, build_dir=sentinel_dir)
            if result is True:
                self._ca_sentinel_target = None
                self._reset_conveyor_state()
                self.role = ROLE_HARVESTER
            elif result is None:
                self._ca_sentinel_target = None  # unreachable, give up
            return

        # --- Guardian mode: heal damaged friendly buildings nearby ---
        if self._ca_guardian:
            self._run_ca_guardian(ct)
            return

        self._debug_goal = (ex, ey)

        # --- Walk to waypoint after bridge ---
        if self._conv_walk_to_waypoint(ct, pos, px, py, map_w, map_h):
            return

        # --- Compute enemy-core-adjacent goal tiles ---
        goals = _get_enemy_core_adjacent_goals(ex, ey, self.terrain_map,
                                                self.entity_map, map_w, map_h,
                                                self.forbidden_tiles)

        # --- Intermediate targets for long distances ---
        int_goals, using_intermediate = self._compute_intermediate_goals(
            px, py, ex, ey, map_w, map_h, CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES)
        if int_goals:
            use_goals = int_goals
        else:
            use_goals = goals
            using_intermediate = False
        self._using_intermediate = using_intermediate

        if not use_goals:
            return

        # --- Cache path, only recompute when position changes ---
        if (self._conveyor_path is not None
                and self._conveyor_cache_pos == (px, py)):
            path = self._conveyor_path
        else:
            conv_saved = None
            if self._conv_astar_saved is not None:
                if self._conv_astar_saved[0] == (px, py):
                    conv_saved = self._conv_astar_saved[1]
                else:
                    self._conv_astar_saved = None

            path, is_merge = conveyor_astar(px, py, use_goals, self.terrain_map,
                                            self.entity_map, map_w, map_h,
                                            self.forbidden_tiles, ex, ey,
                                            saved_state=conv_saved)

            if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                self._conv_astar_saved = ((px, py), path)
                return
            self._conv_astar_saved = None

            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)
        if path is None:
            self._conv_stuck_count += 1
            if self._conv_stuck_count >= 5:
                self._ca_reset()
                self._conv_stuck_count = 0
            return
        self._conv_stuck_count = 0

        # --- Determine direction for conveyor at current tile ---
        if len(path) > 0:
            next_x, next_y = path[0][0], path[0][1]
        else:
            if using_intermediate:
                self._invalidate_path_cache()
                return
            # At goal tile — find adjacent enemy core tile to point at
            next_x, next_y = px, py
            for ddx, ddy in _CARDINAL_DELTAS:
                ct_x, ct_y = px + ddx, py + ddy
                if ex - 1 <= ct_x <= ex + 1 and ey - 1 <= ct_y <= ey + 1:
                    next_x, next_y = ct_x, ct_y
                    break

        ddx = next_x - px
        ddy = next_y - py
        conv_dir = _DELTA_TO_DIRECTION.get((ddx, ddy))

        # --- Stop condition: next conveyor tile too close to enemy core ---
        next_dist_sq = (next_x - ex) ** 2 + (next_y - ey) ** 2
        if next_dist_sq < CONV_ATTACK_STOP_DIST_SQ:
            self._ca_sentinel_target = (next_x, next_y)

        # --- Build conveyor at current tile if needed ---
        cur_ent = self.entity_map.get((px, py), E_NONE)
        needs_build = cur_ent not in (E_CONVEYOR, E_BRIDGE)
        if needs_build and conv_dir is not None:
            my_pos = Position(px, py)
            if cur_ent != E_NONE:
                if cur_ent == E_MARKER + ENEMY_OFFSET:
                    pass  # enemy marker — build over it
                elif cur_ent >= ENEMY_OFFSET:
                    self._ca_sentinel_target = None  # stay in build mode until tile is clear
                    if ct.can_fire(my_pos):
                        ct.fire(my_pos)
                    return
                else:
                    if ct.can_destroy(my_pos):
                        ct.destroy(my_pos)
                    else:
                        return
            conv_ti, _ = ct.get_conveyor_cost()
            if self._check_ti_reserve(ct, conv_ti) and ct.can_build_conveyor(my_pos, conv_dir):
                ct.build_conveyor(my_pos, conv_dir)
                self._my_chain_tiles.add((px, py))
                self._invalidate_path_cache()
                # Chain complete at real goal (enemy-core-adjacent)
                if len(path) == 0 and not using_intermediate:
                    self._ca_reset()
                    return
                # After building conveyor, also try to move forward
                if len(path) > 0 and path[0][2] == EDGE_CONVEYOR and self._ca_sentinel_target is None:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            if using_intermediate:
                self._invalidate_path_cache()
                return
            self._ca_reset()
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]

        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h)
            # Bridge landed in stop zone → place sentinel at bridge target
            if self._walk_waypoint is not None:
                wx, wy = self._walk_waypoint
                wd = (wx - ex) ** 2 + (wy - ey) ** 2
                if wd <= CONV_ATTACK_STOP_DIST_SQ:
                    self._ca_sentinel_target = (wx, wy)
                    self._walk_waypoint = None
