# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false,reportArgumentType=false

"""Bot v6 — Foundry builder mixin: splitter placement, foundry construction, conveyor connection."""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position, ResourceType

from constants import (
    DIRECTIONS, CARDINALS, _CARDINAL_DELTAS,
    _DELTA_TO_DIRECTION, _DIRECTION_TO_DELTA,
    T_UNKNOWN, T_WALL,
    E_NONE, E_CONVEYOR, E_SPLITTER, E_BRIDGE, E_ROAD,
    E_ARMOURED_CONVEYOR,
)
from pathfinding import dbg

if TYPE_CHECKING:
    from typing import Optional


class FoundryBuilderMixin:
    """Mixin for foundry builder role: find raw-ax conveyors, place splitters and foundries."""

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

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> object: ...
    def _run_conveyor_build(self, ct: Controller, pos: Position, map_w: int, map_h: int) -> None: ...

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
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = tx + dx, ty + dy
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
                dbg(f"FB phase1: found raw ax conveyor at {self._fb_target_pos} dir={self._fb_target_dir}")
            else:
                dbg("FB phase1: no raw ax conveyor visible, walking to core")
                cx, cy = self.core_pos.x, self.core_pos.y
                nxt = self._astar_harness(pos.x, pos.y, cx, cy,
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

        tx, ty = self._fb_target_pos

        # --- If adjacent (action radius r²=2), destroy and place splitter ---
        dx, dy = tx - pos.x, ty - pos.y
        dist_sq = dx * dx + dy * dy
        if dist_sq <= 2:
            target_pos = Position(tx, ty)

            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.SPLITTER:
                    dbg(f"FB phase1: splitter already at {(tx,ty)}, entering phase 2")
                    self._fb_phase = 2
                    return
                # Still a conveyor — detect upstream BEFORE destroying
                if etype == EntityType.CONVEYOR:
                    original_dir = self._fb_target_dir
                    upstream_dir = self._fb_find_upstream_dir(ct, tx, ty)
                    if upstream_dir is not None:
                        self._fb_target_dir = upstream_dir
                        dbg(f"FB phase1: upstream detected, splitter dir={upstream_dir}")
                    else:
                        self._fb_target_dir = original_dir
                        dbg(f"FB phase1: no upstream found (bridge?), keeping dir={original_dir}")
                    if ct.can_destroy(target_pos):
                        dbg(f"FB phase1: destroying conveyor at {(tx,ty)}")
                        ct.destroy(target_pos)
                    return
                # Something else on the tile — skip this round
                dbg(f"FB phase1: unexpected entity {etype} at {(tx,ty)}")
                return

            # Tile is now empty — place splitter
            splitter_dir = self._fb_target_dir
            if splitter_dir is None:
                dbg("FB phase1: can't determine splitter direction, stuck")
                return
            if ct.can_build_splitter(target_pos, splitter_dir):
                dbg(f"FB phase1: placing splitter at {(tx,ty)} dir={splitter_dir}")
                ct.build_splitter(target_pos, splitter_dir)
                self._fb_phase = 2
            else:
                dbg(f"FB phase1: can't build splitter at {(tx,ty)} dir={splitter_dir}")
            return

        # --- Walk toward target conveyor ---
        dbg(f"FB phase1: walking toward target {(tx,ty)}, dist_sq={dist_sq}")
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
                if ent in (E_NONE, E_ROAD) and empty_tile is None:
                    empty_tile = (ox, oy)
                elif ent == E_CONVEYOR and conveyor_tile is None:
                    conveyor_tile = (ox, oy)

            target = empty_tile if empty_tile is not None else conveyor_tile
            if target is None:
                dbg(f"FB phase2: no valid output tile for foundry, outputs={output_tiles}")
                return
            self._fb_foundry_target = target
            dbg(f"FB phase2: chose foundry target {target} (empty={empty_tile}, conv={conveyor_tile})")

        fx, fy = self._fb_foundry_target
        target_pos = Position(fx, fy)
        dx, dy = fx - pos.x, fy - pos.y
        dist_sq = dx * dx + dy * dy

        # --- Step 3: Already stepped off — now adjacent, build foundry ---
        if self._fb_stepped_off:
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.FOUNDRY:
                    dbg(f"FB phase2: foundry already at {(fx,fy)}, done")
                    self._fb_phase = 3
                    return
                # Something still there — destroy it
                if ct.can_destroy(target_pos):
                    dbg(f"FB phase2: destroying {etype} at {(fx,fy)}")
                    ct.destroy(target_pos)
                return

            if ct.can_build_foundry(target_pos):
                dbg(f"FB phase2: placing foundry at {(fx,fy)}")
                ct.build_foundry(target_pos)
                self._fb_phase = 3
            else:
                ti, ax = ct.get_global_resources()
                f_ti, f_ax = ct.get_foundry_cost()
                cooldown = ct.get_action_cooldown()
                dbg(f"FB phase2: can't build foundry at {(fx,fy)} — "
                    f"resources: {ti}/{f_ti} Ti, {ax}/{f_ax} Ax, cooldown={cooldown}")
            return

        # --- Step 2: Standing on target tile — step off cardinally ---
        if dist_sq == 0:
            dbg(f"FB phase2: on foundry target {(fx,fy)}, stepping off")
            for d in CARDINALS:
                step_pos = pos.add(d)
                sx, sy = step_pos.x, step_pos.y
                if sx < 0 or sx >= map_w or sy < 0 or sy >= map_h:
                    continue
                # Don't step onto the splitter or any ax chain conveyor
                if (sx, sy) == self._fb_target_pos:
                    continue
                ent = self.entity_map.get((sx, sy), E_NONE)
                if ent in (E_CONVEYOR, E_SPLITTER, E_BRIDGE):
                    continue
                t = self.terrain_map.get((sx, sy), T_UNKNOWN)
                if t == T_WALL:
                    continue
                if ct.can_build_road(step_pos):
                    ct.build_road(step_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._fb_stepped_off = True
                    dbg(f"FB phase2: stepped off to {(sx, sy)}")
                    return
            dbg("FB phase2: can't step off, stuck")
            return

        # --- Step 1: Walk to the target tile ---
        # If there's a building to destroy when adjacent, do it first
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.FOUNDRY:
                    dbg(f"FB phase2: foundry already at {(fx,fy)}, done")
                    self._fb_phase = 3
                    return
                if ct.can_destroy(target_pos):
                    dbg(f"FB phase2: destroying {etype} at {(fx,fy)} before stepping on")
                    ct.destroy(target_pos)
                return

        dbg(f"FB phase2: walking to foundry target {(fx,fy)}, dist_sq={dist_sq}")
        nxt = self._astar_harness(pos.x, pos.y, fx, fy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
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
            dbg(f"FB phase3: traced ax chain ({len(self._fb_ax_chain)} tiles): {self._fb_ax_chain}")

            # Check if foundry already has an adjacent conveyor/bridge
            # that is NOT part of the ax chain — means it's already connected
            fx, fy = self._fb_foundry_target
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = fx + ddx, fy + ddy
                if (nx, ny) in self._fb_ax_chain:
                    continue
                ent = self.entity_map.get((nx, ny), E_NONE)
                if ent in (E_CONVEYOR, E_BRIDGE):
                    dbg(f"FB phase3: foundry already connected via ({nx},{ny}), saving chain")
                    self._fb_all_processed_chains |= self._fb_ax_chain
                    self._fb_phase = 4
                    return

            # Not connected — enter conveyor build mode
            dbg(f"FB phase3: foundry not connected, entering conveyor mode")
            self._conveyor_mode = True
            self._my_chain_tiles = set(self._fb_ax_chain)
            self._my_bridge_tiles = set()
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._conv_astar_saved = None
            self._is_merge_chain = False
            self._conv_stuck_count = 0
            self._walk_waypoint = None
            return

        self._run_conveyor_build(ct)

        # Conveyor build finished — enter phase 4 (walk to core, then look for more)
        if not self._conveyor_mode:
            dbg("FB phase3: conveyor chain complete, saving chain")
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
            dbg("FB phase4: reached core, resetting to phase 1")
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
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        else:
            dbg("FB phase4: A* to core failed, random walk")
            dirs = list(DIRECTIONS)
            random.shuffle(dirs)
            for d in dirs:
                move_pos = pos.add(d)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._intermediate_goal = None
                    break
