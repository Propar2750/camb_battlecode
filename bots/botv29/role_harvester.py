# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Harvester mixin: the primary titanium economy loop.

The harvester is the most complex role in the bot. Each harvester cycles through:
    1. EXPLORATION        — A* outward from core along `init_dir` (rotated to
                             least-explored direction when stuck) looking for
                             titanium ore tiles, OR steal-worthy enemy harvesters.
    2. APPROACH ORE       — once `self._goal_is_ore` is set (by
                             SharedBotMixin._calculate_goal), path to a cardinal
                             neighbor of the ore tile.
    3. BUILD HARVESTER    — step onto the cardinal neighbor, fire/destroy any
                             blocker on the ore, then `ct.build_harvester(ore_pos)`.
                             Flips self._conveyor_mode=True.
    4. CONVEYOR CHAIN     — `_run_conveyor_build()` runs conveyor A* (cardinal +
                             bridge edges) from harvester back to any core-
                             adjacent tile, OR merges into an existing friendly
                             conveyor chain. Uses intermediate-waypoint
                             sub-planning for long paths.
    5. RESET              — `_reset_conveyor_state()` clears chain state and
                             goes back to step 1.

Opportunistic heals: at the top of each tick, if a damaged friendly is in
dist²<=13, delegate this round to DefenderMixin._run_defender.

Role-switching side effect: during conveyor chain building, if a planned
conveyor tile is 4× closer to the enemy core than to our core, the harvester
switches itself to ROLE_CONVEYOR_ATTACK and resets conveyor state — the chain
is now attacking the enemy's resource flow, not supplying us.

Public API (HarvesterMixin):
    _run_harvester(ct)              — main dispatch from main.run() for ROLE_HARVESTER.
    _run_conveyor_build(ct)         — sub-state-machine for chain building.

Phase helpers (prefixed _conv_ or _walk_):
    _conv_navigate_to_start(ct,...)        — walk to optimal first chain tile.
    _conv_plan_from_harvester(ct,...)      — one-shot plan conveyor_astar from
                                              the harvester tile to pick start.
    _conv_walk_to_waypoint(ct,...)         — after building a bridge, walk onto
                                              its target tile. If stuck,
                                              "retreat" → "destroy" (bridge) →
                                              "place_sentinel" (defensive
                                              sentinel on the former bridge tile).
    _advance_to_next(ct,pos,step,...)      — cardinal conveyor step execution.
    _execute_bridge_step(ct,pos,step,...)  — bridge-edge step execution.

Helpers:
    _reset_conveyor_state()                — zero chain state; does NOT clear
                                              _bad_merge_edges (see inline note;
                                              clearing causes infinite loops).
    _invalidate_path_cache(clear_astar)    — discard cached path after position
                                              change or direction-conflict detection.
    _is_foreign_conveyor(x,y)              — tile has conveyor/bridge not built
                                              by this bot this chain.
    _handle_auto_merge(px,py)              — detect standing on another bot's
                                              chain → merge & finish.
    _compute_intermediate_goals(...)       — generate waypoint set for long
                                              conveyor paths (>CONV_INTERMEDIATE_MANHATTAN).

State on self (per-harvester):
    # --- Exploration
    goal, _goal_is_ore, _goal_is_steal, init_dir, _stuck_pos, _stuck_count,
    _visited_tiles, _recalc_goal, unreachable_tiles, forbidden_tiles.
    # --- Conveyor chain
    _conveyor_mode (True while in step 4), _conveyor_path (cached conveyor_astar
    output), _conveyor_cache_pos (position when path was computed),
    _is_merge_chain, _my_chain_tiles (tiles this bot built this chain),
    _my_bridge_tiles, _bad_merge_edges (rejected merge attempts), _conv_stuck_count,
    _harvester_pos (most recent build for initial conveyor_astar call),
    _conv_start_tile (optimal first tile next to harvester).
    # --- Bridge walk sub-state machine
    _walk_phase ("walk"|"retreat"|"destroy"|"place_sentinel"|None),
    _walk_waypoint, _bridge_retreat_pos, _walk_stuck_pos, _walk_stuck_count,
    _walk_sentinel_stepoff.
    # --- A* resume
    _astar_saved, _conv_astar_saved, _intermediate_goal, _using_intermediate.

Interactions:
    - Calls _astar_harness (navigation.py) and conveyor_astar (pathfinding.py).
    - Uses SharedBotMixin._calculate_goal, _execute_build, _check_ti_reserve.
    - Delegates to DefenderMixin for opportunistic heals (self._def_phase drive).
    - Ax-harvester role (role_harvester_ax.py) calls _run_conveyor_build and
      the same phase helpers for its own conveyor chain.
    - Conveyor-attack role (role_conveyor_attack.py) reuses _conv_walk_to_waypoint
      and _compute_intermediate_goals.
    - May flip self.role mid-run to ROLE_CONVEYOR_ATTACK when a planned
      conveyor tile is much closer to enemy core than ours.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import (
    DIRECTIONS,
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION, _CONV_IMPASSABLE,
    _ENEMY_IMPASSABLE_BUILDINGS, _ENEMY_PASSABLE, _IMPASSABLE_ENTITIES,
    _STATIONARY_IMPASSABLE_ENTITIES,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    T_UNKNOWN, T_WALL, T_ORE_TI, T_ORE_AX,
    E_NONE, E_BUILDER_BOT, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_BRIDGE, E_ROAD, E_HARVESTER, E_MARKER, E_BARRIER,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER, E_FOUNDRY, E_SPLITTER,
    ENEMY_OFFSET,
    CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES,
    ROLE_CONVEYOR_ATTACK, ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER, ROLE_AX_CONVEYOR,
    OPP_AX_ROUND_THRESHOLD, OPP_AX_TI_THRESHOLD,
)
from pathfinding import conveyor_astar, _get_core_adjacent_goals

if TYPE_CHECKING:
    from typing import Optional


