# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Bot v18 — Ax conveyor builder mixin: STUB.

Planned responsibility: build/maintain conveyor lines dedicated to routing raw
axionite from ax harvesters to foundries (and refined axionite onward to the
core), keeping the ax pipeline separate from the titanium pipeline.

Spawn gating (see constants.py):
    MAX_AX_CONVEYOR, AX_CONVEYOR_TI_THRESHOLD, AX_CONVEYOR_ROUND_THRESHOLD.
    MAX_AX_CONVEYOR is 0 by default — role is feature-flagged off until
    implementation lands. Flip it up in constants.py to enable.

State lives on Player with the `_axc_` prefix. Nothing is allocated yet; add
fields in main.py `__init__` under the `# --- Ax conveyor state ---` section
once behavior is implemented.
"""

from __future__ import annotations

import heapq
import random
from typing import TYPE_CHECKING

from cambc import Controller, Position

from constants import (
    _CARDINAL_DELTAS, _CONV_IMPASSABLE, _IMPASSABLE_ENTITIES,
    DIRECTIONS,
    T_ORE_TI, T_ORE_AX, T_WALL, T_UNKNOWN,
    E_NONE, E_ROAD, E_BUILDER_BOT, E_HARVESTER,
    E_BARRIER, E_MARKER, ENEMY_OFFSET,
    ROLE_AX_CONVEYOR, ROLE_HARVESTER,
)

if TYPE_CHECKING:
    from typing import Optional, Tuple


# cos(135°) = -sqrt(2)/2. Squared form (0.5) is used to avoid sqrt.
_COS_135_SQ = 0.5


class AxConveyorMixin:
    """Mixin for ax conveyor builder role. Stub — no behavior yet."""

    core_pos: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    forbidden_tiles: set
    unreachable_tiles: set
    _axc_ti_chain_tiles: set
    _axc_chain_ax_guard: set
    _axc_conveyors_completed: int
    _my_chain_tiles: set
    _my_bridge_tiles: set

    def _on_conveyor_reset(self):
        """Pre-reset hook called by HarvesterMixin._reset_conveyor_state.
        Snapshots the Ti chain tiles into _axc_ti_chain_tiles before they are
        cleared, so bridge merges during `chain_back` can forbid them.
        """
        if getattr(self, "_axc_phase", None) == "chain":
            self._axc_ti_chain_tiles |= self._my_chain_tiles | self._my_bridge_tiles

    def _ca_on_turret_placed(self, ct: Controller):
        """Role-exit hook. For the ax-chain attacker we stay in ROLE_AX_CONVEYOR
        / _axc_phase == "ax_attack" so the unified driver keeps maintaining the
        turret (teardown/reorient, follow-up vision-triggered placements). For
        the Ti-chain attacker we fall back to the default (flip role to
        ROLE_HARVESTER + reset conveyor state) — this override sits in the MRO
        ahead of ConveyorAttackMixin so we dispatch here for every bot."""
        if self.role == ROLE_AX_CONVEYOR:
            return
        self._reset_conveyor_state()
        self.role = ROLE_HARVESTER

    def _axc_passive_symmetry(self, ct: Controller):
        """Passive per-round symmetry inference for ax-conveyor bots.

        Reuses ScoutMixin helpers against shared `_scout_*` state. Purely local:
        never touches self.known_symmetry or the bulletin. Once
        `_scout_found_symmetry` is set, `_scout_enemy_core` holds the inferred
        enemy core position for this bot's own use.
        """
        if self._scout_found_symmetry is not None:
            return
        if self.core_pos is None:
            return
        if self._scout_enemy_core is None:
            self._scout_compute_enemy_core(ct)
        if self._scout_scan_for_enemy_core(ct):
            self._scout_compute_enemy_core(ct)
            return
        self._scout_validate_symmetry(ct)
        if self._scout_found_symmetry is not None:
            self._scout_compute_enemy_core(ct)

    def _run_ax_conveyor(self, ct: Controller):
        if not getattr(self, "_axc_logged_init", False):
            pos = ct.get_position()
            print(f"[AC r{ct.get_current_round()} ({pos.x},{pos.y})] init, phase={self._axc_phase}")
            self._axc_logged_init = True
        """Ax conveyor builder entry point.

        Drives the per-tick state machine through:
          select             — pick top (Ti, Ax) pair + foundry site.
          approach_ti        — walk to a cardinal neighbour of the Ti ore.
          build_ti_harvester — build harvester on the Ti ore.
          chain              — lay conveyor chain from Ti harvester into
                               foundry-adjacent tile (feeds INTO foundry).
          approach_ax        — walk to a cardinal neighbour of the Ax ore.
          build_ax_harvester — build harvester on the Ax ore (feeds directly
                               into the foundry tile; no new chain).
          approach_foundry   — walk to a cardinal neighbour of the foundry tile.
          build_foundry      — place the foundry on the reserved foundry tile.
          chain_back         — lay a conveyor chain from the foundry back to
                               the core (refined-ax delivery). On completion
                               the state machine loops back to `select` (via
                               exploration) to hunt for another Ti/Ax pair.
          done               — unused; the machine now loops after chain_back.
        """
        self._axc_passive_symmetry(ct)
        # Sync enemy_core_pos from any available source: bulletin symmetry,
        # validated passive-scout symmetry, or (for ax_attack phase) the
        # active scout guess — ax_attack's driver needs enemy_core_pos set.
        if self.enemy_core_pos is None:
            self._ensure_enemy_core(ct)
        if (self.enemy_core_pos is None
                and self._scout_found_symmetry is not None
                and self._scout_enemy_core is not None):
            self.enemy_core_pos = self._scout_enemy_core
        if self._axc_phase == "ax_attack":
            self._run_ax_attack(ct)
            return
        self._axc_drive(ct)

    def _axc_drive(self, ct: Controller):
        """Top-level state machine; see _run_ax_conveyor docstring."""
        if self.core_pos is None:
            return

        phase = self._axc_phase
        if phase is None:
            phase = "select"
            self._axc_phase = phase

        pos = ct.get_position()
        # Per-phase target for the tick log.
        if phase in ("approach_ti", "build_ti_harvester"):
            target = self._axc_ti_pos
        elif phase == "chain":
            target = self._axc_foundry_pos
        elif phase in ("approach_ax", "build_ax_harvester"):
            target = self._axc_ax_pos
        elif phase in ("approach_foundry", "build_foundry"):
            target = self._axc_foundry_pos
        elif phase == "chain_back":
            target = (self.core_pos.x, self.core_pos.y)
        else:  # select / done
            target = self.goal
        print(f"[AXC] R{ct.get_current_round()} tick: phase={phase} pos=({pos.x},{pos.y}) target={target} "
              f"ti={self._axc_ti_pos} ax={self._axc_ax_pos} foundry={self._axc_foundry_pos}")

        if phase == "select":
            result = self._axc_pick_pair_and_foundry(ct)
            if result == "resume":
                print(f"[AXC] R{ct.get_current_round()} select: A* resume")
                return
            if result is None:
                print(f"[AXC] R{ct.get_current_round()} select: no pair, exploring")
                self._axc_explore(ct)
                return
            ti_pos, ax_pos, foundry_pos = result
            self._axc_ti_pos = (ti_pos.x, ti_pos.y)
            self._axc_ax_pos = (ax_pos.x, ax_pos.y)
            self._axc_foundry_pos = (foundry_pos.x, foundry_pos.y)
            self._axc_phase = "approach_ti"
            print(f"[AXC] R{ct.get_current_round()} select->approach_ti: ti={self._axc_ti_pos} ax={self._axc_ax_pos} foundry={self._axc_foundry_pos}")
            print(f"[AC r{ct.get_current_round()} ({pos.x},{pos.y})] phase=approach_ti, from=select, ti={self._axc_ti_pos}, ax={self._axc_ax_pos}, foundry={self._axc_foundry_pos}")
            self.goal = None
            self._goal_is_ore = False
            self._recalc_goal = False
            phase = "approach_ti"

        if phase == "approach_ti":
            self._axc_approach_ore(ct, self._axc_ti_pos, "build_ti_harvester")
            return

        if phase == "build_ti_harvester":
            self._axc_build_structure(ct, self._axc_ti_pos, "chain",
                                      "approach_ti",
                                      start_chain=True, build_kind="harvester")
            return

        if phase == "chain":
            # Ban cardinal neighbours of the planned Ax harvester tile so the
            # Ti chain does not route next to the future Ax harvester (which
            # would feed raw axionite into the Ti stream).
            if not self._axc_chain_ax_guard:
                extras = self._axc_ax_guard_tiles(ct.get_map_width(), ct.get_map_height())
                self._axc_chain_ax_guard = extras - self.forbidden_tiles
                self.forbidden_tiles |= self._axc_chain_ax_guard
            # Snapshot Ti chain tiles each round — _run_conveyor_build may call
            # _reset_conveyor_state() (which clears _my_chain_tiles) before we
            # return, so the post-call union would see an empty set.
            self._axc_ti_chain_tiles |= self._my_chain_tiles | self._my_bridge_tiles
            self._axc_run_conveyor_to_foundry(ct)
            self._axc_ti_chain_tiles |= self._my_chain_tiles | self._my_bridge_tiles
            if not self._conveyor_mode and self._axc_phase == "chain":
                self.forbidden_tiles -= self._axc_chain_ax_guard
                self._axc_chain_ax_guard = set()
                self._axc_phase = "approach_ax"
                print(f"[AXC] R{ct.get_current_round()} chain->approach_ax (ti chain complete, ti_chain_tiles={len(self._axc_ti_chain_tiles)})")
                print(f"[AC r{ct.get_current_round()} ({pos.x},{pos.y})] phase=approach_ax, from=chain, reason=ti_chain_complete")
            return

        if phase == "approach_ax":
            self._axc_approach_ore(ct, self._axc_ax_pos, "build_ax_harvester")
            return

        if phase == "build_ax_harvester":
            self._axc_build_structure(ct, self._axc_ax_pos, "approach_foundry",
                                      "approach_ax",
                                      start_chain=False, build_kind="harvester")
            return

        if phase == "approach_foundry":
            self._axc_approach_ore(ct, self._axc_foundry_pos, "build_foundry")
            return

        if phase == "build_foundry":
            self._axc_build_structure(ct, self._axc_foundry_pos, "chain_back",
                                      "approach_foundry",
                                      start_chain=True, build_kind="foundry")
            return

        if phase == "chain_back":
            self._run_conveyor_build(ct, forbidden_merge_tiles=self._axc_ti_chain_tiles)
            if not self._conveyor_mode and self._axc_phase == "chain_back":
                # Chain to core closed — revert to harvester role.
                self._axc_conveyors_completed += 1
                self._axc_reset_selection()
                self.goal = None
                self._goal_is_ore = False
                self._recalc_goal = True
                self._stuck_pos = None
                self._stuck_count = 0
                self.role = ROLE_HARVESTER
                print(f"[AXC] R{ct.get_current_round()} chain_back->harvester (foundry->core chain complete)")
                print(f"[AC r{ct.get_current_round()} ({pos.x},{pos.y})] phase=harvester, from=chain_back, reason=chain_complete")
            return

        # "done" — nothing to do.
        return

    # ------------------------------------------------------------------
    # Phase 1: approach Ti ore
    # ------------------------------------------------------------------

    def _axc_approach_ore(self, ct: Controller, ore_pos, next_phase):
        """Walk to a cardinal neighbour of the given ore tile, then flip the
        state machine to `next_phase`. Shared by Ti and Ax approach phases.

        Abandons the pair (mark ore unreachable + re-select) if any entity is
        on the ore tile, if no cardinal neighbour is reachable, or if A* fails.
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        ore_x, ore_y = ore_pos

        ent = self.entity_map.get((ore_x, ore_y), E_NONE)
        if ent != E_NONE and ent != E_ROAD:
            print(f"[AXC] R{ct.get_current_round()} approach_ore({ore_pos}): blocked ent={ent} -> abandon pair")
            self.unreachable_tiles.add((ore_x, ore_y))
            self._axc_reset_selection()
            return

        dx, dy = ore_x - px, ore_y - py
        dist_sq = dx * dx + dy * dy
        if next_phase == "build_foundry":
            in_range = 0 < dist_sq <= 2
        else:
            in_range = (dx == 0 or dy == 0) and dist_sq == 1
        if in_range:
            print(f"[AXC] R{ct.get_current_round()} approach_ore({ore_pos}): arrived -> {next_phase}")
            self._axc_phase = next_phase
            print(f"[AC r{ct.get_current_round()} ({px},{py})] phase={next_phase}, reason=arrived, target={ore_pos}")
            return

        # Retarget A* to nearest passable cardinal neighbour of the Ti ore.
        best_adj = None
        best_dist = None
        for ddx, ddy in _CARDINAL_DELTAS:
            ax, ay = ore_x + ddx, ore_y + ddy
            if ax < 0 or ax >= map_w or ay < 0 or ay >= map_h:
                continue
            t = self.terrain_map.get((ax, ay), T_UNKNOWN)
            if t == T_WALL:
                continue
            if (ax, ay) in self.forbidden_tiles:
                continue
            e = self.entity_map.get((ax, ay), E_NONE)
            if e in _IMPASSABLE_ENTITIES:
                continue
            d = (ax - px) ** 2 + (ay - py) ** 2
            if best_dist is None or d < best_dist:
                best_dist = d
                best_adj = (ax, ay)
        if best_adj is None:
            print(f"[AXC] R{ct.get_current_round()} approach_ore({ore_pos}): no passable cardinal -> abandon pair")
            self._axc_reset_selection()
            self.unreachable_tiles.add((ore_x, ore_y))
            return

        goal_x, goal_y = best_adj
        if px == goal_x and py == goal_y:
            return

        result = self.walk_toward(ct, goal_x, goal_y, strict_goal=True)
        if result is None:
            # Bot is standing on the target tile itself — step off to a
            # cardinal neighbour so the build can proceed next tick.
            if px == ore_x and py == ore_y:
                for ddx, ddy in _CARDINAL_DELTAS:
                    nx, ny = px + ddx, py + ddy
                    if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                        continue
                    step_pos = Position(nx, ny)
                    step_dir = pos.direction_to(step_pos)
                    if ct.can_move(step_dir):
                        print(f"[AXC] R{ct.get_current_round()} approach_ore({ore_pos}): on target, stepping off -> ({nx},{ny})")
                        ct.move(step_dir)
                        return
                print(f"[AXC] R{ct.get_current_round()} approach_ore({ore_pos}): on target, no step-off available -> wait")
                return
            print(f"[AXC] R{ct.get_current_round()} approach_ore({ore_pos}): A* unreachable -> abandon pair")
            self.unreachable_tiles.add((ore_x, ore_y))
            self._axc_reset_selection()

    # ------------------------------------------------------------------
    # Phase 2: build harvester on Ti ore
    # ------------------------------------------------------------------

    def _axc_build_structure(self, ct: Controller, target_pos, next_phase,
                              approach_phase, *, start_chain, build_kind="harvester"):
        """Build a structure on `target_pos`, then flip to `next_phase`.

        Shared by Ti-harvester, Ax-harvester, and foundry build phases.

        `build_kind`:
          - "harvester" -> uses `ct.can_build_harvester` / `build_harvester` /
                          `get_harvester_cost`. Bot must be *cardinally*
                          adjacent to the target.
          - "foundry"   -> uses `ct.can_build_foundry` / `build_foundry` /
                          `get_foundry_cost`. Bot may be *diagonally* adjacent
                          (any dist² ≤ 2, not on the tile).

        `start_chain=True` additionally initialises the conveyor-chain state
        so the subsequent `chain` phase can call `_run_conveyor_build`. Only
        meaningful for the Ti harvester.

        `approach_phase` is the phase to fall back to if the bot has drifted
        out of range of the target.
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        tx, ty = target_pos
        target_position = Position(tx, ty)

        dx, dy = tx - px, ty - py
        dist_sq = dx * dx + dy * dy
        if build_kind == "foundry":
            in_range = 0 < dist_sq <= 2
        else:  # harvester: cardinal only
            in_range = (dx == 0 or dy == 0) and dist_sq == 1
        if not in_range:
            # Drifted off — go back to approach.
            self._axc_phase = approach_phase
            return

        ent = self.entity_map.get((tx, ty), E_NONE)
        if ent not in (E_NONE, E_ROAD):
            print(f"[AXC] R{ct.get_current_round()} build_{build_kind}({target_pos}): blocked ent={ent} -> abandon pair")
            self.unreachable_tiles.add((tx, ty))
            self._axc_reset_selection()
            return

        # Destroy friendly road on target tile so harvester/foundry (non-walkable)
        # can be placed. Retry the build next tick after the destroy completes.
        if ent == E_ROAD:
            if ct.can_destroy(target_position):
                ct.destroy(target_position)
                print(f"[AXC] R{ct.get_current_round()} build_{build_kind}({target_pos}): destroyed road, retry next tick")
            return

        if build_kind == "foundry":
            cost_ti, _ = ct.get_foundry_cost()
            if self._check_ti_reserve(ct, cost_ti) and ct.can_build_foundry(target_position):
                ct.build_foundry(target_position)
                print(f"[AC r{ct.get_current_round()} ({px},{py})] build foundry=True, at=({tx},{ty})")
                if start_chain:
                    self._axc_init_chain_state((tx, ty))
                self._axc_phase = next_phase
                print(f"[AXC] R{ct.get_current_round()} built foundry at {target_pos} -> {next_phase}")
                print(f"[AC r{ct.get_current_round()} ({px},{py})] phase={next_phase}, reason=foundry_built")
            return

        # build_kind == "harvester"
        harv_ti, _ = ct.get_harvester_cost()
        if self._check_ti_reserve(ct, harv_ti) and ct.can_build_harvester(target_position):
            ct.build_harvester(target_position)
            print(f"[AC r{ct.get_current_round()} ({px},{py})] build harvester=True, at=({tx},{ty})")
            if start_chain:
                self._axc_init_chain_state((tx, ty))
            self._axc_phase = next_phase
            print(f"[AXC] R{ct.get_current_round()} built harvester at {target_pos} -> {next_phase}")
            print(f"[AC r{ct.get_current_round()} ({px},{py})] phase={next_phase}, reason=harvester_built")
            return

    def _axc_init_chain_state(self, start_pos):
        """Initialise conveyor-chain state so the next tick's chain phase can
        seed `_run_conveyor_build` from `start_pos` (harvester or foundry tile)."""
        self._conveyor_mode = True
        self._harvester_pos = start_pos
        self._conv_start_tile = None
        self._my_chain_tiles = set()
        self._my_bridge_tiles = set()
        self._bad_merge_edges = set()

    def _axc_explore_box(self, ct: Controller):
        """Return (x_lo, x_hi, y_lo, y_hi) inclusive bounds of the Chebyshev
        box around our core, intersected with the map rectangle. Falls back
        to the full map if core_pos is not yet known."""
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        if self.core_pos is None:
            return 0, map_w - 1, 0, map_h - 1
        r = self._axc_explore_radius
        cx, cy = self.core_pos.x, self.core_pos.y
        x_lo = max(0, cx - r)
        x_hi = min(map_w - 1, cx + r)
        y_lo = max(0, cy - r)
        y_hi = min(map_h - 1, cy + r)
        return x_lo, x_hi, y_lo, y_hi

    def _axc_least_explored_dir_boxed(self, ct: Controller):
        """Variant of shared._least_explored_direction that only counts
        unexplored tiles lying inside the axc exploration box. Stops each
        15-tile ray at the box edge. Returns a (dx, dy) delta tuple."""
        pos = ct.get_position()
        x_lo, x_hi, y_lo, y_hi = self._axc_explore_box(ct)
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
                if x < x_lo or x > x_hi or y < y_lo or y > y_hi:
                    break
                if (x, y) not in terrain_map:
                    count += 1
            if count > best_count:
                best_count = count
                best_dirs = [d]
            elif count == best_count:
                best_dirs.append(d)
        return random.choice(best_dirs).delta()

    def _axc_calculate_exploration_goal(self, ct: Controller):
        """Box-aware clone of shared._calculate_exploration_goal.

        Walks up to 10 tiles along self.init_dir, stopping at the axc
        exploration-box boundary (not just the map edge). If the ray is
        fully explored or zero-length, rotates init_dir via
        _axc_least_explored_dir_boxed and retries.
        """
        pos = ct.get_position()
        x_lo, x_hi, y_lo, y_hi = self._axc_explore_box(ct)

        dx, dy = self.init_dir
        if dx == 0 and dy == 0:
            dx, dy = 1, 0

        gx, gy = pos.x, pos.y
        n = 0
        all_explored = True
        while True:
            nx, ny = gx + dx, gy + dy
            if nx < x_lo or nx > x_hi or ny < y_lo or ny > y_hi:
                break
            gx, gy = nx, ny
            if (gx, gy) not in self.terrain_map:
                all_explored = False
            n += 1
            if n > 10:
                break

        if all_explored or n == 0:
            self.init_dir = self._axc_least_explored_dir_boxed(ct)
            dx, dy = self.init_dir
            gx, gy = pos.x, pos.y
            n = 0
            while True:
                nx, ny = gx + dx, gy + dy
                if nx < x_lo or nx > x_hi or ny < y_lo or ny > y_hi:
                    break
                gx, gy = nx, ny
                n += 1
                if n > 10:
                    break

        self.goal = (gx, gy)

    def _axc_explore(self, ct: Controller):
        """Push the vision frontier outward when no Ti/Ax pair is visible.

        Mirrors the harvester's exploration branch (role_harvester.py pre-ore
        block): opportunistic heal, stuck detection with init_dir rotation,
        goal picking along init_dir via `_calculate_exploration_goal`, A*-walk
        with road building. Ore discovery stays in `_axc_pick_pair_and_foundry`
        — this method never targets Ti/Ax tiles directly.
        """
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
            self._run_defender(ct)
            return

        # --- Stuck detection ---
        cur = (pos.x, pos.y)
        if cur == self._stuck_pos:
            self._stuck_count += 1
        else:
            self._stuck_pos = cur
            self._stuck_count = 0
        if self._stuck_count >= 10:
            if self.goal is not None:
                self._temp_unreachable_until[self.goal] = ct.get_current_round() + 30
            self.init_dir = self._axc_least_explored_dir_boxed(ct)
            self._recalc_goal = True
            self._stuck_count = 0

        # --- Goal (re)calc ---
        if self.goal is None or self._recalc_goal:
            self._axc_calculate_exploration_goal(ct)
            self._recalc_goal = False
            self._goal_is_ore = False
            self._goal_is_steal = False
            self._visited_tiles.clear()
            self._intermediate_goal = None
            self._astar_saved = None

        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        goal_x, goal_y = self.goal

        # --- Reached goal ---
        if pos.x == goal_x and pos.y == goal_y:
            self.update_goal_check(ct)
            return

        self.update_goal_check(ct)
        result = self.walk_toward(ct, goal_x, goal_y)
        if result is None:
            self.unreachable_tiles.add(self.goal)
            self.init_dir = self._axc_least_explored_dir_boxed(ct)
            self._recalc_goal = True
            return
        if result is False:
            # Didn't move this turn — if funds were the cause, unwind stuck_count.
            ti, _ax = ct.get_global_resources()
            road_ti, road_ax = ct.get_road_cost()
            if ti < road_ti or _ax < road_ax:
                if self._stuck_count > 0:
                    self._stuck_count -= 1

    def _axc_ax_guard_tiles(self, map_w, map_h):
        """Cardinal neighbours of the planned Ax harvester tile (_axc_ax_pos).
        Used to keep the Ti chain from routing next to the future Ax harvester
        (which would push raw axionite into any adjacent conveyor)."""
        tiles = set()
        if self._axc_ax_pos is None:
            return tiles
        ax_x, ax_y = self._axc_ax_pos
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = ax_x + ddx, ax_y + ddy
            if 0 <= nx < map_w and 0 <= ny < map_h:
                tiles.add((nx, ny))
        return tiles

    def _axc_reset_selection(self):
        """Drop the current Ti/Ax/foundry selection and return to select phase."""
        if self._axc_chain_ax_guard:
            self.forbidden_tiles -= self._axc_chain_ax_guard
            self._axc_chain_ax_guard = set()
        self._axc_ti_pos = None
        self._axc_ax_pos = None
        self._axc_foundry_pos = None
        self._axc_phase = "select"

    # ------------------------------------------------------------------
    # Phase 3: conveyor chain from Ti harvester to foundry-adjacent tile
    # ------------------------------------------------------------------

    def _axc_get_foundry_adjacent_goals(self, fx, fy, map_w, map_h):
        """Return the set of cardinal neighbours of the foundry tile that can
        host the terminating conveyor.

        Filters: in-bounds, not forbidden, terrain not T_WALL / 
        T_ORE_AX (the ax ore is cardinal to foundry and must never be paved),
        entity not in _CONV_IMPASSABLE.

        The foundry tile itself is never in the goal set — this guarantees the
        last conveyor/bridge sits next to the foundry and feeds INTO it.
        """
        goals = set()
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = fx + ddx, fy + ddy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in self.forbidden_tiles:
                continue
            t = self.terrain_map.get((nx, ny), T_UNKNOWN)
            if t == T_WALL or t == T_ORE_AX:
                continue
            e = self.entity_map.get((nx, ny), E_NONE)
            if e in _CONV_IMPASSABLE:
                continue
            goals.add((nx, ny))
        return goals

    def _axc_run_conveyor_to_foundry(self, ct: Controller):
        """Lay the conveyor chain from the Ti harvester into the foundry tile.

        Delegates to the shared `HarvesterMixin._run_conveyor_build` with
        destination overrides: foundry as heuristic centre, foundry-adjacent
        goal set, `dest_tiles={(fx, fy)}` so the terminating conveyor points
        INTO the foundry (never ONTO it), and merging disabled so the ax
        pipeline stays separate from the Ti->core network.
        """
        if self._axc_foundry_pos is None:
            return
        fx, fy = self._axc_foundry_pos
        goals = self._axc_get_foundry_adjacent_goals(
            fx, fy, ct.get_map_width(), ct.get_map_height())
        self._run_conveyor_build(
            ct,
            dest_cx=fx, dest_cy=fy,
            dest_goals=goals,
            dest_tiles={(fx, fy)},
            disable_merge=True,
        )

    def _axc_pick_foundry_tile(self, ct: Controller, ax_pos: Position, ti_pos: Optional[Position] = None):
        """Pick a cardinal neighbour of `ax_pos` to host the foundry.

        Primary path: delegate to `_pick_conv_start_from_harvester` by
        temporarily pointing `self._harvester_pos` at the ax ore so its
        conveyor A* runs from there — the returned start tile doubles as a
        foundry site (cardinal to the ax ore, validated reachable toward
        core).

        Fallback: any cardinal neighbour of the ax ore that is passable and
        empty (or road) in the local map caches.

        Returns:
            (x, y) tuple — chosen foundry tile.
            "resume"     — conveyor A* budget exhausted; saved state stored.
            None         — no suitable tile.
        """
        if self.core_pos is None:
            return None

        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        cx, cy = self.core_pos.x, self.core_pos.y
        ax_x, ax_y = ax_pos.x, ax_pos.y

        self._harvester_pos = (ax_x, ax_y)
        result = self._pick_conv_start_from_harvester(
            px, py, map_w, map_h, cx, cy
        )

        if result == "resume":
            return "resume"
        if result is not None:
            rx, ry = result
            ti_tuple = None
            if ti_pos is not None:
                ti_tuple = (ti_pos.x, ti_pos.y) if isinstance(ti_pos, Position) else (ti_pos[0], ti_pos[1])
            if ti_tuple is None or (rx, ry) != ti_tuple:
                return result

        # Fallback: any passable cardinal neighbour of the ax ore.
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = ax_x + dx, ax_y + dy
            if nx < 0 or ny < 0 or nx >= map_w or ny >= map_h:
                continue
            if (nx, ny) in self.forbidden_tiles:
                continue
            if (nx, ny) in self.unreachable_tiles:
                continue
            terr = self.terrain_map.get((nx, ny), T_UNKNOWN)
            if terr == T_WALL or terr == T_UNKNOWN:
                continue
            if self.entity_map.get((nx, ny), E_NONE) not in (E_NONE, E_ROAD):
                continue
            if self.temp_entity_map.get((nx, ny), E_NONE) == E_BUILDER_BOT:
                continue
            if not self._axc_validate_foundry_pos(ct, (nx, ny), ti_pos=ti_pos):
                continue
            return (nx, ny)

        return None

    def _axc_validate_foundry_pos(self, ct: Controller, foundry_pos, ti_pos=None) -> bool:
        """Return True iff `foundry_pos` has at least TWO passable cardinal
        neighbours. Two are needed because one will host the ax harvester (on
        the ax ore) and another has to host the terminating conveyor of the
        Ti->foundry chain (plus leave room for the bot to stand somewhere to
        build the foundry itself).

        A cardinal neighbour counts as passable when:
          - in bounds,
          - not in forbidden_tiles or unreachable_tiles,
          - terrain is not T_WALL and not T_UNKNOWN,
          - entity_map holds nothing but E_NONE or E_ROAD,
          - temp_entity_map has no builder bot on it.

        Accepts either a Position or (x, y) tuple.
        """
        if foundry_pos is None:
            return False
        if isinstance(foundry_pos, Position):
            fx, fy = foundry_pos.x, foundry_pos.y
        else:
            fx, fy = foundry_pos[0], foundry_pos[1]

        if self._axc_ti_pos is not None and (fx, fy) == tuple(self._axc_ti_pos):
            return False
        if ti_pos is not None:
            if isinstance(ti_pos, Position):
                tx, ty = ti_pos.x, ti_pos.y
            else:
                tx, ty = ti_pos[0], ti_pos[1]
            if (fx, fy) == (tx, ty):
                return False

        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        count = 0
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = fx + dx, fy + dy
            if nx < 0 or ny < 0 or nx >= map_w or ny >= map_h:
                continue
            if (nx, ny) in self.forbidden_tiles:
                continue
            if (nx, ny) in self.unreachable_tiles:
                continue
            terr = self.terrain_map.get((nx, ny), T_UNKNOWN)
            if terr == T_WALL or terr == T_UNKNOWN:
                continue
            if terr == T_ORE_AX or terr == T_ORE_TI:
                continue
            if self.entity_map.get((nx, ny), E_NONE) not in (E_NONE, E_ROAD):
                continue
            if self.temp_entity_map.get((nx, ny), E_NONE) == E_BUILDER_BOT:
                continue
            count += 1
            if count >= 2:
                return True
        return False

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _axc_has_nearby_pair_and_foundry(self, ct: Controller, px: int, py: int,
                                          max_dist_sq: int = 121) -> bool:
        """Return True iff a (Ti, Ax, foundry) triple all lie within
        dist_sq <= max_dist_sq of (px, py). Read-only; no state mutation."""
        forbidden = self.forbidden_tiles
        unreachable = self.unreachable_tiles
        entity_map = self.entity_map

        ti_tiles = []
        ax_tiles = []
        for key in self._ore_ti_tiles:
            if key in forbidden or key in unreachable:
                continue
            e = entity_map.get(key, E_NONE)
            if e != E_NONE and e != E_ROAD:
                continue
            tx, ty = key
            if (tx - px) ** 2 + (ty - py) ** 2 > max_dist_sq:
                continue
            ti_tiles.append(key)
        for key in self._ore_ax_tiles:
            if key in forbidden or key in unreachable:
                continue
            e = entity_map.get(key, E_NONE)
            if e != E_NONE and e != E_ROAD:
                continue
            tx, ty = key
            if (tx - px) ** 2 + (ty - py) ** 2 > max_dist_sq:
                continue
            ax_tiles.append(key)

        if not ti_tiles or not ax_tiles:
            return False

        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        for ti_xy in ti_tiles:
            for ax_x, ax_y in ax_tiles:
                for ddx, ddy in _CARDINAL_DELTAS:
                    fx, fy = ax_x + ddx, ax_y + ddy
                    if fx < 0 or fx >= map_w or fy < 0 or fy >= map_h:
                        continue
                    if (fx - px) ** 2 + (fy - py) ** 2 > max_dist_sq:
                        continue
                    if self._axc_validate_foundry_pos(ct, (fx, fy), ti_pos=ti_xy):
                        return True
        return False

    def _axc_find_closest_ti_ax_pair(
        self, ct: Controller
    ) -> Optional[list]:
        """Return up to the top 3 closest (Ti ore, Ax ore) tile pairs, or None.

        Filters applied to each candidate ore tile:
          - Tile terrain is T_ORE_TI / T_ORE_AX in the cached terrain_map.
          - Not in self.forbidden_tiles.
          - Not in self.unreachable_tiles.
          - No entity except road (friendly or enemy building, marker, bot) on the tile —
            checked against entity_map AND temp_entity_map.

        Pair constraint: the angle ∠(Ti, Core, Ax) at the core must be ≤ 135°.

        "Closest" = minimum squared distance between the Ti ore and the Ax ore.
        Ties broken by iteration order.
        """
        if self.core_pos is None:
            return None
        cx, cy = self.core_pos.x, self.core_pos.y

        forbidden = self.forbidden_tiles
        unreachable = self.unreachable_tiles
        entity_map = self.entity_map

        # Build candidate lists from cached ore sets (write-once in local_map).
        # Still filter by forbidden/unreachable/entity_map here — caches track
        # terrain only; passability state is dynamic.
        ti_tiles = []  # (x, y, dx, dy, dsq)
        ax_tiles = []
        for key in self._ore_ti_tiles:
            if key in forbidden or key in unreachable:
                continue
            e = entity_map.get(key, E_NONE)
            if e != E_NONE and e != E_ROAD:
                continue
            tx, ty = key
            dx = tx - cx
            dy = ty - cy
            dsq = dx * dx + dy * dy
            if dsq == 0:
                continue
            ti_tiles.append((tx, ty, dx, dy, dsq))
        for key in self._ore_ax_tiles:
            if key in forbidden or key in unreachable:
                continue
            e = entity_map.get(key, E_NONE)
            if e != E_NONE and e != E_ROAD:
                continue
            tx, ty = key
            dx = tx - cx
            dy = ty - cy
            dsq = dx * dx + dy * dy
            if dsq == 0:
                continue
            ax_tiles.append((tx, ty, dx, dy, dsq))

        if not ti_tiles or not ax_tiles:
            return None

        # Sort by distance-to-core ascending so the heap fills with short
        # candidate pairs early; `worst` drops fast and most later pairs
        # get skipped by the cheap pair_dsq >= worst check.
        ti_tiles.sort(key=lambda e: e[4])
        ax_tiles.sort(key=lambda e: e[4])

        # Size-3 max-heap (negated pair_dsq). Skip pairs once we know they
        # can't dislodge the current worst entry — distance check runs first
        # because it's cheaper than the angle test.
        best = []
        worst = None  # current heap max (pair_dsq); None means heap not full.
        for tx, ty, tdx, tdy, tdsq in ti_tiles:
            for ax_x, ax_y, adx, ady, adsq in ax_tiles:
                ddx = tx - ax_x
                ddy = ty - ax_y
                pair_dsq = ddx * ddx + ddy * ddy
                if worst is not None and pair_dsq >= worst:
                    continue
                dot = tdx * adx + tdy * ady
                # cos(angle) = dot / sqrt(tdsq * adsq) >= cos(135°) = -sqrt(0.5).
                # If dot >= 0 angle ≤ 90°; else need dot² ≤ 0.5·tdsq·adsq.
                if dot < 0 and dot * dot > _COS_135_SQ * tdsq * adsq:
                    continue
                entry = (-pair_dsq, tx, ty, ax_x, ax_y)
                if len(best) < 3:
                    heapq.heappush(best, entry)
                    if len(best) == 3:
                        worst = -best[0][0]
                else:
                    heapq.heapreplace(best, entry)
                    worst = -best[0][0]

        if not best:
            return None

        best.sort(reverse=True)  # ascending pair_dsq after un-negation
        return [
            (Position(tx, ty), Position(ax_x, ax_y))
            for _, tx, ty, ax_x, ax_y in best
        ]

    def _axc_pick_pair_and_foundry(self, ct: Controller):
        """Iterate the top Ti/Ax pair candidates and pick the first one with
        a valid foundry tile.

        Returns:
            (ti_pos, ax_pos, foundry_pos) on success.
            "resume"                      if conveyor A* budget was exhausted.
            None                          if no candidate yielded a foundry.
        """
        candidates = self._axc_find_closest_ti_ax_pair(ct)
        if not candidates:
            return None

        for ti_pos, ax_pos in candidates:
            foundry = self._axc_pick_foundry_tile(ct, ax_pos, ti_pos=ti_pos)
            if foundry == "resume":
                return "resume"
            if foundry is None:
                continue
            return (ti_pos, ax_pos, Position(foundry[0], foundry[1]))

        return None

