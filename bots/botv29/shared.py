# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Shared utilities used by multiple bot roles.

Hosts helpers too general to belong to any single role mixin: goal calculation
(ore-based targets + exploration fallback), direction picking, symmetry-based
enemy-core derivation, titanium reserve gating, and the shared
`_execute_build()` dispatch that handles the full "navigate → clear → step off
→ build" sequence for non-walkable buildings (sentinel, gunner, breach,
launcher, barrier, harvester, foundry, splitter).

Public API (SharedBotMixin):
    _ensure_enemy_core(ct)             — if symmetry is known but enemy_core_pos
                                         is not yet set, compute it from the
                                         active symmetry and our core_pos.
    _check_ti_reserve(ct, cost_ti)     — return True if spending `cost_ti`
                                         still leaves the defense reserve
                                         intact (2× (builder-bot + sentinel)
                                         cost, enforced after round 50). Used
                                         before every non-defense build.
    _calculate_goal(ct)                — pick nearest titanium ore tile (or
                                         stealable enemy harvester), else an
                                         exploration waypoint 10 tiles along
                                         init_dir. Writes self.goal,
                                         self._goal_is_ore, self._goal_is_steal.
    _at_map_edge(ct)                   — True if moving in init_dir would leave
                                         the map.
    _least_explored_direction(ct)      — Direction with most unknown tiles on
                                         a 15-tile ray.
    _least_explored_dir(ct)            — same but returns (dx, dy) delta.
    update_goal_check(ct)              — trigger _recalc_goal when near an
                                         exploration goal; bump init_dir to
                                         least-explored if at map edge.
    _execute_build(ct, build_type, tx, ty, build_dir=None, is_defender=False)
        The canonical "build a non-walkable structure" state machine. Handles:
          • dist²>2: A* navigate + road-building while moving.
          • dist²==0 (on target tile): fire if enemy, destroy if friendly, else
            step off + build on the same turn (move and action cooldowns are
            independent).
          • 0<dist²<=2 (adjacent): destroy friendly, walk onto enemy passable,
            give up on enemy impassable, build on empty tile.
        Returns True=built, False=still working, None=A* unreachable.
        `build_type` in {"harvester", "gunner", "sentinel", "breach", "launcher",
        "barrier", "splitter", "foundry"}; dispatch table resolves can_build_*/
        build_*/get_*_cost and whether a direction is required.
    _random_walk(ct)                   — last-resort shuffle movement.

State touched:
    self.goal, self._goal_is_ore, self._goal_is_steal, self._ax_goal_is_ore,
    self.init_dir, self._recalc_goal, self.enemy_core_pos, self.known_symmetry,
    self.unreachable_tiles, self._visited_tiles.

Interactions:
    - _execute_build() calls _astar_harness from navigation.py for movement.
    - _calculate_goal() and _execute_build() read entity_map / terrain_map /
      temp_entity_map maintained by local_map.py.
    - Harvester, harvester_ax, and many attack roles call _calculate_goal or
      _execute_build. The ROLE_DEFENDER role sets is_defender=True to skip the
      Ti reserve check (emergency defense bypasses reserve).
