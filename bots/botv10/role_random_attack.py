# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Random attack role (stub)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller

from constants import (
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
    _CARDINAL_DELTAS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    E_HARVESTER, ENEMY_OFFSET, T_ORE_TI,
)

if TYPE_CHECKING:
    from typing import Optional
    from cambc import Position


class RandomAttackMixin:
    """Mixin for random attack role. Stub — does nothing for now."""

    core_pos: Optional[Position]
    known_symmetry: int
    _ra_enemy_core: Optional[tuple]
    entity_map: dict
    terrain_map: dict

    def _ra_compute_enemy_core(self, ct: Controller):
        """Derive enemy core position from known symmetry (or assume rotation)."""
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        cx, cy = self.core_pos.x, self.core_pos.y
        sym = self.known_symmetry if self.known_symmetry != 0 else SYM_ROTATION
        if sym == SYM_ROTATION:
            self._ra_enemy_core = (map_w - 1 - cx, map_h - 1 - cy)
        elif sym == SYM_VERTICAL:
            self._ra_enemy_core = (cx, map_h - 1 - cy)
        elif sym == SYM_HORIZONTAL:
            self._ra_enemy_core = (map_w - 1 - cx, cy)
        else:
            self._ra_enemy_core = (map_w - 1 - cx, map_h - 1 - cy)

    def _ra_is_valid_target(self, x, y):
        """Check if a Ti ore tile is a valid target for sentinel placement.
        Valid if it has an enemy harvester and at least one adjacent tile is passable."""
        if self.terrain_map.get((x, y)) != T_ORE_TI:
            return False
        if self.entity_map.get((x, y)) != E_HARVESTER + ENEMY_OFFSET:
            return False
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = x + dx, y + dy
            terrain = self.terrain_map.get((nx, ny), 0)
            entity = self.entity_map.get((nx, ny), 0)
            if terrain not in _IMPASSABLE_TERRAIN and entity not in _IMPASSABLE_ENTITIES:
                return True
        return False

    def _run_random_attack(self, ct: Controller):
        return
