"""Bot v6 — Marker guard mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

if TYPE_CHECKING:
    from typing import Optional


class MarkerGuardMixin:
    """Mixin for marker guard role: protects and restores the bulletin marker."""

    bulletin_tile: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _mg_last_marker_value: Optional[int]

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> Optional[Position]: ...

    def _run_marker_guard(self, ct: Controller):
        """Marker guard: stays near the bulletin tile and protects the marker.
        If an enemy or friendly bot destroys/overwrites the marker, this bot
        destroys whatever is on the tile and re-places the marker."""
        if self.bulletin_tile is None:
            return

        pos = ct.get_position()
        bx, by = self.bulletin_tile.x, self.bulletin_tile.y

        # Read and remember the marker value whenever it's visible and valid
        if ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if (bid is not None
                    and ct.get_entity_type(bid) == EntityType.MARKER
                    and ct.get_team(bid) == ct.get_team()):
                self._mg_last_marker_value = ct.get_marker_value(bid)

        # If within action range (r²=2), guard the marker
        dist_sq = (pos.x - bx) ** 2 + (pos.y - by) ** 2
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.MARKER and ct.get_team(bid) == ct.get_team():
                    return  # marker is fine
                # Something else on the tile — destroy it
                if ct.can_destroy(self.bulletin_tile):
                    ct.destroy(self.bulletin_tile)
                elif ct.can_fire(self.bulletin_tile):
                    ct.fire(self.bulletin_tile)
                return
            # Tile is empty — re-place the marker
            if self._mg_last_marker_value is not None:
                if ct.can_place_marker(self.bulletin_tile):
                    ct.place_marker(self.bulletin_tile, self._mg_last_marker_value)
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
