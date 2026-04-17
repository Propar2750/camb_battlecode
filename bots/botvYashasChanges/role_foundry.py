# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Foundry builder mixin — ring-tile-driven.

The core maintains a per-ring-tile checklist of titanium/raw-axionite deliveries.
Once any ring tile has seen Ti AND any ring tile has seen raw Ax, the core
spawns a foundry-builder and encodes (task_mode, ring_index) in the bulletin:

  TASK_FOUNDRY  — the selected ring tile has both flags. The bot replaces its
                  conveyor with a splitter that keeps feeding the core, places
                  a foundry on a perpendicular side, wires it back to core,
                  then self-destructs.

  TASK_MERGE    — no "both flags" tile exists yet, but a ring tile carries only
                  raw ax. The bot destroys that conveyor and redirects the
                  stream into an adjacent friendly conveyor (creating a merged
                  stream that will eventually set both flags on one tile).
                  Then self-destructs.

The bot runs a small phase machine driven by self._fb_phase:
  "nav"      -> walk to the ring tile
  "splitter" -> destroy ring conveyor, place splitter (foundry task only)
  "foundry"  -> pick perpendicular tile, place foundry
  "connect"  -> build conveyor from foundry back to a core-adjacent tile
  "merge"    -> destroy ring conveyor, rebuild pointing at a merge neighbour
  "done"     -> ct.self_destruct()
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position, ResourceType

from constants import (
    DIRECTIONS, CARDINALS, _CARDINAL_DELTAS,
    _DELTA_TO_DIRECTION, _DIRECTION_TO_DELTA,
    T_UNKNOWN, T_WALL,
    E_NONE, E_CONVEYOR, E_SPLITTER, E_BRIDGE, E_ROAD,
    E_ARMOURED_CONVEYOR, ENEMY_OFFSET,
    _ENEMY_PASSABLE, _ENEMY_MARKER,
    RING_TILE_OFFSETS, TASK_FOUNDRY, TASK_MERGE,
)
from pathfinding import dbg

if TYPE_CHECKING:
    from typing import Optional


# Entities that count as "a friendly conveyor-like building" for merge / connect
# checks.  Splitters and armoured conveyors route resources too.
_FRIENDLY_CONV_LIKE_ENTS = (
    EntityType.CONVEYOR, EntityType.SPLITTER,
    EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE,
)


