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

from constants import T_ORE_TI, T_ORE_AX, T_WALL, T_UNKNOWN, E_NONE, E_ROAD, E_BUILDER_BOT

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
        """Ax conveyor builder entry point. Currently a no-op stub."""
        return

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

