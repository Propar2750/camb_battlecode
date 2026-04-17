# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Marker guard mixin: protect and restore the bulletin marker.

The bulletin tile carries the role+symmetry marker that every new bot reads on
spawn, and the scout uses it to report symmetry back. Losing it means every
subsequent spawn falls back to ROLE_HARVESTER. The marker guard is spawned
on-demand once, by CoreMixin, when the core detects enemies; it patrols around
the bulletin tile and clears anything enemy that lands on it. The core (not
the guard) restores the marker itself via its cached _last_marker_value.

Phases (self._mg_phase):
    None           — idle patrol around the bulletin tile (dist²<=2), or walk
                     back toward it if further out.
    "attack"       — standing ON the bulletin tile, firing at an enemy building
                     that was placed there. Builder bots can't attack impassable
                     enemies from adjacent tiles, so we walk onto the tile and
                     fire from own position.
    "retreat"      — after destroying/seeing the tile clear, step off in any
                     available direction.
    "heal_walk"    — walking to a damaged friendly. Interrupted if bulletin
                     comes under threat.
    "heal"         — in range (dist²<=2); heal the target.

Public API (MarkerGuardMixin):
    _run_marker_guard(ct)         — dispatch entry from main.run().
    _find_damaged_friendly(ct)    — shared with DefenderMixin (overrides it;
                                    returns closest damaged friendly in vision).

State on self:
    self.bulletin_tile (set once in _init_bot).
    self._mg_phase, self._mg_heal_target.

Interactions:
    - The core re-places the marker (via CoreMixin._run_core) when the guard
      clears the tile; the guard itself never writes a marker.
    - Calls _astar_harness from navigation.py.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import DIRECTIONS

if TYPE_CHECKING:
    from typing import Optional


