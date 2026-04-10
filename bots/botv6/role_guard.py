"""Bot v6 — Marker guard mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import DIRECTIONS

if TYPE_CHECKING:
    from typing import Optional


class MarkerGuardMixin:
    """Mixin for marker guard role: protects and restores the bulletin marker."""

    bulletin_tile: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _mg_phase: Optional[str]

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> Optional[Position]: ...

    def _run_marker_guard(self, ct: Controller):
        """Marker guard: stays near the bulletin tile and clears threats.
        If an enemy builds on the tile, walks onto it, fires until destroyed,
        then steps back off. Does NOT re-place the marker — the core handles that."""
        if self.bulletin_tile is None:
            return

        pos = ct.get_position()
        bx, by = self.bulletin_tile.x, self.bulletin_tile.y
        dist_sq = (pos.x - bx) ** 2 + (pos.y - by) ** 2

        # --- Phase: on bulletin tile, attacking enemy building ---
        if self._mg_phase == "attack":
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.MARKER and ct.get_team(bid) == ct.get_team():
                    # Our marker is back — retreat
                    self._mg_phase = "retreat"
                else:
                    # Enemy building still present — keep firing
                    if ct.can_fire(pos):
                        ct.fire(pos)
                    return
            else:
                # Building destroyed — step off
                self._mg_phase = "retreat"
            # Fall through to retreat

        # --- Phase: step off bulletin tile ---
        if self._mg_phase == "retreat":
            for d in DIRECTIONS:
                if ct.can_move(d):
                    ct.move(d)
                    self._mg_phase = None
                    return
            return  # can't move yet, wait for next round

        # --- Normal guarding from adjacent (dist²≤2) ---
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.MARKER and ct.get_team(bid) == ct.get_team():
                    return  # friendly marker is fine
                # Enemy building — walk onto tile to fire from own tile
                move_dir = pos.direction_to(self.bulletin_tile)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                    self._mg_phase = "attack"
                return
            # Tile is empty — nothing to do, core will re-place
            return

        # Not near bulletin tile — walk toward it
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        nxt = self._astar_harness(pos.x, pos.y, bx, by,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
