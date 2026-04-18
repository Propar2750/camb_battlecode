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

from typing import TYPE_CHECKING

from cambc import Controller, Position

from constants import (
    _CARDINAL_DELTAS, _CONV_IMPASSABLE,
    T_ORE_TI, T_ORE_AX, T_WALL, T_UNKNOWN,
    E_NONE, E_ROAD, E_BUILDER_BOT, E_HARVESTER,
    E_BARRIER, E_MARKER, ENEMY_OFFSET,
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

    def _run_ax_conveyor(self, ct: Controller):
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
          done               — idle.
        """
        self._axc_drive(ct)

    def _axc_drive(self, ct: Controller):
        """Top-level state machine; see _run_ax_conveyor docstring."""
        if self.core_pos is None:
            return

        phase = self._axc_phase
        if phase is None:
            phase = "select"
            self._axc_phase = phase

        if phase == "select":
            result = self._axc_pick_pair_and_foundry(ct)
            if result == "resume":
                return
            if result is None:
                return
            ti_pos, ax_pos, foundry_pos = result
            self._axc_ti_pos = (ti_pos.x, ti_pos.y)
            self._axc_ax_pos = (ax_pos.x, ax_pos.y)
            self._axc_foundry_pos = (foundry_pos.x, foundry_pos.y)
            self._axc_phase = "approach_ti"
            phase = "approach_ti"

        if phase == "approach_ti":
            self._axc_approach_ore(ct, self._axc_ti_pos, "build_ti_harvester")
            return

        if phase == "build_ti_harvester":
            self._axc_build_harvester(ct, self._axc_ti_pos, "chain",
                                      "approach_ti", start_chain=True)
            return

        if phase == "chain":
            self._axc_run_conveyor_to_foundry(ct)
            # Chain completion clears _conveyor_mode via _reset_conveyor_state.
            # Advance to ax harvester placement once the chain is closed.
            if not self._conveyor_mode and self._axc_phase == "chain":
                self._axc_phase = "approach_ax"
            return

        if phase == "approach_ax":
            self._axc_approach_ore(ct, self._axc_ax_pos, "build_ax_harvester")
            return

        if phase == "build_ax_harvester":
            self._axc_build_harvester(ct, self._axc_ax_pos, "done",
                                      "approach_ax", start_chain=False)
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
        # Any entity on the ore (friendly or enemy, and not placed by this
        # bot — nothing is before build phase) means abandon the pair.
        if ent != E_NONE and ent != E_ROAD:
            self.unreachable_tiles.add((ore_x, ore_y))
            self._axc_reset_selection()
            return

        dx, dy = ore_x - px, ore_y - py
        is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
        if is_cardinal_adj:
            self._axc_phase = next_phase
            return

        # Retarget A* to nearest passable cardinal neighbour of the Ti ore.
        best_adj = None
        best_dist = None
        for ddx, ddy in _CARDINAL_DELTAS:
            ax, ay = ore_x + ddx, ore_y + ddy
            if ax < 0 or ax >= map_w or ay < 0 or ay >= map_h:
                continue
            t = self.terrain_map.get((ax, ay), T_UNKNOWN)
            if t in (T_WALL):
                continue
            if (ax, ay) in self.forbidden_tiles:
                continue
            d = (ax - px) ** 2 + (ay - py) ** 2
            if best_dist is None or d < best_dist:
                best_dist = d
                best_adj = (ax, ay)
        if best_adj is None:
            self._axc_reset_selection()
            self.unreachable_tiles.add((ore_x, ore_y))
            return

        goal_x, goal_y = best_adj
        if px == goal_x and py == goal_y:
            return  # adjacent check above will promote next tick

        nxt = self._astar_harness(px, py, goal_x, goal_y,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return
        if nxt is None:
            self.unreachable_tiles.add((ore_x, ore_y))
            self._axc_reset_selection()
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Phase 2: build harvester on Ti ore
    # ------------------------------------------------------------------

    def _axc_build_harvester(self, ct: Controller, ore_pos, next_phase,
                              approach_phase, *, start_chain):
        """Build a harvester on the given ore tile, then flip to `next_phase`.

        Shared by Ti and Ax build phases. `start_chain=True` additionally
        initialises the conveyor-chain state (_conveyor_mode, _harvester_pos,
        etc.) so the subsequent `chain` phase can call `_run_conveyor_build`.
        `start_chain=False` (ax harvester) skips that — raw ax flows directly
        from the ax harvester into the cardinal-adjacent foundry tile, no new
        chain needed from this bot.

        `approach_phase` is the phase to fall back to if the bot has drifted
        off a cardinal neighbour (Ti-side sets this to `"approach_ti"`,
        ax-side to `"approach_ax"`).
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        ore_x, ore_y = ore_pos
        ore_position = Position(ore_x, ore_y)

        dx, dy = ore_x - px, ore_y - py
        is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
        if not is_cardinal_adj:
            # Drifted off — go back to approach.
            self._axc_phase = approach_phase
            return

        ent = self.entity_map.get((ore_x, ore_y), E_NONE)

        # Any entity on the ore (friendly or enemy, and not placed by this
        # bot — nothing is before build phase) means abandon the pair.
        if ent not in (E_NONE, E_ROAD):
            self.unreachable_tiles.add((ore_x, ore_y))
            self._axc_reset_selection()
            return

        harv_ti, _ = ct.get_harvester_cost()
        if self._check_ti_reserve(ct, harv_ti) and ct.can_build_harvester(ore_position):
            ct.build_harvester(ore_position)
            if start_chain:
                self._conveyor_mode = True
                self._harvester_pos = (ore_x, ore_y)
                self._conv_start_tile = None
                self._my_chain_tiles = set()
                self._my_bridge_tiles = set()
                self._bad_merge_edges = set()
            self._axc_phase = next_phase
            return

    def _axc_reset_selection(self):
        """Drop the current Ti/Ax/foundry selection and return to select phase."""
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
        pipeline stays separate from the Ti→core network.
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

    def _axc_pick_foundry_tile(self, ct: Controller, ax_pos: Position):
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
            if not self._axc_validate_foundry_pos(ct, (nx, ny)):
                continue
            return (nx, ny)

        return None

    def _axc_validate_foundry_pos(self, ct: Controller, foundry_pos) -> bool:
        """Return True iff `foundry_pos` has at least one passable cardinal neighbour.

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

        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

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
            if self.entity_map.get((nx, ny), E_NONE) not in (E_NONE, E_ROAD):
                continue
            if self.temp_entity_map.get((nx, ny), E_NONE) == E_BUILDER_BOT:
                continue
            return True
        return False

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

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

        ti_tiles = []  # (x, y, dx, dy, dsq)
        ax_tiles = []
        for (tx, ty), terr in self.terrain_map.items():
            if terr != T_ORE_TI and terr != T_ORE_AX:
                continue
            if (tx, ty) in self.forbidden_tiles:
                continue
            if (tx, ty) in self.unreachable_tiles:
                continue
            if self.entity_map.get((tx, ty), E_NONE) not in (E_NONE, E_ROAD):
                continue
    
            dx = tx - cx
            dy = ty - cy
            dsq = dx * dx + dy * dy
            if dsq == 0:
                continue
            entry = (tx, ty, dx, dy, dsq)
            if terr == T_ORE_TI:
                ti_tiles.append(entry)
            else:
                ax_tiles.append(entry)

        if not ti_tiles or not ax_tiles:
            return None

        scored = []
        for tx, ty, tdx, tdy, tdsq in ti_tiles:
            for ax_x, ax_y, adx, ady, adsq in ax_tiles:
                dot = tdx * adx + tdy * ady
                # cos(angle) = dot / sqrt(tdsq * adsq) >= cos(135°) = -sqrt(0.5)
                # If dot >= 0 the angle is ≤ 90° — always satisfies ≤ 135°.
                # Else need dot² ≤ 0.5 * tdsq * adsq (squaring flips inequality
                # because both sides are negative; the floor on dot becomes a
                # ceiling on |dot|).
                if dot < 0 and dot * dot > _COS_135_SQ * tdsq * adsq:
                    continue
                ddx = tx - ax_x
                ddy = ty - ax_y
                pair_dsq = ddx * ddx + ddy * ddy
                scored.append((pair_dsq, tx, ty, ax_x, ax_y))

        if not scored:
            return None

        scored.sort(key=lambda e: e[0])
        return [
            (Position(tx, ty), Position(ax_x, ax_y))
            for _, tx, ty, ax_x, ax_y in scored[:3]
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
            foundry = self._axc_pick_foundry_tile(ct, ax_pos)
            if foundry == "resume":
                return "resume"
            if foundry is None:
                continue
            return (ti_pos, ax_pos, Position(foundry[0], foundry[1]))

        return None