class MarkerGuardMixin:
    """Mixin for marker guard role: protect/restore the bulletin marker, heal when idle.

    State: _mg_phase ("attack"|"retreat"|"heal"|"heal_walk"|None), _mg_heal_target.
    """

    bulletin_tile: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _mg_phase: Optional[str]
    _mg_heal_target: Optional[tuple]

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> Optional[Position]: ...

    def _find_damaged_friendly(self, ct: Controller) -> Optional[tuple]:
        """Scan vision for the closest damaged friendly building or unit.
        Returns (x, y) of the closest damaged entity, or None."""
        pos = ct.get_position()
        my_team = ct.get_team()
        best = None
        best_dist = float('inf')

        for eid in ct.get_nearby_buildings():
            if ct.get_team(eid) != my_team:
                continue
            if ct.get_hp(eid) >= ct.get_max_hp(eid):
                continue
            epos = ct.get_position(eid)
            d = pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best = (epos.x, epos.y)

        for eid in ct.get_nearby_units():
            if ct.get_team(eid) != my_team:
                continue
            if ct.get_hp(eid) >= ct.get_max_hp(eid):
                continue
            epos = ct.get_position(eid)
            d = pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best = (epos.x, epos.y)

        return best

    def _run_marker_guard(self, ct: Controller):
        """Marker guard: stays near the bulletin tile and clears threats.
        If an enemy builds on the tile, walks onto it, fires until destroyed,
        then steps back off. Does NOT re-place the marker — the core handles that.
        When idle, walks to and heals nearby damaged friendly entities."""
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
                elif ct.get_team(bid) == ct.get_team():
                    # Friendly non-marker — step off, destroy next round from adjacent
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

        # --- Phase: healing a damaged entity ---
        if self._mg_phase == "heal":
            tx, ty = self._mg_heal_target
            target_pos = Position(tx, ty)
            if ct.can_heal(target_pos):
                ct.heal(target_pos)
                return
            # Target fully healed or gone — clear and fall through to guarding
            self._mg_phase = None
            self._mg_heal_target = None

        # --- Phase: walking to a damaged entity ---
        if self._mg_phase == "heal_walk":
            # Check if bulletin tile is under threat — interrupt heal walk
            if dist_sq <= 20:  # bulletin in vision
                bid = ct.get_tile_building_id(self.bulletin_tile)
                if bid is not None:
                    etype = ct.get_entity_type(bid)
                    if not (etype == EntityType.MARKER and ct.get_team(bid) == ct.get_team()):
                        # Enemy on bulletin — abort healing, go defend
                        self._mg_phase = None
                        self._mg_heal_target = None
                        # Fall through to normal guarding logic below

            if self._mg_phase == "heal_walk":
                tx, ty = self._mg_heal_target
                target_pos = Position(tx, ty)
                hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2

                # Check target still damaged and in vision
                if ct.is_in_vision(target_pos):
                    bid = ct.get_tile_building_id(target_pos)
                    uid = ct.get_tile_builder_bot_id(target_pos)
                    target_id = bid or uid
                    if target_id is None or ct.get_hp(target_id) >= ct.get_max_hp(target_id):
                        # Target gone or fully healed
                        self._mg_phase = None
                        self._mg_heal_target = None
                        # Fall through
                    elif hdist <= 2:
                        # In heal range — switch to heal phase
                        self._mg_phase = "heal"
                        if ct.can_heal(target_pos):
                            ct.heal(target_pos)
                        return
                    else:
                        # Walk toward target
                        map_w = ct.get_map_width()
                        map_h = ct.get_map_height()
                        nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                                  self.terrain_map, self.entity_map,
                                                  map_w, map_h, self.temp_entity_map)
                        if nxt and nxt is not False:
                            move_pos = Position(nxt[0], nxt[1])
                            move_dir = pos.direction_to(move_pos)
                            if ct.can_build_road(move_pos):
                                ct.build_road(move_pos)
                            if ct.can_move(move_dir):
                                ct.move(move_dir)
                        return
                else:
                    # Target out of vision — give up
                    self._mg_phase = None
                    self._mg_heal_target = None

        # --- Normal guarding from adjacent (dist²≤2) ---
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.MARKER and ct.get_team(bid) == ct.get_team():
                    # Bulletin safe — check for damaged friendlies to heal
                    damaged = self._find_damaged_friendly(ct)
                    if damaged:
                        self._mg_heal_target = damaged
                        dx, dy = damaged
                        hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
                        if hdist <= 2:
                            self._mg_phase = "heal"
                            target_pos = Position(dx, dy)
                            if ct.can_heal(target_pos):
                                ct.heal(target_pos)
                        else:
                            self._mg_phase = "heal_walk"
                        return
                    # Patrol: move to a different adjacent tile of the marker
                    for d in DIRECTIONS:
                        adj = self.bulletin_tile.add(d)
                        if adj.x == pos.x and adj.y == pos.y:
                            continue
                        move_dir = pos.direction_to(adj)
                        if ct.can_build_road(adj):
                            ct.build_road(adj)
                        if ct.can_move(move_dir):
                            ct.move(move_dir)
                            break
                    return
                # Friendly non-marker building — destroy it from adjacent
                if ct.get_team(bid) == ct.get_team():
                    if ct.can_destroy(self.bulletin_tile):
                        ct.destroy(self.bulletin_tile)
                    return
                # Enemy building — walk onto tile to fire from own tile
                move_dir = pos.direction_to(self.bulletin_tile)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                    self._mg_phase = "attack"
                return
            # Tile is empty — check for damaged friendlies while waiting
            damaged = self._find_damaged_friendly(ct)
            if damaged:
                self._mg_heal_target = damaged
                dx, dy = damaged
                hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
                if hdist <= 2:
                    self._mg_phase = "heal"
                    target_pos = Position(dx, dy)
                    if ct.can_heal(target_pos):
                        ct.heal(target_pos)
                else:
                    self._mg_phase = "heal_walk"
                return
            # Patrol: move to a different adjacent tile of the marker
            for d in DIRECTIONS:
                adj = self.bulletin_tile.add(d)
                if adj.x == pos.x and adj.y == pos.y:
                    continue
                move_dir = pos.direction_to(adj)
                if ct.can_build_road(adj):
                    ct.build_road(adj)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                    break
            return

        # Not near bulletin tile — walk toward it
        # But also scan for damaged friendlies along the way
        damaged = self._find_damaged_friendly(ct)
        if damaged:
            dx, dy = damaged
            hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
            if hdist <= 2:
                # Can heal right now — do it before continuing walk
                self._mg_phase = "heal"
                self._mg_heal_target = damaged
                target_pos = Position(dx, dy)
                if ct.can_heal(target_pos):
                    ct.heal(target_pos)
                return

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
