# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false,reportArgumentType=false

"""Bot v18 — Foundry builder mixin: refine raw axionite via splitter+foundry setup.

Raw axionite flowing through a conveyor toward our core is wasted (it drops at
the core, doesn't refine). The foundry builder converts one ax-carrying chain
into: upstream raw-ax conveyors → splitter (carves off flow onto a side branch)
→ foundry (refines RAW_AXIONITE → REFINED_AXIONITE) → new conveyor chain to core.
Refined axionite is the victory condition tiebreaker AND boosts turret damage.

Triggered by the core spawning exactly one foundry builder (MAX=1) as soon as
self._raw_ax_detected becomes True (core sees raw ax on a nearby conveyor).

Four phases (self._fb_phase in 1..4):
    Phase 1 — FIND & REPLACE CONVEYOR WITH SPLITTER:
        Scan friendly conveyors for one carrying RAW_AXIONITE that isn't on an
        already-processed chain. Walk to it, destroy the conveyor, place a
        splitter oriented so its BACK (input side) faces the upstream feeder
        and its primary direction points toward the foundry location we'll
        pick next. Upstream direction is detected from the neighboring
        conveyor that outputs INTO this tile.

    Phase 2 — PLACE FOUNDRY:
        Foundry goes on ONE of the splitter's 3 output tiles (primary + left/right
        perpendicular). Prefers an empty/road tile, falls back to an existing
        conveyor (destroys it first). Handles "step off target tile and build
        same turn" dance because a bot can't build a non-walkable foundry on
        its own tile.

    Phase 3 — CONNECT FOUNDRY TO CORE:
        Trace the incoming ax chain (BFS upstream from splitter). If the
        foundry already has an adjacent conveyor that ISN'T part of that ax
        chain, it's already connected → phase 4. Otherwise enter _conveyor_mode
        (reusing HarvesterMixin._run_conveyor_build) with _my_chain_tiles
        pre-populated by the ax chain so we don't route THROUGH it.

    Phase 4 — DONE:
        Marker; no further action. The core's periodic scan may trigger another
        foundry builder spawn if another ax chain appears. Chains already
        processed are tracked in self._fb_all_processed_chains.

Public API (FoundryBuilderMixin):
    _run_foundry_builder(ct)          — main dispatch from main.run().

Phase entry points:
    _run_fb_phase1(ct) / _run_fb_phase2(ct) / _run_fb_phase3(ct) / _run_fb_phase4(ct)

Helpers:
    _fb_find_raw_ax_conveyor(ct)      — scan vision for RAW_AXIONITE conveyor,
                                         skipping already-processed chains.
    _fb_find_upstream_dir(ct, tx, ty) — detect upstream feeder direction to
                                         orient the splitter.
    _get_splitter_output_tiles()       — 3 tiles the splitter will dump into.
    _fb_trace_ax_chain(ct)            — BFS upstream via conveyor outputs.

State on self:
    _fb_target_pos (raw-ax conveyor being replaced), _fb_target_dir (Direction
    the splitter should face), _fb_phase (1-4), _fb_foundry_target (chosen
    foundry tile), _fb_stepped_off (flag for the step-off-and-build dance),
    _fb_ax_chain (set of tiles in the current upstream chain),
    _fb_all_processed_chains (union across all foundries this bot built).

Interactions:
    - Reuses HarvesterMixin._run_conveyor_build for phase 3's core connection.
    - Calls SharedBotMixin._check_ti_reserve, _astar_harness.
    - Spawned once by CoreMixin when _raw_ax_detected flips True.
"""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position, ResourceType

from constants import (
    DIRECTIONS, CARDINALS, _CARDINAL_DELTAS,
    _DELTA_TO_DIRECTION, _DIRECTION_TO_DELTA,
    T_UNKNOWN, T_WALL,
    E_NONE, E_CONVEYOR, E_SPLITTER, E_BRIDGE, E_ROAD,
    E_ARMOURED_CONVEYOR, ENEMY_OFFSET,
    _ENEMY_PASSABLE, _ENEMY_MARKER,
)
from pathfinding import dbg

if TYPE_CHECKING:
    from typing import Optional