class FoundryBuilderMixin:
    """Mixin for foundry builder role (ring-tile driven)."""

    core_pos: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _fb_task_mode: Optional[int]
    _fb_ring_index: Optional[int]
    _fb_target_pos: Optional[tuple]
    _fb_target_dir: object  # Direction or None
    _fb_phase: str
    _fb_foundry_target: Optional[tuple]
    _fb_stepped_off: bool
    _fb_merge_dir: object  # Direction or None
    _conveyor_mode: bool
    _my_chain_tiles: set
    _my_bridge_tiles: set
    _conveyor_path: Optional[list]
    _conveyor_cache_pos: Optional[tuple]
    _conv_astar_saved: Optional[tuple]
    _is_merge_chain: bool
    _conv_stuck_count: int
    _walk_waypoint: Optional[tuple]
    _astar_saved: Optional[tuple]
    _intermediate_goal: Optional[tuple]

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def _run_foundry_builder(self, ct: Controller):
        # Compute absolute ring-tile position from the index the core packed
        # into our marker. Done once, on the first run() call.
        if self._fb_target_pos is None:
            if not self._fb_init_target(ct):
                # Marker was unreadable / core_pos unknown — nothing to do.
                dbg(f"FB R{ct.get_current_round()} self_destruct task={self._fb_task_mode} target={self._fb_target_pos}")
                ct.self_destruct()
                return

        phase = self._fb_phase
        if phase == "nav":
            self._fb_run_nav(ct)
        elif phase == "splitter":
            self._fb_run_splitter(ct)
        elif phase == "foundry":
            self._fb_run_foundry(ct)
        elif phase == "connect":
            self._fb_run_connect(ct)
        elif phase == "merge":
            self._fb_run_merge(ct)
        elif phase == "done":
            ct.self_destruct()

    # ------------------------------------------------------------------
    # One-time target init
    # ------------------------------------------------------------------

    def _fb_init_target(self, ct: Controller) -> bool:
        """Turn the ring-tile index from the bulletin into an absolute position
        and choose the starting phase based on task mode. Returns False if we
        cannot determine a target (in which case the caller should self-destruct)."""
        if self.core_pos is None:
            return False
        if self._fb_ring_index is None or self._fb_task_mode is None:
            return False
        if not (0 <= self._fb_ring_index < len(RING_TILE_OFFSETS)):
            return False
        dx, dy = RING_TILE_OFFSETS[self._fb_ring_index]
        tx, ty = self.core_pos.x + dx, self.core_pos.y + dy
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        if not (0 <= tx < map_w and 0 <= ty < map_h):
            return False
        self._fb_target_pos = (tx, ty)
        self._fb_phase = "nav"
        return True

    # ------------------------------------------------------------------
    # Phase: nav
    # ------------------------------------------------------------------

    def _fb_run_nav(self, ct: Controller):
        """Walk toward the target ring tile. Transition to task-specific phase
        once we're adjacent (dist² ≤ 2)."""
        pos = ct.get_position()
        tx, ty = self._fb_target_pos
        dist_sq = (tx - pos.x) ** 2 + (ty - pos.y) ** 2

        if dist_sq <= 2:
            # Remember the current conveyor's direction BEFORE anyone destroys
            # it — we need it to orient the splitter / build a replacement.
            target_pos = Position(tx, ty)
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None and ct.get_team(bid) == ct.get_team():
                etype = ct.get_entity_type(bid)
                if etype in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR):
                    try:
                        self._fb_target_dir = ct.get_direction(bid)
                    except Exception:
                        pass
            self._fb_phase = "splitter" if self._fb_task_mode == TASK_FOUNDRY else "merge"
            return

        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing, wait for next round
        if nxt is None:
            # Unreachable — give up.
            self._fb_phase = "done"
            return
        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Phase: splitter (TASK_FOUNDRY only)
    # ------------------------------------------------------------------

    def _fb_run_splitter(self, ct: Controller):
        """Destroy the ring conveyor, place a splitter with primary direction
        matching the original conveyor so titanium keeps flowing into core."""
        pos = ct.get_position()
        tx, ty = self._fb_target_pos
        target_pos = Position(tx, ty)
        dist_sq = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
        if dist_sq > 2:
            # Lost adjacency — go back to nav.
            self._fb_phase = "nav"
            return

        bid = ct.get_tile_building_id(target_pos)
        etype = ct.get_entity_type(bid) if bid is not None else None
        team_ok = (bid is not None and ct.get_team(bid) == ct.get_team())

        # Already a splitter — skip to foundry placement.
        if team_ok and etype == EntityType.SPLITTER:
            try:
                self._fb_target_dir = ct.get_direction(bid)
            except Exception:
                pass
            self._fb_phase = "foundry"
            return

        # Friendly conveyor/armoured-conveyor/bridge still there — destroy it.
        if team_ok and etype in _FRIENDLY_CONV_LIKE_ENTS:
            try:
                self._fb_target_dir = ct.get_direction(bid)
            except Exception:
                pass
            if ct.can_destroy(target_pos):
                ct.destroy(target_pos)
            return

        # Enemy building on the tile — can't proceed.
        if bid is not None and ct.get_team(bid) != ct.get_team():
            self._fb_phase = "done"
            return

        # Tile is clear. Place the splitter.
        if self._fb_target_dir is None:
            # We never saw the original conveyor — give up rather than pick a
            # random direction that might route away from core.
            self._fb_phase = "done"
            return
        split_ti, _ = ct.get_splitter_cost()
        if not self._check_ti_reserve(ct, split_ti):
            return
        if ct.can_build_splitter(target_pos, self._fb_target_dir):
            ct.build_splitter(target_pos, self._fb_target_dir)
            self._fb_phase = "foundry"
            self._fb_stepped_off = False

    # ------------------------------------------------------------------
    # Phase: foundry
    # ------------------------------------------------------------------

    def _fb_count_upstream_feeders(self, ct: Controller, tx: int, ty: int) -> int:
        """Count friendly conveyors/bridges that currently output INTO (tx,ty)."""
        my_team = ct.get_team()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        count = 0
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = tx + ddx, ty + ddy
            if not (0 <= nx < map_w and 0 <= ny < map_h):
                continue
            npos = Position(nx, ny)
            bid = ct.get_tile_building_id(npos)
            if bid is None or ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in (EntityType.CONVEYOR, EntityType.SPLITTER,
                         EntityType.ARMOURED_CONVEYOR):
                try:
                    d = ct.get_direction(bid)
                except Exception:
                    continue
                delta = _DIRECTION_TO_DELTA.get(d)
                if delta is None:
                    continue
                if nx + delta[0] == tx and ny + delta[1] == ty:
                    count += 1
            elif etype == EntityType.BRIDGE:
                bt = ct.get_bridge_target(bid)
                if bt is not None and bt.x == tx and bt.y == ty:
                    count += 1
        return count

    def _fb_pick_foundry_tile(self, ct: Controller):
        """Return (fx, fy) of the perpendicular tile that should host the foundry,
        or None if no valid option.

        Preference order:
          1. Both perpendiculars vacant: pick left.
          2. Exactly one vacant: pick it.
          3. Both non-vacant: pick the side with fewer upstream feeders (ties go left).
             Caller is responsible for destroying the existing building first.
        """
        tx, ty = self._fb_target_pos
        primary = _DIRECTION_TO_DELTA.get(self._fb_target_dir)
        if primary is None:
            return None
        # Left perpendicular = rotate primary 90° CCW; right = 90° CW.
        ldx, ldy = primary[1], -primary[0]
        rdx, rdy = -primary[1], primary[0]
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        def classify(px, py):
            """Return (vacant, feeder_count) for the perpendicular candidate."""
            if not (0 <= px < map_w and 0 <= py < map_h):
                return (False, 99)
            if self.terrain_map.get((px, py), T_UNKNOWN) == T_WALL:
                return (False, 99)
            ent = self.entity_map.get((px, py), E_NONE)
            if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                return (False, 99)  # enemy occupation — skip
            # Vacant: empty, road, or just an enemy marker we can overwrite.
            if ent in (E_NONE, E_ROAD, _ENEMY_MARKER):
                return (True, 0)
            # Non-vacant friendly structure — count feeders for tie-break.
            feeders = self._fb_count_upstream_feeders(ct, px, py)
            return (False, feeders)

        lx, ly = tx + ldx, ty + ldy
        rx, ry = tx + rdx, ty + rdy
        lv, lf = classify(lx, ly)
        rv, rf = classify(rx, ry)

        if lv and rv:
            return (lx, ly)
        if lv:
            return (lx, ly)
        if rv:
            return (rx, ry)
        # Both non-vacant — choose the side with fewer feeders (ties go left).
        if lf <= rf:
            return (lx, ly) if lf < 99 else None
        return (rx, ry) if rf < 99 else None

    def _fb_run_foundry(self, ct: Controller):
        """Place the foundry on a chosen perpendicular tile."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        if self._fb_foundry_target is None:
            picked = self._fb_pick_foundry_tile(ct)
            if picked is None:
                # No viable perpendicular — give up rather than leave things broken.
                self._fb_phase = "done"
                return
            self._fb_foundry_target = picked

        fx, fy = self._fb_foundry_target
        target_pos = Position(fx, fy)
        dist_sq = (fx - pos.x) ** 2 + (fy - pos.y) ** 2
        ent = self.entity_map.get((fx, fy), E_NONE)

        # Walk closer if we're not adjacent yet.
        if dist_sq > 2:
            nxt = self._astar_harness(pos.x, pos.y, fx, fy,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt is False:
                return
            if nxt is None:
                self._fb_phase = "done"
                return
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # Standing on the target tile — step off before building the foundry
        # (foundry is non-walkable, can't build on our own tile).
        if dist_sq == 0:
            if E_NONE < ent < ENEMY_OFFSET and ent != E_ROAD:
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                return
            for d in CARDINALS:
                step_pos = pos.add(d)
                sx, sy = step_pos.x, step_pos.y
                if not (0 <= sx < map_w and 0 <= sy < map_h):
                    continue
                if (sx, sy) == self._fb_target_pos:
                    continue  # don't step onto our splitter
                step_ent = self.entity_map.get((sx, sy), E_NONE)
                if step_ent in (E_CONVEYOR, E_SPLITTER, E_BRIDGE):
                    continue
                if self.terrain_map.get((sx, sy), T_UNKNOWN) == T_WALL:
                    continue
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(step_pos):
                    ct.build_road(step_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._fb_stepped_off = True
                    return
            return

        # Adjacent — clear any friendly building first, then build.
        bid = ct.get_tile_building_id(target_pos)
        if bid is not None:
            etype = ct.get_entity_type(bid)
            if etype == EntityType.FOUNDRY and ct.get_team(bid) == ct.get_team():
                self._fb_phase = "connect"
                self._fb_stepped_off = False
                return
            if ct.get_team(bid) == ct.get_team():
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                return
            # Enemy structure — bail out.
            self._fb_phase = "done"
            return

        foundry_ti, _ = ct.get_foundry_cost()
        if not self._check_ti_reserve(ct, foundry_ti):
            return
        if ct.can_build_foundry(target_pos):
            ct.build_foundry(target_pos)
            self._fb_phase = "connect"
            self._fb_stepped_off = False

    # ------------------------------------------------------------------
    # Phase: connect
    # ------------------------------------------------------------------

    def _fb_foundry_already_wired(self, ct: Controller) -> bool:
        """Return True if the foundry already has an adjacent receiver for its
        refined-ax output. That can be either a core tile (auto-delivery) or a
        friendly conveyor/splitter/bridge other than the splitter we placed."""
        if self._fb_foundry_target is None:
            return False
        fx, fy = self._fb_foundry_target
        sx, sy = self._fb_target_pos
        cx = self.core_pos.x if self.core_pos is not None else -99
        cy = self.core_pos.y if self.core_pos is not None else -99
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = fx + ddx, fy + ddy
            # Core is 3x3 centred at core_pos — any tile within Chebyshev 1 is core.
            if abs(nx - cx) <= 1 and abs(ny - cy) <= 1:
                return True
            if (nx, ny) == (sx, sy):
                continue  # splitter is the input side, not a valid output receiver
            ent = self.entity_map.get((nx, ny), E_NONE)
            if ent in (E_CONVEYOR, E_SPLITTER, E_BRIDGE, E_ARMOURED_CONVEYOR):
                return True
        return False

    def _fb_run_connect(self, ct: Controller):
        """Ensure the foundry's refined-ax output has a conveyor path to core."""
        # Foundries are adjacent to the splitter (on the ring), so most of the
        # time the foundry already sits next to another core-adjacent conveyor
        # or the core tiles themselves. In that common case we're done.
        if self._fb_foundry_already_wired(ct):
            self._fb_phase = "done"
            return

        # Otherwise lean on the harvester mixin's generic conveyor-build path.
        # Initialize it on the first entry.
        if not self._conveyor_mode:
            fx, fy = self._fb_foundry_target
            self._conveyor_mode = True
            self._my_chain_tiles = set()
            self._my_chain_tiles.add(self._fb_target_pos)  # splitter is our input, not a merge target
            self._my_bridge_tiles = set()
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._conv_astar_saved = None
            self._is_merge_chain = False
            self._conv_stuck_count = 0
            self._walk_waypoint = None
            self._harvester_pos = (fx, fy)  # treat foundry as the source tile
            self._conv_start_tile = None
            self._bad_merge_edges = set()
            return

        self._run_conveyor_build(ct)
        if not self._conveyor_mode:
            self._fb_phase = "done"

    # ------------------------------------------------------------------
    # Phase: merge  (TASK_MERGE)
    # ------------------------------------------------------------------

    def _fb_pick_merge_direction(self, ct: Controller):
        """Choose a cardinal direction from the target ring tile that points at
        an adjacent friendly conveyor/splitter/bridge whose input side faces us.
        Returns a Direction, or None."""
        my_team = ct.get_team()
        tx, ty = self._fb_target_pos
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        # Skip directions pointing at the core — that's the original problem.
        if self.core_pos is not None:
            cx, cy = self.core_pos.x, self.core_pos.y
        else:
            cx, cy = -99, -99

        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = tx + ddx, ty + ddy
            if not (0 <= nx < map_w and 0 <= ny < map_h):
                continue
            # Skip core tiles.
            if abs(nx - cx) <= 1 and abs(ny - cy) <= 1:
                continue
            npos = Position(nx, ny)
            bid = ct.get_tile_building_id(npos)
            if bid is None or ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR):
                continue
            # Don't point at a conveyor whose output aims back at us (would loop).
            try:
                nd = ct.get_direction(bid)
            except Exception:
                continue
            ndelta = _DIRECTION_TO_DELTA.get(nd)
            if ndelta is not None:
                if nx + ndelta[0] == tx and ny + ndelta[1] == ty:
                    continue
            return _DELTA_TO_DIRECTION.get((ddx, ddy))
        return None

    def _fb_run_merge(self, ct: Controller):
        """Break the raw-ax-only ring conveyor and rebuild it pointing at an
        adjacent friendly conveyor so the stream merges into another lane."""
        pos = ct.get_position()
        tx, ty = self._fb_target_pos
        target_pos = Position(tx, ty)
        dist_sq = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
        if dist_sq > 2:
            self._fb_phase = "nav"
            return

        # Pick merge direction as soon as we're adjacent, before destroying the
        # original (so get_direction on neighbours is still meaningful).
        if self._fb_merge_dir is None:
            self._fb_merge_dir = self._fb_pick_merge_direction(ct)
            if self._fb_merge_dir is None:
                # No viable merge neighbour — can't consolidate, bail out.
                self._fb_phase = "done"
                return

        bid = ct.get_tile_building_id(target_pos)
        etype = ct.get_entity_type(bid) if bid is not None else None
        team_ok = (bid is not None and ct.get_team(bid) == ct.get_team())

        if team_ok and etype in _FRIENDLY_CONV_LIKE_ENTS:
            if ct.can_destroy(target_pos):
                ct.destroy(target_pos)
            return

        if bid is not None and not team_ok:
            self._fb_phase = "done"
            return

        # Tile is clear — build a new conveyor pointing at the merge neighbour.
        conv_ti, _ = ct.get_conveyor_cost()
        if not self._check_ti_reserve(ct, conv_ti):
            return
        if ct.can_build_conveyor(target_pos, self._fb_merge_dir):
            ct.build_conveyor(target_pos, self._fb_merge_dir)
            self._fb_phase = "done"