"""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

from cambc import Controller, Direction, EntityType, Position

from pathfinding import dbg
from constants import (
    DIRECTIONS, T_ORE_TI, T_ORE_AX, T_WALL, E_NONE, E_HARVESTER, E_BUILDER_BOT,
    E_BRIDGE, E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_FOUNDRY,
    E_ROAD,
    ENEMY_OFFSET,
    GOAL_ARRIVAL_DIST_SQ,
    RESERVE_ROUND_THRESHOLD, RESERVE_MULTIPLIER,
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION, _ENEMY_TURRETS, _IMPASSABLE_ENTITIES,
    _STATIONARY_IMPASSABLE_ENTITIES,
    _ENEMY_IMPASSABLE_BUILDINGS,
    _ENEMY_PASSABLE, _ENEMY_MARKER,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
)

# Dispatch table: build_type -> (can_build, build, get_cost, needs_direction)
_BUILD_DISPATCH = {
    "harvester": ("can_build_harvester", "build_harvester", "get_harvester_cost", False),
    "gunner":    ("can_build_gunner",    "build_gunner",    "get_gunner_cost",    True),
    "sentinel":  ("can_build_sentinel",  "build_sentinel",  "get_sentinel_cost",  True),
    "breach":    ("can_build_breach",     "build_breach",    "get_breach_cost",    True),
    "launcher":  ("can_build_launcher",   "build_launcher",  "get_launcher_cost",  False),
    "barrier":   ("can_build_barrier",    "build_barrier",   "get_barrier_cost",   False),
    "splitter":  ("can_build_splitter",   "build_splitter",  "get_splitter_cost",  True),
    "foundry":   ("can_build_foundry",    "build_foundry",   "get_foundry_cost",   False),
    # Walkable builds (bot stands ON tile to place). Direction/target handled in
    # a dedicated branch inside _execute_build; these entries exist so
    # _BUILD_DISPATCH[build_type] lookups succeed.
    "conveyor":  ("can_build_conveyor",  "build_conveyor",  "get_conveyor_cost",  True),
    "bridge":    ("can_build_bridge",    "build_bridge",    "get_bridge_cost",    False),
}

# Build types where the bot must stand ON the target tile (not adjacent).
_WALKABLE_BUILD_TYPES = frozenset(("conveyor", "bridge"))

# Entity codes corresponding to a freshly-restored conveyor-family building —
# used by _step_restore_conveyor / _pick_restore_target to notice the target
# has already been rebuilt (by us or someone else).
_CONV_FAMILY_CODES = frozenset((E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_BRIDGE))

if TYPE_CHECKING:
    from typing import Optional


def _ore_has_approach(ox, oy, terrain_map, entity_map, temp_entity_map, map_w, map_h):
    """True if the ore at (ox,oy) has at least one cardinal neighbor a harvester
    could stand on. A cardinal is rejected if it is off-map, WALL, another ore,
    or currently holds a permanent impassable entity or a stationary impassable
    unit (sentinel/gunner/launcher/breach, friendly or enemy). Mobile builder
    bots are tolerated — they may move away.
    """
    for ddx, ddy in _CARDINAL_DELTAS:
        ax, ay = ox + ddx, oy + ddy
        if ax < 0 or ax >= map_w or ay < 0 or ay >= map_h:
            continue
        t = terrain_map.get((ax, ay), 0)
        if t == T_WALL or t == T_ORE_TI or t == T_ORE_AX:
            continue
        ent = entity_map.get((ax, ay), E_NONE)
        if ent in _IMPASSABLE_ENTITIES:
            continue
        if ent in _ENEMY_IMPASSABLE_BUILDINGS:
            continue
        tent = temp_entity_map.get((ax, ay), E_NONE)
        if tent in _STATIONARY_IMPASSABLE_ENTITIES:
            continue
        return True
    return False


class SharedBotMixin:
    """Mixin for shared goal calculation, exploration, and utility methods.

    State touched: goal, _goal_is_ore, _goal_is_steal, _ax_goal_is_ore, init_dir,
        _recalc_goal, enemy_core_pos, known_symmetry, unreachable_tiles,
        _visited_tiles.
    """

    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    conv_reverse: dict
    missing_entities: dict
    dangerous_tiles: dict
    unreachable_tiles: set
    _temp_unreachable_until: dict
    _restore_target: Optional[tuple]
    goal: Optional[tuple]
    _goal_is_ore: bool
    _goal_is_steal: bool
    _ax_goal_is_ore: bool
    init_dir: tuple
    _visited_tiles: set
    _recalc_goal: bool
    core_pos: Optional[object]
    enemy_core_pos: Optional[tuple]
    known_symmetry: int

    def _ensure_enemy_core(self, ct: Controller):
        """Set enemy_core_pos from symmetry if not already known (e.g. from vision)."""
        if self.enemy_core_pos is not None:
            return
        cx, cy = self.core_pos.x, self.core_pos.y
        w, h = ct.get_map_width(), ct.get_map_height()
        if self.known_symmetry == 0:
            return
        sym = self.known_symmetry
        if sym == SYM_ROTATION:
            self.enemy_core_pos = (w - 1 - cx, h - 1 - cy)
        elif sym == SYM_VERTICAL:
            self.enemy_core_pos = (cx, h - 1 - cy)
        elif sym == SYM_HORIZONTAL:
            self.enemy_core_pos = (w - 1 - cx, cy)
        dbg(f"[R{ct.get_current_round()}] enemy_core_pos set via SYMMETRY (sym={sym}): {self.enemy_core_pos}")

    def _is_temp_blocked(self, ct: Controller, xy: tuple) -> bool:
        """True if xy is in the short-term blacklist (e.g. friendly bot on ore).
        Lazily expires entries whose round has passed."""
        exp = self._temp_unreachable_until.get(xy)
        if exp is None:
            return False
        if ct.get_current_round() >= exp:
            del self._temp_unreachable_until[xy]
            return False
        return True

    def _check_ti_reserve(self, ct: Controller, cost_ti: int, discount: float = 0.0) -> bool:
        """Return True if spending cost_ti still leaves the defense reserve intact."""
        current_round = ct.get_current_round()
        if current_round < RESERVE_ROUND_THRESHOLD:
            return True
        ti, _ = ct.get_global_resources()
        bot_ti, _ = ct.get_builder_bot_cost()
        sent_ti, _ = ct.get_sentinel_cost()
        reserve = (RESERVE_MULTIPLIER - discount) * (bot_ti + sent_ti)
        return (ti - cost_ti) >= reserve

    def _calculate_goal(self, ct: Controller):
        """Calculate goal: nearest titanium tile, or extend direction from core outward."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Core-adjacent exclusion zone (12 cardinal tiles around 3x3 core)
        core_adj = set()
        if self.core_pos is not None:
            cx, cy = self.core_pos.x, self.core_pos.y
            for dx in range(-1, 2):
                core_adj.add((cx + dx, cy - 2))
                core_adj.add((cx + dx, cy + 2))
            for dy in range(-1, 2):
                core_adj.add((cx - 2, cy + dy))
                core_adj.add((cx + 2, cy + dy))

        # Check terrain_map for nearest titanium tile
        best = None
        best_dist = float('inf')
        for (tx, ty), t_code in self.terrain_map.items():
            if t_code == T_ORE_TI:
                if (tx, ty) in self.unreachable_tiles:
                    continue
                if self._is_temp_blocked(ct, (tx, ty)):
                    continue
                if (tx, ty) in core_adj:
                    continue
                ent = self.entity_map.get((tx, ty), E_NONE)
                if ent == E_HARVESTER or ent == E_HARVESTER + ENEMY_OFFSET:
                    continue
                if ent == E_BRIDGE or ent == E_CONVEYOR:
                    continue
                if ent in _ENEMY_IMPASSABLE_BUILDINGS:
                    continue
                if self.temp_entity_map.get((tx, ty), E_NONE) == E_BUILDER_BOT:
                    continue
                if not _ore_has_approach(tx, ty, self.terrain_map, self.entity_map,
                                         self.temp_entity_map, map_w, map_h):
                    # No passable cardinal neighbor — ore is walled/turreted in.
                    # Promote to permanent unreachable so future scans skip it.
                    self.unreachable_tiles.add((tx, ty))
                    continue
                dist = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best = (tx, ty)

        # --- Scan for stealable enemy harvesters ---
        steal_best = None
        steal_best_dist = float('inf')
        enemy_harv_code = E_HARVESTER + ENEMY_OFFSET
        for (hx, hy), ent_code in self.entity_map.items():
            if ent_code != enemy_harv_code:
                continue
            # Check cardinal neighbors for turrets and friendly conveyors
            has_turret = False
            has_friendly_conv = False
            reachable = False
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = hx + ddx, hy + ddy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                adj_ent = self.entity_map.get((nx, ny), E_NONE)
                if adj_ent in _ENEMY_TURRETS:
                    has_turret = True
                    break
                if adj_ent == E_CONVEYOR:
                    has_friendly_conv = True
                # Check if at least one cardinal neighbor is passable
                t = self.terrain_map.get((nx, ny), 0)
                if t != T_WALL and (nx, ny) not in self.unreachable_tiles and adj_ent not in _IMPASSABLE_ENTITIES:
                    reachable = True
            if has_turret or has_friendly_conv or not reachable:
                continue
            dist = (hx - pos.x) ** 2 + (hy - pos.y) ** 2
            if dist < steal_best_dist:
                steal_best_dist = dist
                steal_best = (hx, hy)

        # Pick the closer target: ore or steal
        if best is not None and steal_best is not None:
            if steal_best_dist < best_dist:
                self.goal = steal_best
                self._goal_is_ore = True
                self._goal_is_steal = True
            else:
                self.goal = best
                self._goal_is_ore = True
                self._goal_is_steal = False
            return
        if steal_best is not None:
            self.goal = steal_best
            self._goal_is_ore = True
            self._goal_is_steal = True
            return
        if best is not None:
            self.goal = best
            self._goal_is_ore = True
            self._goal_is_steal = False
            return

        # Fallback: extend init_dir from current position outward
        self._calculate_exploration_goal(ct)

    def _calculate_exploration_goal(self, ct: Controller):
        """Pick an exploration waypoint ~10 tiles along init_dir.

        If init_dir is fully-explored or would walk off-map, rotate to the
        least-explored direction first. Writes self.goal only — does NOT
        touch _goal_is_ore / _goal_is_steal, so callers that don't want ore
        targeting (e.g. ax conveyor) can use this safely.
        """
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        dx, dy = self.init_dir
        if dx == 0 and dy == 0:
            dx, dy = 1, 0

        gx, gy = pos.x, pos.y
        n = 0
        all_explored = True
        while True:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                break
            gx, gy = nx, ny
            if (gx, gy) not in self.terrain_map:
                all_explored = False
            n += 1
            if n > 10:
                break

        # Direction fully explored or no room — pick a new one
        if all_explored or n == 0:
            self.init_dir = self._least_explored_dir(ct)
            dx, dy = self.init_dir
            gx, gy = pos.x, pos.y
            n = 0
            while True:
                nx, ny = gx + dx, gy + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    break
                gx, gy = nx, ny
                n += 1
                if n > 10:
                    break

        self.goal = (gx, gy)


    def _at_map_edge(self, ct: Controller):
        """Return True if current position is at the map edge in init_dir direction."""
        pos = ct.get_position()
        dx, dy = self.init_dir
        nx, ny = pos.x + dx, pos.y + dy
        return nx < 0 or nx >= ct.get_map_width() or ny < 0 or ny >= ct.get_map_height()

    def _least_explored_direction(self, ct: Controller):
        """Return the Direction with the most unexplored tiles along a 15-tile ray."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        terrain_map = self.terrain_map
        best_count = -1
        best_dirs = []
        for d in DIRECTIONS:
            dx, dy = d.delta()
            count = 0
            x, y = pos.x, pos.y
            for _ in range(15):
                x += dx
                y += dy
                if x < 0 or x >= map_w or y < 0 or y >= map_h:
                    break
                if (x, y) not in terrain_map:
                    count += 1
            if count > best_count:
                best_count = count
                best_dirs = [d]
            elif count == best_count:
                best_dirs.append(d)
        return random.choice(best_dirs)

    def _least_explored_dir(self, ct: Controller):
        """Return the direction delta with the most unexplored tiles along a 15-tile ray."""
        return self._least_explored_direction(ct).delta()

    def update_goal_check(self, ct: Controller):
        # If we are in distance^2 16 of the goal and the goal is not ore, we recalculate the goal as in our exploring algorithm.
        # TODO : Also checks if goal was ore and we are near ore. then we execute build ore and change state to
        if self.goal is None:
            return
        pos = ct.get_position()
        goal_x, goal_y = self.goal
        dist_sq = (pos.x - goal_x) ** 2 + (pos.y - goal_y) ** 2
        if dist_sq <= GOAL_ARRIVAL_DIST_SQ and not self._goal_is_ore and not self._ax_goal_is_ore:
            if self._at_map_edge(ct):
                # Hit the edge — pick least-explored direction
                self.init_dir = self._least_explored_dir(ct)
            # Otherwise keep init_dir, just recalculate next intermediate goal
            self._recalc_goal = True


        '''
        if dist_sq >= 225:
            # Then store the final goal . and calculate an intermediate goal at distance square 100 from us.
            # TODO : Add logic to change goal optimally
            self._recalc_goal = True
        '''


    def _execute_build(self, ct: Controller, build_type: str, tx: int, ty: int,
                            build_dir=None, is_defender: bool = False,
                            bridge_target=None):
        """Navigate to (tx,ty), clear obstacles, and place a building.

        Handles both non-walkable builds (build from adjacent tile; bot steps
        off if standing on target) and walkable builds ("conveyor", "bridge":
        bot must stand ON target tile to place).

        Returns:
            True  — building placed successfully this round
            False — still working (moving, firing, waiting), caller should return
            None  — failed (A* unreachable or blocked)
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        dist_sq = (px - tx) ** 2 + (py - ty) ** 2
        target_pos = Position(tx, ty)

        # Resolve build functions from dispatch table
        can_name, build_name, cost_name, needs_dir = _BUILD_DISPATCH[build_type]
        cost_ti, cost_ax = getattr(ct, cost_name)()

        def _can_afford():
            if not is_defender and not self._check_ti_reserve(ct, cost_ti):
                return False
            ti, ax = ct.get_global_resources()
            return ti >= cost_ti and ax >= cost_ax

        def _try_build():
            """Attempt the build action on target_pos. Returns True if built."""
            if ct.get_action_cooldown() != 0:
                return False
            if not _can_afford():
                return False
            # Walkable builds have special second-arg semantics.
            if build_type == "bridge":
                if bridge_target is None:
                    return False
                bt = Position(bridge_target[0], bridge_target[1])
                if ct.can_build_bridge(target_pos, bt):
                    ct.build_bridge(target_pos, bt)
                    return True
                return False
            if needs_dir:
                if getattr(ct, can_name)(target_pos, build_dir):
                    getattr(ct, build_name)(target_pos, build_dir)
                    return True
            else:
                if getattr(ct, can_name)(target_pos):
                    getattr(ct, build_name)(target_pos)
                    return True
            return False

        ent = self.entity_map.get((tx, ty), E_NONE)

        # ── WALKABLE BUILDS (conveyor, bridge): stand on the tile, then build ──
        if build_type in _WALKABLE_BUILD_TYPES:
            # Already the correct building? caller's pre-check should catch this,
            # but belt-and-braces: conveyor-family present → done.
            if ent in _CONV_FAMILY_CODES:
                return True
            # Not yet on the tile → A* toward it (allow stepping onto target).
            if dist_sq > 0:
                map_w = ct.get_map_width()
                map_h = ct.get_map_height()
                nxt = self._astar_harness(px, py, tx, ty,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt is False:
                    return False
                if nxt is None:
                    return None
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                road_ti, _ = ct.get_road_cost()
                # Don't lay a road on the target itself if we're about to build
                # a conveyor/bridge there.
                if (nxt[0], nxt[1]) != (tx, ty):
                    if (is_defender or self._check_ti_reserve(ct, road_ti)) and ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                return False

            # dist_sq == 0 — standing on target tile.
            # Enemy building → fire.
            if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                if ct.can_fire(target_pos):
                    ct.fire(target_pos)
                return False
            # Friendly building occupying the tile → destroy (road/barrier/etc.).
            if E_NONE < ent < ENEMY_OFFSET and ent != E_ROAD:
                # E_ROAD is compatible with conveyor build — skip destroy.
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                return False
            # Tile clear (empty, road, or enemy marker) → build.
            if _try_build():
                return True
            return False

        # ── CASE 1: dist² > 2 — not adjacent, navigate toward target ──
        if dist_sq > 2:
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()
            nxt = self._astar_harness(px, py, tx, ty,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt is False:
                return False  # A* budget exhausted, resume next round
            if nxt is None:
                return None   # unreachable
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if (is_defender or self._check_ti_reserve(ct, road_ti)) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return False

        # ── CASE 2: dist² == 0 — standing ON the target tile ──
        if dist_sq == 0:
            # 2a: enemy building present (not enemy marker) → fire at it
            if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                if ct.can_fire(target_pos):
                    ct.fire(target_pos)
                return False

            # 2b: friendly building on tile we're standing on → destroy it first
            if E_NONE < ent < ENEMY_OFFSET:
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                else:
                    return False

            # 2c: tile clear (or enemy marker) → step off + build same turn
            if ct.get_action_cooldown() != 0 or not _can_afford():
                return False  # wait for cooldown / funds
            for d in DIRECTIONS:
                if ct.can_move(d):
                    ct.move(d)
                    # Build on the tile we just left (same turn — independent cooldowns)
                    if _try_build():
                        return True
                    return False  # moved off but can_build failed; adjacent next round
            return False  # can't move anywhere, stuck

        # ── CASE 3: 0 < dist² ≤ 2 — adjacent to target ──

        # Enemy marker → can build over, treat as empty
        if ent == _ENEMY_MARKER:
            ent = E_NONE

        # 3a: friendly building → destroy then build (same turn, only if affordable)
        if E_NONE < ent < ENEMY_OFFSET:
            if not _can_afford():
                return False  # don't destroy unless we can afford the build
            if ct.can_destroy(target_pos):
                ct.destroy(target_pos)
            if _try_build():
                return True
            return False

        # 3b: enemy passable → walk onto it (fire from on top next round)
        if ent in _ENEMY_PASSABLE:
            move_dir = pos.direction_to(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return False

        # 3c: enemy impassable → can't walk on, can't fire from adjacent
        if ent >= ENEMY_OFFSET:
            self.unreachable_tiles.add((tx, ty))
            return None  # unreachable, caller should retarget

        # 3d: empty tile → build
        if _try_build():
            return True
        return False  # waiting for funds / cooldown

    # ------------------------------------------------------------------
    # Missing-conveyor restoration (ODEF / Defender / Harvester)
    # ------------------------------------------------------------------

    def _pick_restore_target(self, ct: Controller):
        """Scan self.missing_entities, pick the nearest tile that is currently
        fed, not blocked, and not already restored. Sets self._restore_target
        on success.

        Returns True if a target was chosen, False otherwise. Prunes stale
        entries (already rebuilt, or fed==None i.e. upstream also gone) as it
        scans.
        """
        missing = self.missing_entities
        if not missing:
            return False
        pos = ct.get_position()
        px, py = pos.x, pos.y
        best = None
        best_dist = None
        to_pop = []
        for key, info in missing.items():
            tx, ty = key
            # Previously failed for this bot (A* unreachable) → skip.
            if key in self.unreachable_tiles:
                continue
            ent = self.entity_map.get(key, E_NONE)
            # Any friendly entity other than road → drop (already restored or
            # tile repurposed for another structure).
            if E_NONE < ent < ENEMY_OFFSET and ent != E_ROAD:
                to_pop.append(key)
                continue
            # Blocked by an impassable entity / enemy building / builder bot.
            if ent in _IMPASSABLE_ENTITIES or ent in _ENEMY_IMPASSABLE_BUILDINGS:
                continue
            if self.temp_entity_map.get(key, E_NONE) == E_BUILDER_BOT:
                continue
            fed = self.is_feeded(tx, ty)
            if fed is True:
                d = (tx - px) * (tx - px) + (ty - py) * (ty - py)
                if best is None or d < best_dist:
                    best = info
                    best_dist = d
            elif fed is None:
                # Definitely not fed any more → drop the entry.
                to_pop.append(key)
            # fed is False (unknown cardinals) → leave entry, skip this scan.
        for k in to_pop:
            missing.pop(k, None)
        if best is None:
            return False
        self._restore_target = best
        return True

    def _step_restore_conveyor(self, ct: Controller, is_defender: bool = False):
        """Advance one round of missing-conveyor restoration.

        Reads self._restore_target (set by _pick_restore_target). Returns:
            True  — tile restored (or already restored); caller clears phase.
            False — still working this round; caller returns.
            None  — aborted (fed gone, impassable blocker, unreachable);
                    caller clears phase and resumes normal work.
        """
        info = self._restore_target
        if info is None:
            return True
        tx, ty, etype, direction, bridge_target = info
        key = (tx, ty)

        # 1) Any friendly entity other than road → treat as resolved (restored
        # or tile repurposed); drop from missing list.
        ent = self.entity_map.get(key, E_NONE)
        if E_NONE < ent < ENEMY_OFFSET and ent != E_ROAD:
            self.missing_entities.pop(key, None)
            self._restore_target = None
            return True

        # 2) Blocked by impassable entity or builder bot → abort.
        if ent in _IMPASSABLE_ENTITIES or ent in _ENEMY_IMPASSABLE_BUILDINGS:
            self._restore_target = None
            return None
        if self.temp_entity_map.get(key, E_NONE) == E_BUILDER_BOT:
            # Exception: if WE are standing on the tile, that's expected.
            pos = ct.get_position()
            if (pos.x, pos.y) != key:
                self._restore_target = None
                return None

        # 3) Feed check.
        fed = self.is_feeded(tx, ty)
        if fed is None:
            self.missing_entities.pop(key, None)
            self._restore_target = None
            return None
        if fed is False:
            # Unknown upstream — can't conclude yet, bail this attempt.
            self._restore_target = None
            return None

        # 4) Build. Splitter/armoured-conveyor/conveyor → "conveyor"; bridge → "bridge".
        if etype is EntityType.BRIDGE:
            btype = "bridge"
        else:
            btype = "conveyor"
        result = self._execute_build(ct, btype, tx, ty,
                                     build_dir=direction,
                                     is_defender=is_defender,
                                     bridge_target=bridge_target)
        if result is True:
            self.missing_entities.pop(key, None)
            self._restore_target = None
            return True
        if result is None:
            # A* unreachable or can't place — remember per-bot so we don't
            # re-pick this tile every round. Another bot with a different
            # unreachable_tiles set can still try.
            self.unreachable_tiles.add(key)
            self._restore_target = None
            return None
        return False

    def walk_toward(self, ct: Controller, tx: int, ty: int, *,
                    target_is_e_core: bool = False,
                    clear_visited: bool = False,
                    direct_walk_fallback: bool = False,
                    is_defender: bool = False,
                    strict_goal: bool = False,
                    reserve_discount: float = 0.0):
        """Shared movement API: one A* step toward (tx, ty).

        Returns the `_try_move_step` tri-state:
            True  — moved this round
            False — waiting (A* computing, barrier broken, cooldown, Ti short)
            None  — A* failed and no fallback consumed it

        Options:
            target_is_e_core: pass through to `_astar_harness`; (tx, ty)
                ignored in favour of the enemy-core staging ring.
            clear_visited: clear `self._visited_tiles` first (defenders /
                patrol bots don't explore — visited rejection hurts them).
            direct_walk_fallback: on A* `None`, try a one-step direct walk
                toward (tx, ty) before giving up.
            is_defender: reserved for future reserve bypass; currently unused
                at this level (emergency builds bypass reserve inside
                `_execute_build`).
        """
        if clear_visited:
            self._visited_tiles.clear()

        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map,
                                  strict_goal=strict_goal,
                                  target_is_e_core=target_is_e_core)
        result = self._try_move_step(ct, nxt, reserve_discount=reserve_discount)
        if result is None and direct_walk_fallback:
            # --- Fallback: step one tile directly toward (tx, ty) ---
            target_pos = Position(tx, ty)
            move_dir = pos.direction_to(target_pos)
            if move_dir == Direction.CENTRE:
                result = None
            else:
                adj = pos.add(move_dir)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti, discount=reserve_discount) and ct.can_build_road(adj):
                    ct.build_road(adj)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                    result = True
                else:
                    result = False

        # --- Restore a barrier this bot broke earlier, once stepped off it ---
        if self._broken_barrier_pos is not None:
            bx, by = self._broken_barrier_pos
            cur = ct.get_position()
            if (cur.x, cur.y) != (bx, by):
                build_result = self._execute_build(ct, "barrier", bx, by,
                                                    is_defender=is_defender)
                if build_result is True:
                    self._broken_barrier_pos = None
                elif build_result is None:
                    # Unreachable / gave up — move forward, stop retrying.
                    self._broken_barrier_pos = None
                else:
                    # False: still waiting — caller should re-enter next round.
                    if result is True:
                        result = False
        return result

    def _find_damaged_friendly_buildings(self, ct: Controller):
        """Scan vision for friendly buildings with HP below max.

        Returns a list of (x, y) tuples for damaged friendly buildings within
        the bot's vision radius, sorted nearest-first. Empty list if none.
        """
        my_team = ct.get_team()
        pos = ct.get_position()
        results = []
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            if ct.get_hp(bid) >= ct.get_max_hp(bid):
                continue
            bpos = ct.get_position(bid)
            d = (bpos.x - pos.x) ** 2 + (bpos.y - pos.y) ** 2
            results.append((d, bpos.x, bpos.y))
        results.sort()
        return [(x, y) for _d, x, y in results]

    # ------------------------------------------------------------------
    # Feed detection
    # ------------------------------------------------------------------

    def _feed_directions(self, tx: int, ty: int) -> set:
        """Cardinal Directions from (tx,ty) toward any tile that would feed
        ammo into a turret placed here — friendly/enemy conveyor, splitter,
        armoured conveyor, bridge pointed at (tx,ty), or an adjacent
        harvester/foundry. Used to avoid aiming a sentinel back along its
        own ammo feed."""
        feeds: set = set()
        sources = self.conv_reverse.get((tx, ty), ())
        for (sx, sy) in sources:
            dx, dy = sx - tx, sy - ty
            if (dx, dy) in _DELTA_TO_DIRECTION:
                feeds.add(_DELTA_TO_DIRECTION[(dx, dy)])
        for (dx, dy) in _CARDINAL_DELTAS:
            nx, ny = tx + dx, ty + dy
            ent = self.entity_map.get((nx, ny), E_NONE)
            base = ent - ENEMY_OFFSET if ent >= ENEMY_OFFSET else ent
            if base == E_HARVESTER or base == E_FOUNDRY:
                d = _DELTA_TO_DIRECTION.get((dx, dy))
                if d is not None:
                    feeds.add(d)
        return feeds

    def is_feeded(self, x: int, y: int):
        """Return whether tile (x, y) is fed by any resource producer.

        Returns:
            True  — at least one cardinal neighbor is a conveyor/splitter/
                    armoured-conveyor pointing at (x,y), a bridge targeting
                    (x,y), a harvester, or a foundry (friendly or enemy).
            None  — all 4 cardinals are known and none feed this tile.
            False — at least one cardinal is unknown (not yet in terrain_map),
                    so we cannot conclude.
        """
        # conv_reverse already captures any conveyor/splitter/armoured/bridge
        # pointing at (x,y) — including bridges from non-cardinal distances.
        if self.conv_reverse.get((x, y)):
            return True

        entity_map = self.entity_map
        terrain_map = self.terrain_map
        unknown = False
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = x + dx, y + dy
            if (nx, ny) not in terrain_map:
                unknown = True
                continue
            ent = entity_map.get((nx, ny), E_NONE)
            base = ent - ENEMY_OFFSET if ent >= ENEMY_OFFSET else ent
            if base == E_HARVESTER or base == E_FOUNDRY:
                return True
        if unknown:
            return False
        return None

    # ------------------------------------------------------------------
    # Turret danger tracking
    # ------------------------------------------------------------------

    def _cover_tiles(self, ct: Controller, building_id: int, turret_type, direction):
        """Record every tile the turret at building_id can attack into
        self.dangerous_tiles, stamped with the current round. Returns the set
        of covered (x, y) tuples.

        For directional (ammo-based) turrets — gunner, sentinel, breach — the
        tile must be fed (or surroundings unknown) for the turret to actually
        fire. If is_feeded() returns None (all cardinals known and nothing
        feeds it), we skip marking tiles as dangerous. Launchers don't use
        ammo and are always considered dangerous.
        """
        pos = ct.get_position(building_id)
        if turret_type is not EntityType.LAUNCHER:
            if self.is_feeded(pos.x, pos.y) is None:
                return set()
        rnd = ct.get_current_round()
        tiles = ct.get_attackable_tiles_from(pos, direction, turret_type)
        covered = set()
        for t in tiles:
            xy = (t.x, t.y)
            covered.add(xy)
            self.dangerous_tiles[xy] = rnd
        return covered

    def _mark_gunner_danger(self, ct: Controller, building_id: int):
        d = ct.get_direction(building_id)
        return self._cover_tiles(ct, building_id, EntityType.GUNNER, d)

    def _mark_sentinel_danger(self, ct: Controller, building_id: int):
        d = ct.get_direction(building_id)
        return self._cover_tiles(ct, building_id, EntityType.SENTINEL, d)

    def _mark_breach_danger(self, ct: Controller, building_id: int):
        d = ct.get_direction(building_id)
        return self._cover_tiles(ct, building_id, EntityType.BREACH, d)

    def _mark_launcher_danger(self, ct: Controller, building_id: int):
        # Launchers have no facing; direction arg is ignored by the engine.
        return self._cover_tiles(ct, building_id, EntityType.LAUNCHER, Direction.NORTH)

    def _random_walk(self, ct: Controller):
        """Simple random walk — placeholder for real role logic."""
        move_dir = random.choice(DIRECTIONS)
        move_pos = ct.get_position().add(move_dir)
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