class HarvesterMixin:
    """Mixin for harvester role: explore -> build harvester on ore -> conveyor back to core.

    State layout: see module docstring.
    Entry point: _run_harvester. Sub-state-machine entry: _run_conveyor_build
    (active when self._conveyor_mode is True).
    """

    core_pos: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    goal: Optional[tuple]
    _goal_is_ore: bool
    _goal_is_steal: bool
    _conveyor_mode: bool
    _stuck_pos: Optional[tuple]
    _stuck_count: int
    _recalc_goal: bool
    _visited_tiles: set
    _intermediate_goal: Optional[tuple]
    _astar_saved: Optional[tuple]
    _my_bridge_tiles: set
    _conveyor_path: Optional[list]
    _conveyor_cache_pos: Optional[tuple]
    _using_intermediate: bool
    _conv_astar_saved: Optional[tuple]
    _is_merge_chain: bool
    _my_chain_tiles: set
    _conv_stuck_count: int
    _walk_waypoint: Optional[tuple]
    _walk_phase: Optional[str]
    _bridge_retreat_pos: Optional[tuple]
    _walk_stuck_pos: Optional[tuple]
    _walk_stuck_count: int
    _walk_sentinel_stepoff: Optional[tuple]
    _harvester_pos: Optional[tuple]
    _conv_start_tile: Optional[tuple]
    unreachable_tiles: set
    forbidden_tiles: set
    init_dir: tuple
    known_symmetry: int
    bulletin_tile: Optional[Position]
    enemy_core_pos: Optional[tuple]
    _barrier_phase: object
    _barrier_ore_pos: Optional[tuple]
    _barrier_conv_tile: Optional[tuple]
    _barrier_remaining: list
    _barrier_bot_wait: dict
    _barrier_launcher_tile: Optional[tuple]

    # Entities that should NOT be destroyed on a barrier target tile.
    _BARRIER_SKIP_FRIENDLY = frozenset((
        E_BARRIER, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_BRIDGE, E_SPLITTER,
        E_HARVESTER, E_FOUNDRY, E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    ))

    # ------------------------------------------------------------------
    # Enemy core
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _reset_conveyor_state(self):
        """Reset all conveyor-building state and schedule goal recalculation."""
        # Hook for role-specific state to snapshot chain tiles before they get cleared.
        hook = getattr(self, "_on_conveyor_reset", None)
        if hook is not None:
            hook()
        self._conveyor_mode = False
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        self._is_merge_chain = False
        self._my_chain_tiles = set()
        # NOTE: _bad_merge_edges is intentionally NOT cleared here.
        # Clearing it causes an infinite loop: bot forgets the bad merge,
        # rediscovers the same path, hits the same merge, resets, repeats.
        # _bad_merge_edges is cleared when a NEW harvester chain starts (lines 238, 262).
        self._my_bridge_tiles = set()
        self._forbidden_merge_tiles = set()
        self._walk_waypoint = None
        self._walk_phase = None
        self._bridge_retreat_pos = None
        self._walk_stuck_pos = None
        self._walk_stuck_count = 0
        self._walk_sentinel_stepoff = None
        self._harvester_pos = None
        self._conv_start_tile = None
        self._recalc_goal = True
        self._goal_is_ore = False

    def _invalidate_path_cache(self, clear_astar: bool = False):
        """Clear cached conveyor path so it's recomputed next round."""
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        if clear_astar:
            self._conv_astar_saved = None

    def _is_foreign_conveyor(self, x: int, y: int) -> bool:
        """Check if tile has a conveyor/bridge not built by this bot in the current chain.
        Tiles in self._forbidden_merge_tiles are treated as non-foreign so the
        auto-merge short-circuits don't latch onto a caller-forbidden network
        (e.g. axc chain_back must not merge into the bot's own Ti chain)."""
        if (x, y) in getattr(self, "_forbidden_merge_tiles", ()):
            return False
        ent = self.entity_map.get((x, y), E_NONE)
        return (ent in (E_CONVEYOR, E_BRIDGE)
                and (x, y) not in self._my_chain_tiles
                and (x, y) not in self._my_bridge_tiles)

    def _handle_auto_merge(self, px: int, py: int) -> bool:
        """Check if standing on a foreign conveyor/bridge and trigger auto-merge.
        Returns True if auto-merge was triggered (caller should return)."""
        if not self._is_foreign_conveyor(px, py):
            return False
        if not self._my_chain_tiles and not self._my_bridge_tiles:
            self._reset_conveyor_state()
            return True
        for ddx, ddy in _CARDINAL_DELTAS:
            if (px + ddx, py + ddy) in self._my_chain_tiles or (px + ddx, py + ddy) in self._my_bridge_tiles:
                self._reset_conveyor_state()
                return True
        return False

    def _axionite_nearby(self, ct: Controller, ore_x: int, ore_y: int) -> bool:
        """Return True if a viable (Ti, Ax, foundry) triple exists within
        dist_sq <= 121 of the bot's current position. Tells the harvester to
        defer this Ti tile so a future ax-conveyor run can pair it with the ax."""
        pos = ct.get_position()
        return self._axc_has_nearby_pair_and_foundry(ct, pos.x, pos.y, max_dist_sq=121)

    def _compute_intermediate_goals(self, origin_x: int, origin_y: int,
                                     cx: int, cy: int,
                                     map_w: int, map_h: int,
                                     threshold: int, step_tiles: int) -> tuple:
        """Compute intermediate goal tiles for long-distance conveyor paths.
        Returns (goal_set, using_intermediate)."""
        manhattan = abs(origin_x - cx) + abs(origin_y - cy)
        if manhattan <= threshold:
            return (set(), False)
        dx = cx - origin_x
        dy = cy - origin_y
        mag = max(abs(dx), abs(dy), 1)
        int_x = origin_x + round(dx * step_tiles / mag)
        int_y = origin_y + round(dy * step_tiles / mag)
        # TODO : Fallback intermediate
        temp_goals = set()
        for ddx in range(-2, 3):
            for ddy in range(-2, 3):
                tx, ty = int_x + ddx, int_y + ddy
                if 0 <= tx < map_w and 0 <= ty < map_h:
                    t = self.terrain_map.get((tx, ty), T_UNKNOWN)
                    if t == T_WALL:
                        continue
                    e = self.entity_map.get((tx, ty), E_NONE)
                    if e in _CONV_IMPASSABLE:
                        continue
                    if (tx, ty) in self.forbidden_tiles:
                        continue
                    temp_goals.add((tx, ty))
        return (temp_goals, bool(temp_goals))

    # ------------------------------------------------------------------
    # Barrier protection phase — place barriers around ore before harvester
    # ------------------------------------------------------------------

    def _barrier_abort_for_enemy_on_ore(self, ct: Controller, ore_x: int, ore_y: int, ent: int):
        """Abort barrier phase because an impassable enemy occupies the ore.
        Enemy harvester → flip to steal (main _run_harvester picks it up);
        anything else → mark ore unreachable and recalc."""
        self._barrier_phase = False
        self._barrier_conv_tile = None
        self._barrier_remaining = []
        self._barrier_bot_wait = {}
        self._barrier_launcher_tile = None
        self._invalidate_path_cache(clear_astar=True)
        if ent == E_HARVESTER + ENEMY_OFFSET:
            self.goal = (ore_x, ore_y)
            self._goal_is_ore = True
            self._goal_is_steal = True
            self._recalc_goal = False
            print(f"[BARRIER R{ct.get_current_round()}] abort: STEAL enemy harvester at ore=({ore_x},{ore_y})")
        else:
            self.unreachable_tiles.add((ore_x, ore_y))
            self._goal_is_ore = False
            self._goal_is_steal = False
            self._recalc_goal = True
            print(f"[BARRIER R{ct.get_current_round()}] abort: impassable enemy ent={ent} on ore=({ore_x},{ore_y}) -> unreachable+recalc")

    def _enter_barrier_phase(self, ct: Controller, ore_x: int, ore_y: int):
        """Enter barrier placement phase. Bot must be cardinally adjacent to ore.
        Phase flow: plan → walk_to_ore → place barriers → build harvester."""
        self._barrier_phase = "plan"
        self._barrier_ore_pos = (ore_x, ore_y)
        self._barrier_conv_tile = None
        self._barrier_remaining = []
        self._barrier_bot_wait = {}
        self._barrier_launcher_tile = None
        print(f"[BARRIER R{ct.get_current_round()}] ENTER ore=({ore_x},{ore_y}) -> phase=plan")

    def _run_barrier_phase(self, ct: Controller) -> bool:
        """Barrier protection state machine.
        Sub-phases:
          "plan"        -- BEFORE stepping on ore: pick conv_tile via automerge
                            scan or conveyor A* from ore coords; compute the
                            cardinal-neighbor barrier list.
          "walk_to_ore" -- ensure ore tile is walkable (road, destroy barrier if present), walk onto it
          "place"       -- bot is on ore; place barriers on other cardinals
          "build"       -- step off onto conv_tile via _conv_navigate_to_start, build harvester
        Returns True if phase is still active (caller should return)."""
        if not self._barrier_phase:
            return False

        pos = ct.get_position()
        px, py = pos.x, pos.y
        ore_x, ore_y = self._barrier_ore_pos
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # ==============================================================
        # SUB-PHASE 0: Plan conv_tile and barrier list BEFORE moving onto ore
        # ==============================================================
        if self._barrier_phase == "plan":
            # --- Automerge check: is any friendly conveyor/bridge already cardinal to ore? ---
            automerge_tile = None
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = ore_x + ddx, ore_y + ddy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                ent_adj = self.entity_map.get((nx, ny), E_NONE)
                if ent_adj in (E_CONVEYOR, E_BRIDGE):
                    automerge_tile = (nx, ny)
                    break

            conv_tile = None
            if automerge_tile is not None:
                conv_tile = automerge_tile
                print(f"[BARRIER R{ct.get_current_round()}] plan: AUTOMERGE detected ore=({ore_x},{ore_y}) conv_tile={conv_tile}")
            else:
                # --- Conveyor A* from bot's current staging tile (NOT from the
                # ore). The staging tile is the cardinal-adj square the bot is
                # standing on right now; it will be the first conveyor/bridge
                # source in the chain. Running A* from the ore was wrong: when
                # the ore is surrounded by walls/other-ores/harvesters, A*
                # picks a bridge whose source is the ore itself — which is
                # invalid because the harvester will occupy that tile. Starting
                # from the staging tile makes bridge-from-start geometrically
                # valid (bridge lives where the bot is standing).
                cx, cy = self.core_pos.x, self.core_pos.y
                goals = _get_core_adjacent_goals(cx, cy, self.terrain_map,
                                                  self.entity_map, map_w, map_h,
                                                  self.forbidden_tiles)
                merge_tiles = set()
                for tile_pos, ent in self.entity_map.items():
                    if ent in (E_CONVEYOR, E_BRIDGE):
                        merge_tiles.add(tile_pos)

                if goals or merge_tiles:
                    int_goals, _ = self._compute_intermediate_goals(
                        px, py, cx, cy, map_w, map_h, 10, 10)
                    use_goals = int_goals if int_goals else goals

                    conv_saved = None
                    if self._conv_astar_saved is not None:
                        if self._conv_astar_saved[0] == (px, py):
                            conv_saved = self._conv_astar_saved[1]
                        else:
                            self._conv_astar_saved = None

                    path, _is_merge = conveyor_astar(
                        px, py, use_goals, self.terrain_map,
                        self.entity_map, map_w, map_h,
                        self.forbidden_tiles, cx, cy,
                        merge_tiles=merge_tiles,
                        saved_state=conv_saved,
                        bad_merge_edges=getattr(self, '_bad_merge_edges', set()),
                        ct=self._current_ct)

                    if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                        self._conv_astar_saved = ((px, py), path)
                        print(f"[BARRIER R{ct.get_current_round()}] plan: RESUME A* from staging=({px},{py})")
                        return True
                    self._conv_astar_saved = None

                    # A* succeeded ⇒ staging tile has a reachable chain. The
                    # staging tile itself is the first chain tile (conv_tile);
                    # path[0] is the next step (cardinal or bridge) from there.
                    if path is not None:
                        conv_tile = (px, py)
                        first_step = path[0] if path else None
                        print(f"[BARRIER R{ct.get_current_round()}] plan: A* from staging=({px},{py}) ore=({ore_x},{ore_y}) conv_tile={conv_tile} first_step={first_step}")

            if conv_tile is None:
                # No viable plan — abandon barrier phase; the regular harvester
                # build path (or _run_conveyor_build) can handle this ore.
                print(f"[BARRIER R{ct.get_current_round()}] plan: ABORT no conveyor plan for ore=({ore_x},{ore_y}) from staging=({px},{py})")
                self._barrier_phase = False
                return False

            self._barrier_conv_tile = conv_tile
            print(f"[HV r{ct.get_current_round()} ({px},{py})] phase=barrier_plan conv_tile={conv_tile} ore=({ore_x},{ore_y})")

            # Build the barrier target list (all cardinals of ore except conv_tile)
            remaining = []
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = ore_x + ddx, ore_y + ddy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                if (nx, ny) == conv_tile:
                    continue
                t = self.terrain_map.get((nx, ny), T_UNKNOWN)
                if t == T_WALL:
                    continue
                remaining.append((nx, ny))

            # Reserve the cardinal neighbor closest to core for a launcher.
            launcher_tile = None
            if self.core_pos is not None and remaining:
                cx, cy = self.core_pos.x, self.core_pos.y
                launcher_tile = min(remaining, key=lambda t: (t[0]-cx)**2 + (t[1]-cy)**2)
                remaining.remove(launcher_tile)
            self._barrier_launcher_tile = launcher_tile
            self._barrier_remaining = remaining
            print(f"[BARRIER R{ct.get_current_round()}] plan: DONE conv_tile={conv_tile} remaining={remaining} launcher_tile={launcher_tile} -> phase=walk_to_ore")
            self._barrier_phase = "walk_to_ore"
            return self._run_barrier_phase(ct)

        # ==============================================================
        # SUB-PHASE 1: Walk onto the ore tile
        # ==============================================================
        if self._barrier_phase == "walk_to_ore":
            if px == ore_x and py == ore_y:
                print(f"[BARRIER R{ct.get_current_round()}] ARRIVED on ore=({ore_x},{ore_y}) -> phase=place")
                self._barrier_phase = "place"
                return self._run_barrier_phase(ct)

            ore_pos = Position(ore_x, ore_y)
            ent_ore = self.entity_map.get((ore_x, ore_y), E_NONE)

            # Enemy entity on ore (not a marker): builder bots can only fire
            # from ON the target tile. Walkable enemies → step onto them.
            # Impassable enemies → abort barrier phase (steal or unreachable).
            if ent_ore >= ENEMY_OFFSET and ent_ore != E_MARKER + ENEMY_OFFSET:
                if ent_ore in _ENEMY_PASSABLE:
                    if px == ore_x and py == ore_y:
                        if ct.can_fire(ore_pos):
                            print(f"[BARRIER R{ct.get_current_round()}] walk_to_ore: FIRE enemy on ore=({ore_x},{ore_y}) ent={ent_ore}")
                            ct.fire(ore_pos)
                        return True
                    move_dir = pos.direction_to(ore_pos)
                    if ct.can_move(move_dir):
                        print(f"[BARRIER R{ct.get_current_round()}] walk_to_ore: STEP onto walkable enemy on ore=({ore_x},{ore_y}) ent={ent_ore}")
                        ct.move(move_dir)
                    return True
                print(f"[BARRIER R{ct.get_current_round()}] walk_to_ore: IMPASSABLE enemy on ore=({ore_x},{ore_y}) ent={ent_ore}")
                self._barrier_abort_for_enemy_on_ore(ct, ore_x, ore_y, ent_ore)
                return False

            # Friendly barrier on ore — destroy it (not walkable)
            if ent_ore == E_BARRIER:
                print(f"[BARRIER R{ct.get_current_round()}] walk_to_ore: DESTROYING friendly barrier on ore=({ore_x},{ore_y})")
                if ct.can_destroy(ore_pos):
                    ct.destroy(ore_pos)
                return True

            # Need a walkable surface on ore — build road if empty
            if ent_ore == E_NONE:
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(ore_pos):
                    print(f"[BARRIER R{ct.get_current_round()}] walk_to_ore: BUILDING road on ore=({ore_x},{ore_y})")
                    ct.build_road(ore_pos)
                else:
                    print(f"[BARRIER R{ct.get_current_round()}] walk_to_ore: WAIT (no road affordable) ore=({ore_x},{ore_y})")
                    return True

            # Ore has a walkable surface (E_ROAD or newly built) — move onto it
            move_dir = pos.direction_to(ore_pos)
            if ct.can_move(move_dir):
                print(f"[BARRIER R{ct.get_current_round()}] walk_to_ore: MOVE from ({px},{py}) -> ore=({ore_x},{ore_y})")
                ct.move(move_dir)
            return True

        # ==============================================================
        # SUB-PHASE 2: Compute conveyor direction + place barriers
        # ==============================================================
        if self._barrier_phase == "place":
            # conv_tile and barrier_remaining were computed in the "plan" phase.
            # This phase only executes the barrier-placement loop.

            # --- Place barriers (bot is on ore, targets are cardinal-adjacent) ---
            while self._barrier_remaining:
                bx, by = self._barrier_remaining[0]
                target_pos = Position(bx, by)
                ent = self.entity_map.get((bx, by), E_NONE)

                if ent == E_BARRIER:
                    print(f"[BARRIER R{ct.get_current_round()}] place: SKIP already barrier at ({bx},{by})")
                    self._barrier_remaining.pop(0)
                    continue
                if ent in self._BARRIER_SKIP_FRIENDLY:
                    print(f"[BARRIER R{ct.get_current_round()}] place: SKIP friendly ent={ent} at ({bx},{by})")
                    self._barrier_remaining.pop(0)
                    continue

                # Another builder bot standing on target
                if self.temp_entity_map.get((bx, by), E_NONE) == E_BUILDER_BOT:
                    # If the bot is on an ore tile, the ore blocks barrier
                    # placement anyway — skip this cardinal permanently.
                    tcode = self.terrain_map.get((bx, by), 0)
                    if tcode in (T_ORE_TI, T_ORE_AX):
                        print(f"[BARRIER R{ct.get_current_round()}] place: SKIP builder bot on ore tile ({bx},{by})")
                        self._barrier_remaining.pop(0)
                        self._barrier_bot_wait.pop((bx, by), None)
                        continue
                    waited = self._barrier_bot_wait.get((bx, by), 0) + 1
                    self._barrier_bot_wait[(bx, by)] = waited
                    if waited >= 10:
                        print(f"[BARRIER R{ct.get_current_round()}] place: SKIP builder bot still on ({bx},{by}) after {waited} rounds")
                        self._barrier_remaining.pop(0)
                        self._barrier_bot_wait.pop((bx, by), None)
                        continue
                    print(f"[BARRIER R{ct.get_current_round()}] place: ROTATE builder bot on ({bx},{by}) (waited={waited})")
                    self._barrier_remaining.append(self._barrier_remaining.pop(0))
                    return True

                if ent == E_ROAD:
                    barrier_ti, _ = ct.get_barrier_cost()
                    if not self._check_ti_reserve(ct, barrier_ti):
                        print(f"[BARRIER R{ct.get_current_round()}] place: WAIT can't afford barrier, skip destroying road at ({bx},{by})")
                        return True
                    print(f"[BARRIER R{ct.get_current_round()}] place: DESTROY road at ({bx},{by}) before barrier")
                    if ct.can_destroy(target_pos):
                        ct.destroy(target_pos)

                elif ent >= ENEMY_OFFSET:
                    enemy_base = ent - ENEMY_OFFSET
                    if enemy_base == E_MARKER:
                        pass  # enemy marker — can build over it
                    elif enemy_base in (E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR,
                                         E_BRIDGE, E_ROAD):
                        # Walkable enemy building — move onto it and fire.
                        if px == bx and py == by:
                            if ct.can_fire(target_pos):
                                ct.fire(target_pos)
                            return True
                        else:
                            move_dir = pos.direction_to(target_pos)
                            if ct.can_move(move_dir):
                                ct.move(move_dir)
                            return True
                    else:
                        # Enemy impassable — can't attack, skip this tile
                        self._barrier_remaining.pop(0)
                        continue

                elif ent != E_NONE:
                    # Some other friendly building — skip
                    self._barrier_remaining.pop(0)
                    continue

                # If we moved off ore to destroy enemy building, step back
                if px != ore_x or py != ore_y:
                    ore_dir = pos.direction_to(Position(ore_x, ore_y))
                    if ct.can_move(ore_dir):
                        ct.move(ore_dir)
                    return True

                barrier_ti, _ = ct.get_barrier_cost()
                if self._check_ti_reserve(ct, barrier_ti) and ct.can_build_barrier(target_pos):
                    print(f"[BARRIER R{ct.get_current_round()}] place: BUILD barrier at ({bx},{by}) (ore=({ore_x},{ore_y}))")
                    ct.build_barrier(target_pos)
                    self._barrier_remaining.pop(0)
                    continue
                else:
                    print(f"[BARRIER R{ct.get_current_round()}] place: WAIT can't build barrier at ({bx},{by}) (reserve/cooldown)")
                    return True

            # Place launcher on the tile reserved for it (closest cardinal to core).
            if self._barrier_launcher_tile is not None:
                lx, ly = self._barrier_launcher_tile
                launcher_pos = Position(lx, ly)
                lent = self.entity_map.get((lx, ly), E_NONE)
                if lent == E_LAUNCHER:
                    print(f"[BARRIER R{ct.get_current_round()}] place: launcher already at ({lx},{ly})")
                    self._barrier_launcher_tile = None
                elif lent in self._BARRIER_SKIP_FRIENDLY:
                    print(f"[BARRIER R{ct.get_current_round()}] place: SKIP launcher — friendly ent={lent} at ({lx},{ly})")
                    self._barrier_launcher_tile = None
                elif lent >= ENEMY_OFFSET and lent != E_MARKER + ENEMY_OFFSET:
                    print(f"[BARRIER R{ct.get_current_round()}] place: SKIP launcher — enemy ent={lent} at ({lx},{ly})")
                    self._barrier_launcher_tile = None
                elif lent == E_ROAD:
                    print(f"[BARRIER R{ct.get_current_round()}] place: DESTROY road at ({lx},{ly}) before launcher")
                    if ct.can_destroy(launcher_pos):
                        ct.destroy(launcher_pos)
                    return True
                else:
                    launch_ti, launch_ax = ct.get_launcher_cost()
                    if self._check_ti_reserve(ct, launch_ti) and ct.can_build_launcher(launcher_pos):
                        print(f"[BARRIER R{ct.get_current_round()}] place: BUILD launcher at ({lx},{ly})")
                        ct.build_launcher(launcher_pos)
                        self._barrier_launcher_tile = None
                    else:
                        print(f"[BARRIER R{ct.get_current_round()}] place: WAIT can't build launcher at ({lx},{ly})")
                        return True

            # All barriers + launcher placed — clear visited tiles so the build sub-phase
            # can navigate back to conv_tile (which was likely visited earlier
            # as the cardinal-adj staging square during approach, which otherwise
            # trips _validate_goal and causes an adjacent-goal detour loop).
            self._visited_tiles.clear()
            print(f"[BARRIER R{ct.get_current_round()}] place: DONE all barriers+launcher placed for ore=({ore_x},{ore_y}) -> phase=build (visited cleared)")
            self._barrier_phase = "build"
            return self._run_barrier_phase(ct)

        # ==============================================================
        # SUB-PHASE 3: Step off onto conveyor tile + build harvester
        # ==============================================================
        if self._barrier_phase == "build":
            # Guard: conv_tile may have become impassable (e.g. another bot
            # built a harvester on it) since the "plan" sub-phase chose it.
            # If we're not already standing on it, abort barrier phase and
            # abandon this ore so the bot re-targets.
            conv_tx, conv_ty = self._barrier_conv_tile
            conv_ent = self.entity_map.get((conv_tx, conv_ty), E_NONE)
            if (conv_tx, conv_ty) != (px, py) and conv_ent in _CONV_IMPASSABLE:
                print(f"[BARRIER R{ct.get_current_round()}] build: ABORT conv_tile={self._barrier_conv_tile} now impassable ent={conv_ent} ore=({ore_x},{ore_y})")
                self.unreachable_tiles.add((ore_x, ore_y))
                self.forbidden_tiles.add((conv_tx, conv_ty))
                self._barrier_phase = False
                self._barrier_conv_tile = None
                self._barrier_remaining = []
                self._barrier_launcher_tile = None
                self._goal_is_ore = False
                self._recalc_goal = True
                self._invalidate_path_cache(clear_astar=True)
                return True
            ore_pos = Position(ore_x, ore_y)
            ent_ore = self.entity_map.get((ore_x, ore_y), E_NONE)

            # Enemy on ore: handle BEFORE _conv_navigate_to_start, otherwise
            # navigate-back would drag the bot off the ore while it's trying
            # to stand on a walkable enemy building to fire.
            if ent_ore >= ENEMY_OFFSET and ent_ore != E_MARKER + ENEMY_OFFSET:
                if ent_ore in _ENEMY_PASSABLE:
                    if px == ore_x and py == ore_y:
                        if ct.can_fire(ore_pos):
                            print(f"[BARRIER R{ct.get_current_round()}] build: FIRE enemy on ore=({ore_x},{ore_y}) ent={ent_ore}")
                            ct.fire(ore_pos)
                        return True
                    move_dir = pos.direction_to(ore_pos)
                    if ct.can_move(move_dir):
                        print(f"[BARRIER R{ct.get_current_round()}] build: STEP onto walkable enemy on ore=({ore_x},{ore_y}) ent={ent_ore}")
                        ct.move(move_dir)
                    return True
                print(f"[BARRIER R{ct.get_current_round()}] build: IMPASSABLE enemy on ore=({ore_x},{ore_y}) ent={ent_ore}")
                self._barrier_abort_for_enemy_on_ore(ct, ore_x, ore_y, ent_ore)
                return True

            self._conv_start_tile = self._barrier_conv_tile
            if self._conv_navigate_to_start(ct, pos, px, py, map_w, map_h):
                print(f"[BARRIER R{ct.get_current_round()}] build: NAVIGATE toward conv_tile={self._barrier_conv_tile} from ({px},{py})")
                return True


            harv_ti, harv_ax = ct.get_harvester_cost()
            ti, ax = ct.get_global_resources()
            can_afford = (ti >= harv_ti and ax >= harv_ax
                          and self._check_ti_reserve(ct, harv_ti))
            if not can_afford:
                print(f"[BARRIER R{ct.get_current_round()}] build: WAIT for harvester cost ti={ti}/{harv_ti} ax={ax}/{harv_ax}")
                return True

            if ent_ore == E_ROAD or ent_ore == E_BARRIER:
                print(f"[BARRIER R{ct.get_current_round()}] build: DESTROY road/barrier on ore=({ore_x},{ore_y}) ent={ent_ore}")
                if ct.can_destroy(ore_pos):
                    ct.destroy(ore_pos)

            if ct.can_build_harvester(ore_pos):
                print(f"[BARRIER R{ct.get_current_round()}] build: BUILD harvester on ore=({ore_x},{ore_y}) conv_tile={self._barrier_conv_tile} -> exit barrier phase")
                print(f"[HV r{ct.get_current_round()} ({px},{py})] phase=barrier_build harvester OK ore=({ore_x},{ore_y}) -> conveyor_mode=True")
                ct.build_harvester(ore_pos)
                self._conveyor_mode = True
                self._harvester_pos = None
                self._conv_start_tile = None
                self._my_chain_tiles = set()
                self._bad_merge_edges = set()
                self._my_bridge_tiles = set()
                self._barrier_phase = False
                self._barrier_launcher_tile = None
                return True

            print(f"[BARRIER R{ct.get_current_round()}] build: WAIT can_build_harvester=False on ore=({ore_x},{ore_y})")
            return True

        # Unknown sub-phase — defensive reset
        self._barrier_phase = False
        return False

    # ------------------------------------------------------------------
    # Main harvester entry point
    # ------------------------------------------------------------------

    def _find_opp_ax_target(self, ct: Controller):
        """Scan terrain_map for a reachable axionite ore in vision. Returns
        (x, y) or None. Mirrors the filtering in _calculate_goal_ax but used
        only to decide whether to opportunistically flip into ax-harvesting."""
        pos = ct.get_position()
        # Core-adjacent exclusion zone (matches _calculate_goal_ax).
        core_adj = set()
        if self.core_pos is not None:
            cx, cy = self.core_pos.x, self.core_pos.y
            for dx in range(-1, 2):
                core_adj.add((cx + dx, cy - 2))
                core_adj.add((cx + dx, cy + 2))
            for dy in range(-1, 2):
                core_adj.add((cx - 2, cy + dy))
                core_adj.add((cx + 2, cy + dy))

        best = None
        best_dist = float('inf')
        for (tx, ty), t_code in self.terrain_map.items():
            if t_code != T_ORE_AX:
                continue
            if (tx, ty) in self.unreachable_tiles:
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
            # Only consider tiles currently in vision (dist_sq <= 20 for builder bots).
            dist = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
            if dist > 20:
                continue
            if dist < best_dist:
                best_dist = dist
                best = (tx, ty)
        return best

    def _run_harvester(self, ct: Controller):
        """Harvester state machine:
        1. Explore outward to find titanium ore (A* toward init_dir).
        2. Once ore is found, walk to a cardinal neighbor and build a harvester.
        3. Switch to conveyor-building mode to chain resources back to core.
        4. After chain is complete, loop back to step 1."""
        _pos = ct.get_position()
        _r = ct.get_current_round()
        if not getattr(self, "_hv_entry_logged", False):
            self._hv_entry_logged = True
            print(f"[HV r{_r} ({_pos.x},{_pos.y})] phase=entry first_run role=HARVESTER goal={self.goal} conv_mode={self._conveyor_mode}")

        # --- Opportunistic Ti -> Ax conversion ---
        # Only evaluate entry when we're not mid-chain or in a build sub-phase.
        if (not self._hv_opp_ax_phase
                and not self._conveyor_mode
                and not self._barrier_phase
                and not self._hv_restoring):
            ti, _ax = ct.get_global_resources()
            if ct.get_current_round() >= OPP_AX_ROUND_THRESHOLD and ti >= OPP_AX_TI_THRESHOLD:
                ax_target = self._find_opp_ax_target(ct)
                if ax_target is not None:
                    print(f"[HV r{_r} ({_pos.x},{_pos.y})] OPP_AX ENTER target={ax_target} ti={ti} round_gate={OPP_AX_ROUND_THRESHOLD} ti_gate={OPP_AX_TI_THRESHOLD}")
                    self._hv_opp_ax_phase = True
                    self.goal = ax_target
                    self._ax_goal_is_ore = True
                    self._goal_is_ore = False
                    self._goal_is_steal = False
                    self._recalc_goal = False
                    self._astar_saved = None
                    self._intermediate_goal = None
                else:
                    # Only log the "no ax visible" skip occasionally to avoid spam
                    if _r % 25 == 0:
                        print(f"[HV r{_r} ({_pos.x},{_pos.y})] OPP_AX skip: no ax in vision ti={ti}")
            elif _r % 50 == 0 and _r >= 50:
                print(f"[HV r{_r} ({_pos.x},{_pos.y})] OPP_AX gated: round={_r}/{OPP_AX_ROUND_THRESHOLD} ti={ti}/{OPP_AX_TI_THRESHOLD}")

        if self._hv_opp_ax_phase:
            was_conv = self._conveyor_mode
            was_ax_ore = self._ax_goal_is_ore
            print(f"[HV r{_r} ({_pos.x},{_pos.y})] OPP_AX TICK delegate goal={self.goal} ax_ore={was_ax_ore} conv={was_conv}")
            self._run_harvester_ax(ct)
            now_conv = self._conveyor_mode
            now_ax_ore = self._ax_goal_is_ore
            # Exit conditions:
            #   (a) conveyor chain just completed (was True, now False) — success.
            #   (b) ax harvester is neither chaining nor targeting ore — means
            #       the ax target was abandoned (unreachable) or fell back to
            #       exploration. Revert to Ti harvesting.
            exit_a = was_conv and not now_conv
            exit_b = (not now_conv) and (not now_ax_ore)
            if exit_a or exit_b:
                reason = "chain_complete" if exit_a else "ax_abandoned"
                print(f"[HV r{_r} ({_pos.x},{_pos.y})] OPP_AX EXIT reason={reason} was_conv={was_conv}->{now_conv} was_ax_ore={was_ax_ore}->{now_ax_ore}")
                self._hv_opp_ax_phase = False
                self._recalc_goal = True
                self._goal_is_ore = False
            else:
                print(f"[HV r{_r} ({_pos.x},{_pos.y})] OPP_AX CONTINUE conv={now_conv} ax_ore={now_ax_ore}")
            return
        # --- Conveyor building mode ---
        if self._conveyor_mode:
            if self._def_phase is not None:
                self._def_phase = None
                self._def_heal_target = None
            print(f"[HV r{_r} ({_pos.x},{_pos.y})] phase=conveyor_build harv={self._harvester_pos}")
            self._run_conveyor_build(ct)
            return

        # --- Barrier protection phase (between cardinal-adj detection and harvester build) ---
        if self._barrier_phase:
            print(f"[HV r{_r} ({_pos.x},{_pos.y})] phase=barrier")
            if self._run_barrier_phase(ct):
                return
            # Barrier phase done or aborted — fall through to normal logic

        # --- Opportunistic heal: damaged friendlies within dist² ≤ 13 ---
        pos = ct.get_position()
        should_heal = False
        if self._def_phase is not None:
            should_heal = True
        else:
            target = self._find_damaged_friendly(ct)
            if target is not None and target != (pos.x, pos.y):
                tx, ty = target
                hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2
                if hdist <= 13:
                    self._def_heal_target = target
                    self._def_phase = "heal" if hdist <= 2 else "heal_walk"
                    should_heal = True
        if should_heal:
            # Healing takes priority over restoring — defense-is-priority-1.
            if self._hv_restoring:
                self._hv_restoring = False
                self._restore_target = None
            print(f"[HV r{_r} ({pos.x},{pos.y})] phase=heal def_phase={self._def_phase} target={self._def_heal_target}")
            self._run_defender(ct)
            return

        # --- Active restoring_conveyor (only heal, above, preempts it) ---
        if self._hv_restoring:
            result = self._step_restore_conveyor(ct)
            if result is False:
                return
            print(f"[HV r{_r} ({pos.x},{pos.y})] phase=restoring_conveyor done result={result}")
            self._hv_restoring = False
            # Fall through to normal flow this round.

        # --- Entry: missing fed conveyor tile → start restoring ---
        if not self._hv_restoring and self._pick_restore_target(ct):
            rtx, rty, retype, _rd, _rbt = self._restore_target
            print(f"[HV r{_r} ({pos.x},{pos.y})] phase=None->restoring_conveyor target=({rtx},{rty}) etype={retype.name}")
            self._hv_restoring = True
            result = self._step_restore_conveyor(ct)
            if result is False:
                return
            self._hv_restoring = False
            # True / None — fall through to normal exploration.

        # --- Stuck detection ---
        cur = (pos.x, pos.y)
        if cur == self._stuck_pos:
            self._stuck_count += 1
        else:
            self._stuck_pos = cur
            self._stuck_count = 0
        if self._stuck_count >= 10:
            new_dir = self._least_explored_dir(ct)
            if self.goal is not None:
                self._temp_unreachable_until[self.goal] = ct.get_current_round() + 30
                print(f"[HV r{_r} ({pos.x},{pos.y})] phase=stuck count={self._stuck_count} temp_block={self.goal} until+30 new_dir={new_dir}")
            else:
                print(f"[HV r{_r} ({pos.x},{pos.y})] phase=stuck count={self._stuck_count} new_dir={new_dir}")
            self.init_dir = new_dir
            self._recalc_goal = True
            self._stuck_count = 0

        #TODO : Change logic to recalculate goal when you see an ore in the way
        if self.goal is None or self._recalc_goal:
            self._calculate_goal(ct)
            print(f"[HV r{_r} ({pos.x},{pos.y})] phase=calc_goal goal={self.goal} is_ore={self._goal_is_ore} is_steal={self._goal_is_steal} init_dir={self.init_dir}")
            self._recalc_goal = False
            self._visited_tiles.clear()
            self._intermediate_goal = None
            self._astar_saved = None
            self._my_bridge_tiles = set()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        goal_x, goal_y = self.goal

        # --- If goal is ore and we're cardinally adjacent, build harvester ---
        if self._goal_is_ore:
            ore_x, ore_y = goal_x, goal_y
            ent = self.entity_map.get((ore_x, ore_y), E_NONE)

            # --- Steal target: enemy harvester gone → recalculate ---
            if self._goal_is_steal:
                if ent != E_HARVESTER + ENEMY_OFFSET:
                    print(f"[HV r{_r} ({pos.x},{pos.y})] phase=steal_abort ore=({ore_x},{ore_y}) ent={ent}")
                    self._goal_is_ore = False
                    self._goal_is_steal = False
                    self._recalc_goal = True
                    return
            else:
                # If a friendly harvester already exists on the target ore, abandon and recalculate
                if ent == E_HARVESTER:
                    print(f"[HV r{_r} ({pos.x},{pos.y})] phase=friendly_hv_blocks ore=({ore_x},{ore_y})")
                    self._goal_is_ore = False
                    self.unreachable_tiles.add(self.goal)
                    self._recalc_goal = True
                    return
                if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
                    # Another friendly builder bot is on this ore — probably about
                    # to build a harvester. Skip it for 10 rounds, then reconsider
                    # (handles the case where the blocker bot dies or wanders off).
                    print(f"[HV r{_r} ({pos.x},{pos.y})] phase=friendly_bot_on_ore ore=({ore_x},{ore_y}) skip_10")
                    self._temp_unreachable_until[self.goal] = ct.get_current_round() + 10
                    self._goal_is_ore = False
                    self._recalc_goal = True
                    return

            dx, dy = ore_x - pos.x, ore_y - pos.y
            is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
            if is_cardinal_adj:
                if self._goal_is_steal:
                    # Stealing: enter conveyor mode directly — no harvester build
                    print(f"[HV r{_r} ({pos.x},{pos.y})] phase=steal_enter_conv ore=({ore_x},{ore_y})")
                    self._conveyor_mode = True
                    self._harvester_pos = (ore_x, ore_y)
                    self._conv_start_tile = None
                    self._my_chain_tiles = set()
                    self._bad_merge_edges = set()
                    self._my_bridge_tiles = set()
                    self._goal_is_ore = False
                    self._goal_is_steal = False
                    return

                ore_pos = Position(ore_x, ore_y)
                # Enemy impassable building on ore — builder bots can't attack it
                # (attack requires standing ON target; can't enter impassable tile).
                # Give up on this ore.
                if ent in _ENEMY_IMPASSABLE_BUILDINGS:
                    print(f"[HV r{_r} ({pos.x},{pos.y})] phase=enemy_impass_on_ore ore=({ore_x},{ore_y}) ent={ent}")
                    self.unreachable_tiles.add(self.goal)
                    self._goal_is_ore = False
                    self._recalc_goal = True
                    return
                # Enemy passable building (conveyor/splitter/bridge) — try to attack.
                # NOTE: bot is cardinally adjacent, not on the tile, so can_fire
                # returns False today. Proper fix would step onto the tile first.
                if ent >= ENEMY_OFFSET and ent != E_MARKER + ENEMY_OFFSET:
                    print(f"[HV r{_r} ({pos.x},{pos.y})] phase=attack_enemy_on_ore ore=({ore_x},{ore_y}) ent={ent} can_fire={ct.can_fire(ore_pos)}")
                    if ct.can_fire(ore_pos):
                        ct.fire(ore_pos)
                    return
                # Skip building Ti harvester if axionite is nearby (ax priority).
                # WARNING: TEMPORARILY DISABLED — `ct.get_current_round() > 2000` is
                # unreachable (matches end at round 2000), so harvesters will NEVER
                # convert to ROLE_AX_CONVEYOR. Remove the extra clause to re-enable.
                if self._axionite_nearby(ct, ore_x, ore_y) and ct.get_current_round() > 2000:
                    self.role = ROLE_AX_CONVEYOR
                    self._goal_is_ore = False
                    self._recalc_goal = True
                    return
                # Friendly building (conveyor/bridge/etc.) blocking — skip this ore
                if ent != E_NONE and ent != E_ROAD and ent != E_BARRIER and ent != E_MARKER + ENEMY_OFFSET:
                    print(f"[HV r{_r} ({pos.x},{pos.y})] phase=friendly_bldg_on_ore ore=({ore_x},{ore_y}) ent={ent}")
                    self.unreachable_tiles.add(self.goal)
                    self._goal_is_ore = False
                    self._recalc_goal = True
                    return
                # Enter barrier protection phase: walk onto ore, place barriers on
                # non-conveyor cardinal neighbors, then step off and build harvester.
                print(f"[HV r{ct.get_current_round()} ({pos.x},{pos.y})] phase=enter_barrier ore=({ore_x},{ore_y})")
                self._enter_barrier_phase(ct, ore_x, ore_y)
                self._goal_is_ore = False
                return

            # Retarget A* to nearest cardinal neighbor of the ore. Reject
            # cardinals that are walls, ore, or currently hold a permanent
            # impassable entity or stationary impassable unit — otherwise A*
            # would target an unreachable tile (e.g. sentinel) and thrash.
            best_adj = None
            best_dist = float('inf')
            for ddx, ddy in _CARDINAL_DELTAS:
                ax, ay = ore_x + ddx, ore_y + ddy
                if ax < 0 or ax >= map_w or ay < 0 or ay >= map_h:
                    continue
                t = self.terrain_map.get((ax, ay), T_UNKNOWN)
                if t in (T_WALL, T_ORE_TI, T_ORE_AX):
                    continue
                adj_ent = self.entity_map.get((ax, ay), E_NONE)
                if adj_ent in _IMPASSABLE_ENTITIES or adj_ent in _ENEMY_IMPASSABLE_BUILDINGS:
                    continue
                adj_tent = self.temp_entity_map.get((ax, ay), E_NONE)
                if adj_tent in _STATIONARY_IMPASSABLE_ENTITIES:
                    continue
                dist = (ax - pos.x) ** 2 + (ay - pos.y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best_adj = (ax, ay)
            if best_adj is None:
                print(f"[HV r{_r} ({pos.x},{pos.y})] phase=no_adj_to_ore ore=({ore_x},{ore_y})")
                self.unreachable_tiles.add(self.goal)
                self._goal_is_ore = False
                self._recalc_goal = True
                return
            goal_x, goal_y = best_adj

        # --- Reached non-ore goal ---
        if pos.x == goal_x and pos.y == goal_y:
            print(f"[HV r{_r} ({pos.x},{pos.y})] phase=reached_goal goal=({goal_x},{goal_y})")
            self.update_goal_check(ct)
            return

        nxt = self._astar_harness(pos.x, pos.y, goal_x, goal_y,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing across rounds, wait
        if nxt is None:
            print(f"[HV r{ct.get_current_round()} ({pos.x},{pos.y})] phase=move astar=None goal=({goal_x},{goal_y}) is_ore={self._goal_is_ore} is_steal={self._goal_is_steal} -> unreachable+recalc")
            if not self._goal_is_steal:
                self.unreachable_tiles.add(self.goal)
            if not self._goal_is_ore:
                self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            return

        # Friendly barrier on next step → break it before proceeding.
        if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
            bpos = Position(nxt[0], nxt[1])
            if ct.can_destroy(bpos):
                ct.destroy(bpos)
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        print(f"[HV r{_r} ({pos.x},{pos.y})] phase=move goal=({goal_x},{goal_y}) nxt={nxt} dir={move_dir}")
        self.update_goal_check(ct)

        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        elif not ct.can_move(move_dir):
            # Can't build road and can't move — check if insufficient funds
            ti, _ax = ct.get_global_resources()
            road_ti, road_ax = ct.get_road_cost()
            if ti < road_ti or _ax < road_ax:
                if self._stuck_count > 0:
                    self._stuck_count -= 1
            return
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Conveyor chain building (RETURN_TO_CORE)
    # ------------------------------------------------------------------

    def _run_conveyor_build(self, ct: Controller, *,
                            dest_cx=None, dest_cy=None,
                            dest_goals=None, dest_tiles=None,
                            disable_merge=False,
                            forbidden_merge_tiles=None,
                            prefer_merge_only=False):
        """Build a conveyor chain from the harvester tile back to the core.
        Uses conveyor A* to plan an optimal path (cardinal conveyors + bridges).
        For long distances, uses intermediate waypoints to stay within the A*
        expansion limit (800 nodes). Can merge into existing friendly conveyor chains.

        Optional kwargs (all default to harvester behaviour):
            dest_cx, dest_cy  — heuristic centre for conveyor_astar / intermediate
                                goals. Default: self.core_pos.
            dest_goals        — terminal goal tile set. Default: core-adjacent tiles.
            dest_tiles        — tiles that count as "the destination block" for
                                the terminal conveyor pointer. Default: the 3x3
                                core block around (cx, cy).
            disable_merge     — if True, skip merge-tile gathering so the chain
                                does not absorb into an existing network.
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        cx, cy = self.core_pos.x, self.core_pos.y
        if dest_cx is None:
            dest_cx = cx
        if dest_cy is None:
            dest_cy = cy
        self._forbidden_merge_tiles = forbidden_merge_tiles or set()

        if self._conv_navigate_to_start(ct, pos, px, py, map_w, map_h):
            return
        if self._conv_plan_from_harvester(ct, px, py, map_w, map_h, cx, cy,
                                          dest_cx=dest_cx, dest_cy=dest_cy,
                                          dest_goals=dest_goals,
                                          disable_merge=disable_merge,
                                          forbidden_merge_tiles=forbidden_merge_tiles,
                                          prefer_merge_only=prefer_merge_only):
            return
        if self._conv_walk_to_waypoint(ct, pos, px, py, map_w, map_h):
            return

        # --- Early auto-merge: standing on another bot's conveyor/bridge ---
        if self._handle_auto_merge(px, py):
            return

        # --- Goal tiles (override for ax conveyor, core-adjacent for harvester) ---
        if dest_goals is not None:
            goals = dest_goals
        else:
            goals = _get_core_adjacent_goals(dest_cx, dest_cy, self.terrain_map,
                                              self.entity_map, map_w, map_h,
                                              self.forbidden_tiles)

        # --- Intermediate targets for long distances ---
        int_goals, using_intermediate = self._compute_intermediate_goals(
            px, py, dest_cx, dest_cy, map_w, map_h, CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES)
        if int_goals:
            use_goals = int_goals
        else:
            use_goals = goals
            using_intermediate = False
        self._using_intermediate = using_intermediate

        # --- Build merge_tiles (skipped when caller disables merging) ---
        if disable_merge:
            merge_tiles = set()
        else:
            merge_tiles = set()
            for tile_pos, ent in self.entity_map.items():
                if ent in (E_CONVEYOR, E_BRIDGE):
                    merge_tiles.add(tile_pos)
            # Don't merge into a tile we're standing on
            merge_tiles.discard((px, py))
            # Don't merge into conveyors/bridges this bot built in the current chain
            merge_tiles -= self._my_chain_tiles
            merge_tiles -= self._my_bridge_tiles
            if forbidden_merge_tiles:
                merge_tiles -= forbidden_merge_tiles

        # prefer_merge_only: once any friendly conveyor/bridge exists to merge
        # into, drop the core-fallback goal so the chain is forced to merge
        # rather than routing all the way to the core. If no merge target is
        # available yet, retain the core goals so the bot doesn't stall.
        if prefer_merge_only and merge_tiles:
            use_goals = []
            goals = []
            using_intermediate = False
            self._using_intermediate = False

        if not use_goals and not merge_tiles:
            return

        # --- Cache path, only recompute when position changes ---
        if (self._conveyor_path is not None
                and self._conveyor_cache_pos == (px, py)):
            path = self._conveyor_path
        else:
            # Check for saved conveyor A* state to resume
            conv_saved = None
            if self._conv_astar_saved is not None:
                if self._conv_astar_saved[0] == (px, py):
                    conv_saved = self._conv_astar_saved[1]
                else:
                    self._conv_astar_saved = None

            # dest_tiles (foundry / core 3x3) are valid bridge targets that
            # terminate the chain directly (resources land in the delivery
            # building). Only pass when NOT using intermediate goals, since
            # terminating at an intermediate point is not arrival.
            bridge_dest = dest_tiles if (dest_tiles is not None and not using_intermediate) else None
            path, is_merge = conveyor_astar(px, py, use_goals, self.terrain_map,
                                   self.entity_map, map_w, map_h,
                                   self.forbidden_tiles, dest_cx, dest_cy,
                                   merge_tiles=merge_tiles,
                                   saved_state=conv_saved,
                                   bad_merge_edges=self._bad_merge_edges,
                                   bridge_dest_tiles=bridge_dest,
                                   ct=self._current_ct)

            # Check if conveyor A* needs to resume next round
            if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                self._conv_astar_saved = ((px, py), path)
                return  # wait for next round
            self._conv_astar_saved = None

            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)
            self._is_merge_chain = is_merge
        if path is None:
            self._conv_stuck_count += 1
            if self._conv_stuck_count >= 5:
                self._reset_conveyor_state()
                self._conv_stuck_count = 0
            return
        self._conv_stuck_count = 0

        # --- Determine direction for conveyor at current tile ---
        # path[0] is the next tile toward destination; if at goal, point at
        # destination block (core 3x3 by default, foundry tile for ax conveyor)
        # or at the merge conveyor/bridge.
        if len(path) > 0:
            if path[0][2] == EDGE_CONVEYOR:
                blk_ent = self.entity_map.get((path[0][0], path[0][1]), E_NONE)
                if blk_ent in _CONV_IMPASSABLE:
                    blocked = (path[0][0], path[0][1])
                    print(f"[HV r{ct.get_current_round()} ({px},{py})] phase=conv_path_blocked tile={blocked} ent={blk_ent} -> forbid+recalc")
                    self.forbidden_tiles.add(blocked)
                    self._invalidate_path_cache(clear_astar=True)
                    self._reset_conveyor_state()
                    self._recalc_goal = True
                    return
            next_x, next_y = path[0][0], path[0][1]
        else:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._invalidate_path_cache()
                return
            if self._is_merge_chain:
                # At last tile before merge — find the adjacent merge conveyor/bridge
                # (must NOT be one we built ourselves in this chain)
                next_x, next_y = px, py
                for ddx_m, ddy_m in _CARDINAL_DELTAS:
                    mx, my = px + ddx_m, py + ddy_m
                    merge_e = self.entity_map.get((mx, my), E_NONE)
                    if (merge_e in (E_CONVEYOR, E_BRIDGE)
                            and (mx, my) not in self._my_chain_tiles):
                        next_x, next_y = mx, my
                        break
            else:
                # At goal tile — find adjacent tile inside the destination block
                # to point at. Default: 3x3 core block. Ax conveyor: {(fx, fy)}.
                if dest_tiles is None:
                    dest_tiles = {(dest_cx + d1, dest_cy + d2)
                                  for d1 in (-1, 0, 1) for d2 in (-1, 0, 1)}
                next_x, next_y = px, py
                for ddx, ddy in _CARDINAL_DELTAS:
                    ct_x, ct_y = px + ddx, py + ddy
                    if (ct_x, ct_y) in dest_tiles:
                        next_x, next_y = ct_x, ct_y
                        break

        ddx = next_x - px
        ddy = next_y - py
        conv_dir = _DELTA_TO_DIRECTION.get((ddx, ddy))

        # --- Check if next conveyor tile is closer to enemy core → switch role ---
        if conv_dir is not None and self.role not in (ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER):
            self._ensure_enemy_core(ct)
            if self.enemy_core_pos is not None:
                ex, ey = self.enemy_core_pos
                dist_sq_enemy = (next_x - ex) ** 2 + (next_y - ey) ** 2
                dist_sq_friendly = (next_x - cx) ** 2 + (next_y - cy) ** 2
                if 4 * dist_sq_enemy < dist_sq_friendly:
                    if self.role == ROLE_AX_CONVEYOR:
                        # Only pivot during chain_back (foundry → core
                        # refined-ax chain). The `chain` phase routes
                        # toward the foundry, never toward the enemy side.
                        if self._axc_phase == "chain_back":
                            self._axc_phase = "ax_attack"
                            self._reset_conveyor_state()
                            self._conv_astar_saved = None
                            self._harvester_pos = (px, py)
                            print(f"[AXC] R{ct.get_current_round()} chain_back proximity pivot at ({px},{py}) -> ax_attack")
                            return
                    else:
                        print(f"[HV r{ct.get_current_round()} ({px},{py})] phase=role_switch conveyor closer to enemy -> ROLE_CONVEYOR_ATTACK")
                        self.role = ROLE_CONVEYOR_ATTACK
                        self._reset_conveyor_state()
                        return

        # --- Reject merge if our direction is opposite to the target conveyor ---
        if conv_dir is not None and (next_x, next_y) not in self._my_chain_tiles:
            merge_ent = self.entity_map.get((next_x, next_y), E_NONE)
            if merge_ent in (E_CONVEYOR, E_ARMOURED_CONVEYOR):
                merge_pos = Position(next_x, next_y)
                if ct.is_in_vision(merge_pos):
                    merge_bid = ct.get_tile_building_id(merge_pos)
                    if merge_bid is not None:
                        existing_dir = ct.get_direction(merge_bid)
                        if existing_dir == conv_dir.opposite():
                            self._bad_merge_edges.add((px, py, next_x, next_y))
                            self._invalidate_path_cache(clear_astar=True)
                            return

        # --- Build conveyor at current tile if needed ---
        cur_ent = self.entity_map.get((px, py), E_NONE)
        needs_build = cur_ent not in (E_CONVEYOR, E_BRIDGE)
        if needs_build and conv_dir is not None:
            my_pos = Position(px, py)
            # Clear existing building first (enemy markers can be built over)
            if cur_ent != E_NONE:
                if cur_ent == E_MARKER + ENEMY_OFFSET:
                    pass  # enemy marker — build over it
                elif cur_ent >= ENEMY_OFFSET:
                    # Enemy building — attack it (2 damage for 2 Ti)
                    if ct.can_fire(my_pos):
                        ct.fire(my_pos)
                    return  # will take multiple rounds to destroy; retry next round
                else:
                    # Friendly building — instant destroy
                    if ct.can_destroy(my_pos):
                        ct.destroy(my_pos)
                    else:
                        return
            conv_ti, _ = ct.get_conveyor_cost()
            if self._check_ti_reserve(ct, conv_ti, discount=0.5) and ct.can_build_conveyor(my_pos, conv_dir):
                ct.build_conveyor(my_pos, conv_dir)
                print(f"[HV r{ct.get_current_round()} ({px},{py})] phase=conveyor_build conveyor OK dir={conv_dir} path_remain={len(path)} merge={self._is_merge_chain}")
                self._my_chain_tiles.add((px, py))
                self._invalidate_path_cache()
                # If at real goal (core-adjacent), chain is complete
                if len(path) == 0 and not using_intermediate:
                    self._reset_conveyor_state()
                    return
                # Merge: last remaining tile is the existing conveyor/bridge — chain complete
                if self._is_merge_chain and len(path) == 1:
                    merge_x, merge_y = path[0][0], path[0][1]
                    merge_ent = self.entity_map.get((merge_x, merge_y), E_NONE)
                    if merge_ent in (E_CONVEYOR, E_BRIDGE):
                        self._reset_conveyor_state()
                        return
                # Auto-merge: next tile already has another bot's conveyor/bridge
                if len(path) > 0 and self._is_foreign_conveyor(path[0][0], path[0][1]):
                    self._reset_conveyor_state()
                    return
                # Fix 3a: After building conveyor, also try to move forward
                if len(path) > 0 and path[0][2] == EDGE_CONVEYOR:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            else:
                # can_build_conveyor failed — check if resource shortage
                conv_ti, conv_ax = ct.get_conveyor_cost()
                ti, ax = ct.get_global_resources()
                if ti < conv_ti or ax < conv_ax:
                    return  # wait for resources
            return

        # --- Auto-merge detection: standing on another bot's conveyor/bridge ---
        if self._handle_auto_merge(px, py):
            return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._invalidate_path_cache()
                return
            # At goal and already has conveyor — done
            self._reset_conveyor_state()
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]

        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h,
                                      disable_merge=disable_merge,
                                      forbidden_merge_tiles=forbidden_merge_tiles,
                                      goals=goals,
                                      dest_tiles=dest_tiles)

    # ------------------------------------------------------------------
    # Conveyor build phase methods
    # ------------------------------------------------------------------

    def _conv_navigate_to_start(self, ct, pos, px, py, map_w, map_h):
        """Navigate to optimal chain start tile. Returns True if this phase is active."""
        if self._conv_start_tile is None:
            return False
        sx, sy = self._conv_start_tile
        if px == sx and py == sy:
            self._conv_start_tile = None
            self._harvester_pos = None
            return False
        if self.walk_toward(ct, sx, sy, reserve_discount=0.5) is None:
            # Can't reach start tile — fall back to normal conveyor from here
            self._conv_start_tile = None
            self._harvester_pos = None
        return True

    def _conv_plan_from_harvester(self, ct, px, py, map_w, map_h, cx, cy, *,
                                   dest_cx=None, dest_cy=None,
                                   dest_goals=None, disable_merge=False,
                                   forbidden_merge_tiles=None,
                                   prefer_merge_only=False):
        """Plan conveyor path from harvester position. Returns True if this phase is active.

        Destination kwargs pass through to `_pick_conv_start_from_harvester`;
        see that docstring and `_run_conveyor_build` for semantics."""
        if self._harvester_pos is None:
            return False
        start_tile = self._pick_conv_start_from_harvester(
            px, py, map_w, map_h, cx, cy,
            dest_cx=dest_cx, dest_cy=dest_cy,
            dest_goals=dest_goals, disable_merge=disable_merge,
            forbidden_merge_tiles=forbidden_merge_tiles,
            prefer_merge_only=prefer_merge_only)
        if start_tile == "resume":
            # A* still computing; keep _harvester_pos so we retry next round.
            return True
        if start_tile is not None:
            self._conv_start_tile = start_tile
            if px == start_tile[0] and py == start_tile[1]:
                self._conv_start_tile = None
        self._harvester_pos = None
        return True

    def _pick_conv_start_from_harvester(self, px, py, map_w, map_h, cx, cy, *,
                                         dest_cx=None, dest_cy=None,
                                         dest_goals=None, disable_merge=False,
                                         forbidden_merge_tiles=None,
                                         prefer_merge_only=False):
        """Heavy lifting for _conv_plan_from_harvester.

        Runs conveyor_astar seeded at the harvester tile.
        Returns:
            (x, y) tuple — cardinal start tile next to the harvester.
            "resume"     — conveyor A* budget exhausted; saved state stored.
            None         — no plan possible (no goals, or first step is a bridge).

        See `_run_conveyor_build` for destination kwargs semantics."""
        if dest_cx is None:
            dest_cx = cx
        if dest_cy is None:
            dest_cy = cy
        hx, hy = self._harvester_pos

        if dest_goals is not None:
            goals = dest_goals
        else:
            goals = _get_core_adjacent_goals(dest_cx, dest_cy, self.terrain_map,
                                              self.entity_map, map_w, map_h,
                                              self.forbidden_tiles)

        if disable_merge:
            merge_tiles = set()
        else:
            merge_tiles = set()
            for tile_pos, ent in self.entity_map.items():
                if ent in (E_CONVEYOR, E_BRIDGE):
                    merge_tiles.add(tile_pos)
            merge_tiles.discard((px, py))
            if forbidden_merge_tiles:
                merge_tiles -= forbidden_merge_tiles

        if not goals and not merge_tiles:
            self._conv_astar_saved = None
            return None

        if prefer_merge_only and merge_tiles:
            # Force merge: drop core goals so the chain must join an existing
            # friendly conveyor line rather than routing to the core.
            goals = []
            int_goals = []
            use_goals = []
        else:
            int_goals, _ = self._compute_intermediate_goals(
                hx, hy, dest_cx, dest_cy, map_w, map_h, 10, 10)
            use_goals = int_goals if int_goals else goals

        conv_saved = None
        if self._conv_astar_saved is not None:
            if self._conv_astar_saved[0] == (hx, hy):
                conv_saved = self._conv_astar_saved[1]
            else:
                self._conv_astar_saved = None

        path, is_merge = conveyor_astar(hx, hy, use_goals, self.terrain_map,
                                        self.entity_map, map_w, map_h,
                                        self.forbidden_tiles, dest_cx, dest_cy,
                                        merge_tiles=merge_tiles,
                                        saved_state=conv_saved,
                                        bad_merge_edges=self._bad_merge_edges,
                                        ct=self._current_ct)

        if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
            self._conv_astar_saved = ((hx, hy), path)
            return "resume"
        self._conv_astar_saved = None

        if path and len(path) > 0 and path[0][2] == EDGE_CONVEYOR:
            return (path[0][0], path[0][1])
        return None

    def _conv_walk_to_waypoint(self, ct, pos, px, py, map_w, map_h):
        """Walk to bridge target waypoint, with retreat+sentinel fallback on failure.

        Phases (stored in self._walk_phase):
          "walk"           — walking toward _walk_waypoint (bridge target).
          "retreat"        — walk failed; walking back to _bridge_retreat_pos.
          "destroy"        — at bridge tile; destroy the bridge.
          "place_sentinel" — bridge destroyed; place sentinel at retreat tile.
        Returns True if any phase is active (caller should return without building)."""
        if self._walk_phase is None:
            return False

        # --- Phase "walk": walking to bridge target ---
        if self._walk_phase == "walk":
            if self._walk_waypoint is None:
                # Defensive: phase is "walk" but no waypoint — clean up.
                self._walk_phase = None
                return False
            wx, wy = self._walk_waypoint
            if px == wx and py == wy:
                # Arrived — resume conveyor building this same round.
                # If we broke a friendly barrier on this tile to get here,
                # cancel the restore: the waypoint is about to become part
                # of the conveyor chain and must not be overwritten.
                if self._broken_barrier_pos == (wx, wy):
                    self._broken_barrier_pos = None
                self._walk_phase = None
                self._walk_waypoint = None
                self._bridge_retreat_pos = None
                self._walk_stuck_pos = None
                self._walk_stuck_count = 0
                return False

            # Stuck tracking
            if self._walk_stuck_pos == (px, py):
                self._walk_stuck_count += 1
            else:
                self._walk_stuck_pos = (px, py)
                self._walk_stuck_count = 0

            result = self.walk_toward(ct, wx, wy, strict_goal=True, reserve_discount=0.5)
            if result is None or self._walk_stuck_count >= 8:
                # Walk failed — begin retreat to the bridge we just built.
                self._walk_phase = "retreat"
                self._walk_waypoint = None
                self._walk_stuck_pos = None
                self._walk_stuck_count = 0
                self._invalidate_path_cache()
            return True

        # --- Phase "retreat": walking back to bridge tile ---
        if self._walk_phase == "retreat":
            if self._bridge_retreat_pos is None:
                self._reset_conveyor_state()
                return True
            bx, by = self._bridge_retreat_pos
            if (px - bx) ** 2 + (py - by) ** 2 <= 2:
                # Within action range of bridge — switch to destroy phase.
                self._walk_phase = "destroy"
                self._walk_stuck_pos = None
                self._walk_stuck_count = 0
                return True

            # Stuck tracking
            if self._walk_stuck_pos == (px, py):
                self._walk_stuck_count += 1
            else:
                self._walk_stuck_pos = (px, py)
                self._walk_stuck_count = 0
            if self._walk_stuck_count >= 8:
                self._reset_conveyor_state()
                return True

            if self.walk_toward(ct, bx, by, strict_goal=True, reserve_discount=0.5) is None:
                # Fallback-of-fallback: give up on the sentinel, clean chain state.
                self._reset_conveyor_state()
            return True

        # --- Phase "destroy": destroy the bridge ---
        if self._walk_phase == "destroy":
            if self._bridge_retreat_pos is None:
                self._reset_conveyor_state()
                return True
            bx, by = self._bridge_retreat_pos
            bridge_pos = Position(bx, by)
            ent = self.entity_map.get((bx, by), E_NONE)
            if ent == E_BRIDGE and ct.can_destroy(bridge_pos):
                ct.destroy(bridge_pos)
                self._my_bridge_tiles.discard((bx, by))
                self._walk_sentinel_stepoff = (bx, by)
                self._walk_phase = "place_sentinel"
            elif ent != E_BRIDGE:
                # Bridge already gone (destroyed by enemy, merged, etc.) — still try
                # to place a sentinel on that tile.
                self._walk_sentinel_stepoff = (bx, by)
                self._walk_phase = "place_sentinel"
            return True

        # --- Phase "place_sentinel": build sentinel on the former bridge tile ---
        if self._walk_phase == "place_sentinel":
            if self._walk_sentinel_stepoff is None:
                self._reset_conveyor_state()
                return True
            sentinel_ti, _ = ct.get_sentinel_cost()
            if ct.get_action_cooldown() != 0 or not self._check_ti_reserve(ct, sentinel_ti, discount=0.5):
                return True
            sx, sy = self._walk_sentinel_stepoff
            sentinel_pos = Position(sx, sy)
            sdir = self._ra_pick_sentinel_dir_validated(ct, sx, sy)
            if (px, py) == (sx, sy):
                # Standing on the tile — step off then build.
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        if ct.can_build_sentinel(sentinel_pos, sdir):
                            ct.build_sentinel(sentinel_pos, sdir)
                            self._reset_conveyor_state()
                        return True
                return True  # couldn't step off; retry next round
            if ct.can_build_sentinel(sentinel_pos, sdir):
                ct.build_sentinel(sentinel_pos, sdir)
                self._reset_conveyor_state()
            return True

        # Unknown phase — defensive reset.
        self._reset_conveyor_state()
        return True

    # ------------------------------------------------------------------
    # Conveyor step execution
    # ------------------------------------------------------------------

    def _advance_to_next(self, ct, pos, step, map_w, map_h):
        """Move toward the next tile in the conveyor path. Build road if needed."""
        step_x, step_y = step[0], step[1]
        target_pos = Position(step_x, step_y)

        # Check adjacency (action radius² ≤ 2)
        dist_sq = (pos.x - step_x) ** 2 + (pos.y - step_y) ** 2
        if dist_sq > 2:
            if self.walk_toward(ct, step_x, step_y, reserve_discount=0.5) is None:
                self._invalidate_path_cache()
            return

        ent = self.entity_map.get((step_x, step_y), E_NONE)
        # Enemy marker → treat as empty (can build over it)
        if ent == E_MARKER + ENEMY_OFFSET:
            ent = E_NONE

        # Friendly barrier on next conveyor tile → destroy before moving.
        if ent == E_BARRIER:
            if ct.can_destroy(target_pos):
                ct.destroy(target_pos)
            return

        # Enemy building on target — walkable (conveyors), move onto it
        # Next round, _run_conveyor_build will detect enemy building and attack
        if ent >= ENEMY_OFFSET:
            move_dir = pos.direction_to(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # Need a walkable surface to move onto
        if ent == E_NONE:
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti, discount=0.5) and ct.can_build_road(target_pos):
                ct.build_road(target_pos)
            else:
                # Check if resource shortage — wait for resources
                road_ti, road_ax = ct.get_road_cost()
                ti, ax = ct.get_global_resources()
                if ti < road_ti or ax < road_ax:
                    return  # wait for resources
            # Move onto road in same turn (move uses move_cooldown, not action_cooldown)
            move_dir = pos.direction_to(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # Tile already walkable (road, conveyor, etc.) — just move
        move_dir = pos.direction_to(target_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _execute_bridge_step(self, ct, pos, step, path, map_w, map_h, *,
                             disable_merge=False, forbidden_merge_tiles=None,
                             goals=None, dest_tiles=None):
        # Bridge step: (bridge_x, bridge_y, EDGE_BRIDGE, target_x, target_y)
        bridge_x, bridge_y = step[0], step[1]
        target_x, target_y = step[3], step[4]
        bridge_pos = Position(bridge_x, bridge_y)
        target_pos = Position(target_x, target_y)

        # Check adjacency to bridge position
        dist_sq = (pos.x - bridge_x) ** 2 + (pos.y - bridge_y) ** 2
        if dist_sq > 2:
            if self.walk_toward(ct, bridge_x, bridge_y, reserve_discount=0.5) is None:
                self._invalidate_path_cache()
            return

        ent = self.entity_map.get((bridge_x, bridge_y), E_NONE)

        # Enemy building on bridge tile — move onto it first, then fire next round
        if ent >= ENEMY_OFFSET and ent != E_MARKER + ENEMY_OFFSET:
            if pos.x == bridge_x and pos.y == bridge_y:
                # Standing on enemy building — fire to destroy
                if ct.can_fire(bridge_pos):
                    ct.fire(bridge_pos)
            else:
                # Adjacent — move onto it first
                move_dir = pos.direction_to(bridge_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return
        # Destroy friendly road or barrier on bridge tile if needed
        if ent == E_ROAD or ent == E_BARRIER:
            if ct.can_destroy(bridge_pos):
                ct.destroy(bridge_pos)
            else:
                return
        # Existing friendly conveyor/bridge — don't destroy, treat as auto-merge
        if self._is_foreign_conveyor(bridge_x, bridge_y):
            self._reset_conveyor_state()
            return

        # Pre-check: target tile is an existing friendly conveyor/bridge → this is a merge.
        if self._is_foreign_conveyor(target_x, target_y):
            merge_forbidden = (
                disable_merge
                or (forbidden_merge_tiles is not None
                    and (target_x, target_y) in forbidden_merge_tiles)
                or (bridge_x, bridge_y, target_x, target_y) in self._bad_merge_edges
            )
            if merge_forbidden:
                self._bad_merge_edges.add((bridge_x, bridge_y, target_x, target_y))
                self._invalidate_path_cache(clear_astar=True)
                return
            # Merging allowed — fall through; post-build branch below resets chain state.

        # Build bridge
        bridge_ti, _ = ct.get_bridge_cost()
        if self._check_ti_reserve(ct, bridge_ti, discount=0.5) and ct.can_build_bridge(bridge_pos, target_pos):
            ct.build_bridge(bridge_pos, target_pos)
            print(f"[HV r{ct.get_current_round()} ({pos.x},{pos.y})] phase=conveyor_build bridge OK at=({bridge_x},{bridge_y}) tgt=({target_x},{target_y})")
            self._my_bridge_tiles.add((bridge_x, bridge_y))
            # If bridge target is an existing friendly conveyor/bridge, chain is complete
            if self._is_foreign_conveyor(target_x, target_y):
                self._reset_conveyor_state()
                return
            # Bridge landed directly on a delivery building (foundry / core 3x3
            # tile): the resource stack is deposited into the building, chain
            # complete. This is the EXACT-match arrival for bridges — adjacency
            # to a goal tile is NOT sufficient; only landing on the dest_tiles
            # (the delivery block itself) short-circuits.
            if dest_tiles is not None and (target_x, target_y) in dest_tiles:
                self._reset_conveyor_state()
                return
            self._walk_waypoint = (target_x, target_y)
            self._bridge_retreat_pos = (bridge_x, bridge_y)
            self._walk_phase = "walk"
            self._walk_stuck_pos = None
            self._walk_stuck_count = 0
        else:
            # Check if resource shortage — wait for resources
            bridge_ti, bridge_ax = ct.get_bridge_cost()
            ti, ax = ct.get_global_resources()
            if ti < bridge_ti or ax < bridge_ax:
                return  # wait for resources