class FoundryBuilderMixin:
    """Mixin for foundry builder role.

    Four-phase state machine (see module docstring): 1=find+splitter,
    2=foundry, 3=connect, 4=done.

    State: _fb_phase, _fb_target_pos, _fb_target_dir, _fb_foundry_target,
        _fb_stepped_off, _fb_ax_chain, _fb_all_processed_chains.
    """

    core_pos: Optional[Position]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _fb_target_pos: Optional[tuple]
    _fb_target_dir: object  # Direction or None
    _fb_phase: int
    _fb_foundry_target: Optional[tuple]
    _fb_stepped_off: bool
    _fb_ax_chain: set
    _fb_all_processed_chains: set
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

    def _run_foundry_builder(self, ct: Controller):
        """Foundry builder role:
        Phase 1: Find conveyor carrying raw axionite near core, walk to it,
                 destroy it, and place a splitter in its place (same direction).
        Phase 2: Place foundry adjacent to splitter. (TODO)
        """
        if self._fb_phase == 1:
            self._run_fb_phase1(ct)
        elif self._fb_phase == 2:
            self._run_fb_phase2(ct)
        elif self._fb_phase == 3:
            self._run_fb_phase3(ct)
        elif self._fb_phase == 4:
            self._run_fb_phase4(ct)

    def _fb_find_raw_ax_conveyor(self, ct: Controller):
        """Scan visible friendly conveyors for one carrying raw axionite.
        Skips conveyors on already-processed chains.
        Returns (Position, building_id) or (None, None)."""
        my_team = ct.get_team()
        pos = ct.get_position()
        best = None
        best_dist = float('inf')
        best_bid = None
        for bid in ct.get_nearby_buildings():
            etype = ct.get_entity_type(bid)
            if etype != EntityType.CONVEYOR:
                continue
            if ct.get_team(bid) != my_team:
                continue
            res = ct.get_stored_resource(bid)
            if res != ResourceType.RAW_AXIONITE:
                continue
            bpos = ct.get_position(bid)
            if (bpos.x, bpos.y) in self._fb_all_processed_chains:
                continue
            dist = (bpos.x - pos.x) ** 2 + (bpos.y - pos.y) ** 2
            if dist < best_dist:
                best_dist = dist
                best = bpos
                best_bid = bid
        return best, best_bid

    def _fb_find_upstream_dir(self, ct: Controller, tx, ty):
        """Find which cardinal conveyor feeds INTO tile (tx, ty) and return the
        Direction the splitter should face so its back (input) points toward it.

        Only checks cardinal neighbors for conveyors/splitters/armoured conveyors.
        Bridges are NOT handled here — they can be non-cardinal, so the caller
        falls back to the original conveyor direction for the bridge case.

        Returns the splitter primary output Direction, or None."""
        my_team = ct.get_team()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = tx + dx, ty + dy
            if nx < 0 or ny < 0 or nx >= map_w or ny >= map_h:
                continue
            npos = Position(nx, ny)
            if not ct.is_in_vision(npos):
                continue
            bid = ct.get_tile_building_id(npos)
            if bid is None:
                continue
            if ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR):
                continue
            direction = ct.get_direction(bid)
            delta = _DIRECTION_TO_DELTA.get(direction)
            if delta is None:
                continue
            # Does this neighbor output into (tx, ty)?
            out_x, out_y = nx + delta[0], ny + delta[1]
            if out_x == tx and out_y == ty:
                # Upstream is at (nx, ny) relative to (tx, ty) → delta (dx, dy)
                # Splitter back must face toward (dx, dy) = toward upstream
                # Splitter primary direction = opposite
                upstream_dir = _DELTA_TO_DIRECTION.get((dx, dy))
                if upstream_dir is not None:
                    return upstream_dir.opposite()
        return None

    def _run_fb_phase1(self, ct: Controller):
        """Phase 1: find raw-ax conveyor, walk to it, destroy it, place splitter."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Scan for target every round until found ---
        if self._fb_target_pos is None:
            conv_pos, conv_bid = self._fb_find_raw_ax_conveyor(ct)
            if conv_pos is not None:
                self._fb_target_pos = (conv_pos.x, conv_pos.y)
                self._fb_target_dir = ct.get_direction(conv_bid)
            else:
                cx, cy = self.core_pos.x, self.core_pos.y
                nxt = self._astar_harness(pos.x, pos.y, cx, cy,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt and nxt is not False:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    road_ti, _ = ct.get_road_cost()
                    if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                return

        tx, ty = self._fb_target_pos
        target_pos = Position(tx, ty)
        dx, dy = tx - pos.x, ty - pos.y
        dist_sq = dx * dx + dy * dy
        ent = self.entity_map.get((tx, ty), E_NONE)

        # --- On target tile (dist² == 0) ---
        if dist_sq == 0:
            # Enemy building on tile we're standing on → fire at it
            if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                if ct.can_fire(target_pos):
                    ct.fire(target_pos)
                return
            # Friendly building → destroy it
            if E_NONE < ent < ENEMY_OFFSET:
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                else:
                    return
            # Clear → check funds, step off + build same turn
            splitter_dir = self._fb_target_dir
            if splitter_dir is None:
                return
            split_ti, _ = ct.get_splitter_cost()
            if ct.get_action_cooldown() != 0 or not self._check_ti_reserve(ct, split_ti):
                return
            ti, _ = ct.get_global_resources()
            if ti < split_ti:
                return
            for d in DIRECTIONS:
                if ct.can_move(d):
                    ct.move(d)
                    if ct.can_build_splitter(target_pos, splitter_dir):
                        ct.build_splitter(target_pos, splitter_dir)
                        self._fb_phase = 2
                    return
            return

        # --- Adjacent (dist² ≤ 2) ---
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.SPLITTER:
                    self._fb_phase = 2
                    return
                # Still a conveyor — detect upstream BEFORE destroying
                if etype == EntityType.CONVEYOR and ct.get_team(bid) == ct.get_team():
                    original_dir = self._fb_target_dir
                    upstream_dir = self._fb_find_upstream_dir(ct, tx, ty)
                    if upstream_dir is not None:
                        self._fb_target_dir = upstream_dir
                    else:
                        self._fb_target_dir = original_dir
                    if ct.can_destroy(target_pos):
                        ct.destroy(target_pos)
                    return
                # Enemy passable → walk onto it (fire from on top next round)
                if ent in _ENEMY_PASSABLE or ent == _ENEMY_MARKER:
                    move_dir = pos.direction_to(target_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                    return
                # Enemy impassable → can't reach, retarget
                if ent >= ENEMY_OFFSET:
                    self._fb_target_pos = None
                    self._astar_saved = None
                    return
                # Other friendly building — destroy it
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                return

            # Tile is now empty — place splitter
            splitter_dir = self._fb_target_dir
            if splitter_dir is None:
                return
            split_ti, _ = ct.get_splitter_cost()
            if self._check_ti_reserve(ct, split_ti) and ct.can_build_splitter(target_pos, splitter_dir):
                ct.build_splitter(target_pos, splitter_dir)
                self._fb_phase = 2
            return

        # --- Walk toward target conveyor (dist² > 2) ---
        nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return
        if nxt is None:
            self._fb_target_pos = None
            return
        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _get_splitter_output_tiles(self):
        """Return the 3 output tile positions of the splitter at _fb_target_pos.
        Splitter outputs to: primary direction, left perpendicular, right perpendicular.
        Returns list of (x, y) tuples."""
        tx, ty = self._fb_target_pos
        primary_delta = _DIRECTION_TO_DELTA[self._fb_target_dir]
        # Primary output tile
        px, py = tx + primary_delta[0], ty + primary_delta[1]
        # Perpendicular: rotate primary delta 90° left and right
        # (dx, dy) rotated 90° left = (dy, -dx), rotated 90° right = (-dy, dx)
        ldx, ldy = primary_delta[1], -primary_delta[0]
        rdx, rdy = -primary_delta[1], primary_delta[0]
        return [
            (px, py),                    # primary output
            (tx + ldx, ty + ldy),        # left perpendicular
            (tx + rdx, ty + rdy),        # right perpendicular
        ]

    def _run_fb_phase2(self, ct: Controller):
        """Phase 2: Place foundry on one of the splitter's 3 output tiles.
        Priority: empty/road tile first, then conveyor tile (destroy it first).
        Target is chosen once and saved to avoid re-picking a different tile."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Pick target tile once and save ---
        if self._fb_foundry_target is None:
            output_tiles = self._get_splitter_output_tiles()
            empty_tile = None
            conveyor_tile = None
            for (ox, oy) in output_tiles:
                if ox < 0 or ox >= map_w or oy < 0 or oy >= map_h:
                    continue
                t = self.terrain_map.get((ox, oy), T_UNKNOWN)
                if t == T_WALL:
                    continue
                ent = self.entity_map.get((ox, oy), E_NONE)
                # Enemy markers don't block builds — treat as empty.
                if ent in (E_NONE, E_ROAD, _ENEMY_MARKER) and empty_tile is None:
                    empty_tile = (ox, oy)
                elif ent == E_CONVEYOR and conveyor_tile is None:
                    conveyor_tile = (ox, oy)

            target = empty_tile if empty_tile is not None else conveyor_tile
            if target is None:
                return
            self._fb_foundry_target = target

        fx, fy = self._fb_foundry_target
        target_pos = Position(fx, fy)
        dx, dy = fx - pos.x, fy - pos.y
        dist_sq = dx * dx + dy * dy

        ent = self.entity_map.get((fx, fy), E_NONE)

        # --- On target tile (dist² == 0): step off + build ---
        if dist_sq == 0:
            # Enemy building on tile → fire at it (must be passable since we're on it)
            if ent >= ENEMY_OFFSET and ent != _ENEMY_MARKER:
                if ct.can_fire(target_pos):
                    ct.fire(target_pos)
                return
            # Friendly non-road building → destroy first
            if E_NONE < ent < ENEMY_OFFSET and ent != E_ROAD:
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                else:
                    return
            # Check funds before stepping off
            foundry_ti, _ = ct.get_foundry_cost()
            if ct.get_action_cooldown() != 0:
                return
            ti, _ = ct.get_global_resources()
            if not self._check_ti_reserve(ct, foundry_ti) or ti < foundry_ti:
                return
            # Step off cardinally, avoiding splitter/conveyor tiles
            for d in CARDINALS:
                step_pos = pos.add(d)
                sx, sy = step_pos.x, step_pos.y
                if sx < 0 or sx >= map_w or sy < 0 or sy >= map_h:
                    continue
                if (sx, sy) == self._fb_target_pos:
                    continue
                step_ent = self.entity_map.get((sx, sy), E_NONE)
                if step_ent in (E_CONVEYOR, E_SPLITTER, E_BRIDGE):
                    continue
                t = self.terrain_map.get((sx, sy), T_UNKNOWN)
                if t == T_WALL:
                    continue
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(step_pos):
                    ct.build_road(step_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._fb_stepped_off = True
                    # Try to build foundry same turn
                    if ct.can_build_foundry(target_pos):
                        ct.build_foundry(target_pos)
                        self._fb_phase = 3
                    return
            return

        # --- Adjacent (dist² ≤ 2) ---
        if dist_sq <= 2:
            # Already a foundry → skip to phase 3
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.FOUNDRY:
                    self._fb_phase = 3
                    return
                # Enemy passable → walk onto it (fire next round)
                if ent in _ENEMY_PASSABLE or ent == _ENEMY_MARKER:
                    move_dir = pos.direction_to(target_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                    return
                # Enemy impassable → can't reach, retarget
                if ent >= ENEMY_OFFSET:
                    self._fb_foundry_target = None
                    self._fb_stepped_off = False
                    return
                # Friendly building → destroy it
                if ct.can_destroy(target_pos):
                    ct.destroy(target_pos)
                return

            # No building — already stepped off (adjacent), build foundry
            if self._fb_stepped_off:
                foundry_ti, _ = ct.get_foundry_cost()
                if self._check_ti_reserve(ct, foundry_ti) and ct.can_build_foundry(target_pos):
                    ct.build_foundry(target_pos)
                    self._fb_phase = 3
                return

            # Adjacent but haven't stepped off — try to build directly
            foundry_ti, _ = ct.get_foundry_cost()
            if self._check_ti_reserve(ct, foundry_ti) and ct.can_build_foundry(target_pos):
                ct.build_foundry(target_pos)
                self._fb_phase = 3
            return

        # --- Far (dist² > 2): A* navigate ---
        nxt = self._astar_harness(pos.x, pos.y, fx, fy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return
        if nxt is None:
            self._fb_foundry_target = None
            self._fb_stepped_off = False
            return
        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        road_ti, _ = ct.get_road_cost()
        if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _fb_trace_ax_chain(self, ct: Controller):
        """Directional BFS from the splitter tile to trace only the UPSTREAM
        incoming ax supply chain — conveyors that feed INTO the splitter.
        Does not follow downstream/unrelated conveyors."""
        chain = set()
        if self._fb_target_pos is not None:
            chain.add(self._fb_target_pos)
        if self._fb_foundry_target is not None:
            chain.add(self._fb_foundry_target)
        # BFS upstream from the splitter
        queue = [self._fb_target_pos] if self._fb_target_pos else []
        my_team = ct.get_team()
        while queue:
            cx, cy = queue.pop(0)
            if len(chain) >= 15:
                break
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = cx + ddx, cy + ddy
                if (nx, ny) in chain:
                    continue
                npos = Position(nx, ny)
                if not ct.is_in_vision(npos):
                    continue
                bid = ct.get_tile_building_id(npos)
                if bid is None:
                    continue
                if ct.get_team(bid) != my_team:
                    continue
                etype = ct.get_entity_type(bid)
                if etype in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR):
                    direction = ct.get_direction(bid)
                    delta = _DIRECTION_TO_DELTA.get(direction)
                    if delta is None:
                        continue
                    # Only include if this conveyor outputs INTO (cx, cy)
                    out_x, out_y = nx + delta[0], ny + delta[1]
                    if out_x == cx and out_y == cy:
                        chain.add((nx, ny))
                        queue.append((nx, ny))
                elif etype == EntityType.BRIDGE:
                    bridge_target = ct.get_bridge_target(bid)
                    if bridge_target is not None and bridge_target.x == cx and bridge_target.y == cy:
                        chain.add((nx, ny))
                        queue.append((nx, ny))
        return chain

    def _run_fb_phase3(self, ct: Controller):
        """Phase 3: Connect foundry to core.
        First traces the incoming ax chain to avoid merging into it.
        Then checks if foundry already has an adjacent conveyor (other than
        the splitter) — if so, it's already connected and we're done.
        Otherwise enters conveyor build mode with ax chain tiles excluded."""
        if not self._conveyor_mode:
            # Trace the incoming ax supply chain
            self._fb_ax_chain = self._fb_trace_ax_chain(ct)

            # Check if foundry already has an adjacent conveyor/bridge
            # that is NOT part of the ax chain — means it's already connected
            fx, fy = self._fb_foundry_target
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = fx + ddx, fy + ddy
                if (nx, ny) in self._fb_ax_chain:
                    continue
                ent = self.entity_map.get((nx, ny), E_NONE)
                if ent in (E_CONVEYOR, E_BRIDGE):
                    self._fb_all_processed_chains |= self._fb_ax_chain
                    self._fb_phase = 4
                    return

            # Not connected — enter conveyor build mode
            self._conveyor_mode = True
            self._my_chain_tiles = set(self._fb_ax_chain)
            self._bad_merge_edges = set()
            self._my_bridge_tiles = set()
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._conv_astar_saved = None
            self._is_merge_chain = False
            self._conv_stuck_count = 0
            self._walk_waypoint = None
            self._harvester_pos = None
            self._conv_start_tile = None
            return

        self._run_conveyor_build(ct)

        # Conveyor build finished — enter phase 4 (walk to core, then look for more)
        if not self._conveyor_mode:
            self._fb_all_processed_chains |= self._fb_ax_chain
            self._fb_phase = 4

    def _run_fb_phase4(self, ct: Controller):
        """Phase 4: Walk back to core, then reset to phase 1 to look for more raw ax chains."""
        pos = ct.get_position()
        cx, cy = self.core_pos.x, self.core_pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Reached core area — reset state and go back to phase 1
        dist_sq = (pos.x - cx) ** 2 + (pos.y - cy) ** 2
        if dist_sq <= 2:
            self._fb_target_pos = None
            self._fb_target_dir = None
            self._fb_foundry_target = None
            self._fb_stepped_off = False
            self._fb_ax_chain = set()
            self._fb_phase = 1
            self._astar_saved = None
            self._intermediate_goal = None
            return

        # Walk toward core
        nxt = self._astar_harness(pos.x, pos.y, cx, cy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing across rounds, wait
        if nxt is not None:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        else:
            dirs = list(DIRECTIONS)
            random.shuffle(dirs)
            for d in dirs:
                move_pos = pos.add(d)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._intermediate_goal = None
                    break
