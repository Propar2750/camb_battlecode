# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Defender mixin: healer role spawned on-demand when core sees enemies.

The defender is a builder bot whose job is to keep friendly entities alive near
the core. It's spawned by CoreMixin._refresh_spawn_queue when the core detects
enemy units; MAX_DEFENDERS=3, scaled to threat count.

Also used OPPORTUNISTICALLY by harvester roles: harvester / harvester_ax see a
damaged friendly within dist²<=13 → set self._def_phase and delegate to
DefenderMixin._run_defender for that round. So this mixin's API is NOT
role_defender-exclusive.

Phases (self._def_phase):
    None        — idle; scan for damaged or attacked friendly, transition to
                  "heal" or "heal_walk".
    "heal"      — in range (dist²<=2); heal + step adjacent so we don't sit still.
    "heal_walk" — walking toward target; re-plan via A*. If target out of vision,
                  keep walking toward last known position.
    "chase"     — (reserved; unused in current code).

Public API (DefenderMixin):
    _run_defender(ct)                        — role dispatch entry.
    _find_damaged_friendly(ct)               — closest building/unit with HP<max.
    _find_attacked_friendly(ct)              — friendly building near any enemy.
    _defender_walk_toward(ct, tx, ty)        — A* walk with road-building;
                                               fallback to direction_to on None.
                                               Clears _visited_tiles so goals
                                               near visited tiles are reachable.
    _defender_shuffle_step(ct, tx, ty)       — random adjacent step within
                                               heal range, used while healing.

State on self:
    self._def_phase, self._def_heal_target.

Interactions:
    - Calls _astar_harness (navigation.py) for pathfinding.
    - Called from main.run() when role==ROLE_DEFENDER, and inlined from
      _run_harvester/_run_harvester_ax for opportunistic heals.
"""
from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional
import random

from cambc import Controller, Direction, Position

from constants import DIRECTIONS


class DefenderMixin:
    """Mixin for defender role — spawned on-demand when core detects enemies.

    Responsibilities: walks to and heals the closest damaged friendly entity.
    Also exposes helpers (`_find_damaged_friendly`, `_defender_walk_toward`,
    `_defender_shuffle_step`) that other mixins (harvester, offensive defense,
    conveyor attack guardian, marker guard) reuse for opportunistic healing.

    State: _def_phase ("heal" | "heal_walk" | None), _def_heal_target (x,y).
    """

    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    core_pos: Optional[Position]
    _def_phase: Optional[str]
    _def_heal_target: Optional[tuple]
    _visited_tiles: set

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

    def _find_attacked_friendly(self, ct: Controller) -> Optional[tuple]:
        """Find the closest friendly building that has an enemy unit nearby (under attack).
        Returns (x, y) of the friendly building, or None."""
        pos = ct.get_position()
        my_team = ct.get_team()

        # Collect enemy unit positions
        enemy_positions = []
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                enemy_positions.append(ct.get_position(uid))

        if not enemy_positions:
            return None

        # Find friendly buildings near any enemy unit (action r²=2 for builder bots)
        best = None
        best_dist = float('inf')
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            bpos = ct.get_position(bid)
            for epos in enemy_positions:
                if bpos.distance_squared(epos) <= 8:  # within potential threat range
                    d = pos.distance_squared(bpos)
                    if d < best_dist:
                        best_dist = d
                        best = (bpos.x, bpos.y)
                    break  # no need to check more enemies for this building

        return best

    def _defender_shuffle_step(self, ct: Controller, tx: int, ty: int):
        """Step to a random passable tile adjacent to the heal target so the
        defender isn't a stationary target while healing. Stays within
        dist²≤2 of (tx, ty) so heal range is preserved for next round.
        No-op if no passable in-range tile is available."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        dirs = list(DIRECTIONS)
        random.shuffle(dirs)
        for d in dirs:
            adj = pos.add(d)
            nx, ny = adj.x, adj.y
            if not (0 <= nx < map_w and 0 <= ny < map_h):
                continue
            if (nx - tx) ** 2 + (ny - ty) ** 2 > 2:
                continue
            if ct.can_build_road(adj):
                ct.build_road(adj)
            if ct.can_move(d):
                ct.move(d)
                return

    def _defender_walk_toward(self, ct: Controller, tx: int, ty: int):
        """Walk toward (tx, ty) using A*, building roads as needed.
        Falls back to direction_to if A* can't find a path."""
        # Defender doesn't explore — clear visited tiles so A* doesn't reject goals
        self._visited_tiles.clear()

        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing across rounds, wait
        if nxt is not None:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        else:
            # Fallback: walk directly toward target
            target_pos = Position(tx, ty)
            move_dir = pos.direction_to(target_pos)
            if move_dir != Direction.CENTRE:
                adj = pos.add(move_dir)
                if ct.can_build_road(adj):
                    ct.build_road(adj)
                if ct.can_move(move_dir):
                    ct.move(move_dir)

    def _run_defender(self, ct: Controller):
        """Defender: heals damaged friendlies near core."""
        pos = ct.get_position()

        # --- Phase: healing a damaged entity ---
        if self._def_phase == "heal":
            tx, ty = self._def_heal_target
            target_pos = Position(tx, ty)
            if ct.can_heal(target_pos):
                ct.heal(target_pos)
                self._defender_shuffle_step(ct, tx, ty)
                return
            # Target fully healed or gone — clear and rescan
            self._def_phase = None
            self._def_heal_target = None

        # --- Phase: walking to a damaged entity ---
        if self._def_phase == "heal_walk":
            tx, ty = self._def_heal_target
            target_pos = Position(tx, ty)
            hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2

            # If target is in vision, verify it's still damaged
            if ct.is_in_vision(target_pos):
                bid = ct.get_tile_building_id(target_pos)
                uid = ct.get_tile_builder_bot_id(target_pos)
                target_id = bid or uid
                if target_id is None or ct.get_hp(target_id) >= ct.get_max_hp(target_id):
                    # Target gone or fully healed
                    self._def_phase = None
                    self._def_heal_target = None
                elif hdist <= 2:
                    # In heal range
                    self._def_phase = "heal"
                    if ct.can_heal(target_pos):
                        ct.heal(target_pos)
                    self._defender_shuffle_step(ct, tx, ty)
                    return
                else:
                    self._defender_walk_toward(ct, tx, ty)
                    return
            else:
                # Target out of vision — keep walking toward it
                self._defender_walk_toward(ct, tx, ty)
                return

        # --- Default: scan for damaged or attacked friendlies ---
        target = self._find_damaged_friendly(ct)
        if target is None:
            target = self._find_attacked_friendly(ct)

        if target:
            dx, dy = target
            hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
            self._def_heal_target = target
            if hdist <= 2:
                self._def_phase = "heal"
                target_pos = Position(dx, dy)
                if ct.can_heal(target_pos):
                    ct.heal(target_pos)
                self._defender_shuffle_step(ct, dx, dy)
            else:
                self._def_phase = "heal_walk"
                self._defender_walk_toward(ct, dx, dy)
            return

        # Nothing to heal or defend — walk back toward core if too far
        if self.core_pos is not None:
            cdist = pos.distance_squared(self.core_pos)
            if cdist > 20:
                self._defender_walk_toward(ct, self.core_pos.x, self.core_pos.y)
