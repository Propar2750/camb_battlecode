# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Conveyor flow-rate measurement mixin (experimental diagnostic).

Measures how many resource stacks per round arrive at a given conveyor tile.
Useful for deciding which conveyor chains are worth attacking / which are
bottlenecked / validating foundry throughput. Only accurate at steady state.

Approach (state machine driven by self._flow_state):
    0 — idle; `_measure_conveyor_flow(ct, x, y)` seeds state and moves to 1.
    1 — pathfind to target tile (using _astar_harness) until in vision
        (dist²<=20). If no_pathfind is set, bails out with code 100.
    2 — walk upstream from target through conv_reverse, collect up to 4
        consecutive single-input tiles. If <all 4 carry resources this round,
        the answer is simply `res_count` (0-3 means "not saturated"). If all 4
        are full, proceed to phase 3 to measure the inter-arrival gap.
    3 — track the resource ID on the target tile across rounds:
          * first ID change → start timer.
          * second ID change → gap = rounds elapsed. If the tile went empty
            between changes, gap<=4 returns gap directly; otherwise −(gap−1)
            (negative means "gap exceeds 4 rounds, bottlenecked").
        Times out after FLOW_TRACK_TIMEOUT rounds with -FLOW_TRACK_TIMEOUT.

Return codes from `_measure_conveyor_flow`:
    None        — still working, caller should call again next round.
    0-3         — resource count on measurement tiles (not saturated).
    4           — saturated & gap==1 (max throughput).
    negative    — saturated & gap>1: value is −(gap−1).
    100         — target out of vision and no_pathfind requested.
    101         — no building on target tile.
    102         — target is not a conveyor-type building.
    103         — no tiles to measure or nothing visible.

On a valid (<100) result, the measured flow_rate is propagated via
`_flow_propagate` to every tile in the same linear conveyor segment (walking
both directions, stopping at merges/forks) and cached in self.conv_flow_rates
as (flow_rate, turn_no).

Public API (FlowMeasureMixin):
    _measure_conveyor_flow(ct, x, y, no_pathfind=False) — main entry.
    _flow_reset() — force restart.

State:
    _flow_target, _flow_state, _flow_result, _flow_meas_tiles, _flow_track_id,
    _flow_track_round, _flow_track_moves, _flow_went_empty, _flow_last_had_res.
    self.conv_flow_rates (dict on Player, populated by _flow_propagate).

Interactions:
    - Reads conv_forward/conv_reverse maintained by local_map.py.
    - Currently not called from any active role path — left in place for
      opportunistic diagnostic use.
"""
# Will lead accurate results in stable state of conveyor flow. 
from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position
from constants import FLOW_TRACK_TIMEOUT

if TYPE_CHECKING:
    from typing import Optional


class FlowMeasureMixin:
    """Mixin for measuring conveyor chain flow rate at a given tile.

    State: _flow_target, _flow_state (0-3), _flow_result, _flow_meas_tiles,
        _flow_track_id, _flow_track_round, _flow_track_moves, _flow_went_empty.
        Results cached into self.conv_flow_rates[(x,y)] = (flow_rate, turn).
    """

    my_team: int
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    conv_forward: dict
    conv_reverse: dict
    conv_flow_rates: dict

    def _flow_reset(self):
        """Reset all flow measurement state back to idle."""
        self._flow_target = None
        self._flow_state = 0
        self._flow_result = None
        self._flow_meas_tiles = []
        self._flow_track_id = None
        self._flow_track_round = 0
        self._flow_track_moves = 0
        self._flow_went_empty = False

    def _flow_find_meas_tiles(self, conv_forward, conv_reverse, start_x, start_y):
        """Starting from (start_x, start_y), walk upstream via conv_reverse.
        Collect up to 4 consecutive tiles with exactly 1 input (no merges).
        Stops at merge points (2+ inputs), chain starts (0 inputs), or loops."""
        tiles = [(start_x, start_y)]
        visited = {(start_x, start_y)}
        cx, cy = start_x, start_y
        while len(tiles) < 4:
            sources = conv_reverse.get((cx, cy), ())
            if len(sources) != 1:
                break  # merge or chain start
            src = next(iter(sources))
            if src in visited:
                break
            visited.add(src)
            tiles.append(src)
            cx, cy = src
        return tiles

    def _flow_propagate(self, x, y, flow_rate, turn_no):
        """Propagate flow_rate to all tiles in the same linear chain segment as (x,y).
        Walks both downstream (conv_forward) and upstream (conv_reverse), stopping
        at merge points (2+ inputs) or chain ends. Stores (flow_rate, turn_no) in
        conv_flow_rates for each tile."""
        conv_forward = self.conv_forward
        conv_reverse = self.conv_reverse
        flow_rates = self.conv_flow_rates
        visited = set()

        # Start tile
        visited.add((x, y))
        flow_rates[(x, y)] = (flow_rate, turn_no)

        # Walk downstream
        cx, cy = x, y
        while True:
            nxt = conv_forward.get((cx, cy))
            if nxt is None or nxt in visited:
                break
            # Stop at merge points
            if len(conv_reverse.get(nxt, ())) > 1:
                break
            visited.add(nxt)
            flow_rates[nxt] = (flow_rate, turn_no)
            cx, cy = nxt

        # Walk upstream
        cx, cy = x, y
        while True:
            sources = conv_reverse.get((cx, cy), ())
            if len(sources) != 1:
                break  # merge or no input
            src = next(iter(sources))
            if src in visited:
                break
            visited.add(src)
            flow_rates[src] = (flow_rate, turn_no)
            cx, cy = src

    def _flow_finish(self, ct: Controller, result):
        """Finalize a flow measurement: propagate valid results, then reset."""
        tx, ty = self._flow_target
        rnd = ct.get_current_round()
        n_tiles = len(self._flow_meas_tiles)
        if result < 100:
            self._flow_propagate(tx, ty, result, rnd)
        self._flow_reset()
        return result

    def _measure_conveyor_flow(self, ct: Controller, x, y, no_pathfind=False):
        """State machine to measure conveyor flow rate at tile (x,y).
        Call every round. Returns None while working, int when done.
        Return values: 0-3=tiles with resources (not all full),
        4=all full & gap=1 (max throughput),
        negative=all full & gap>1: -(gap-1),
        100=out of vision, 101=not a building, 102=not conveyor,
        103=not enough tiles to measure."""

        # --- Phase 0: Idle -> start measurement ---
        if self._flow_state == 0:
            self._flow_reset()
            self._flow_target = (x, y)
            self._flow_state = 1

        # --- Phase 1: Pathfind to (x,y) ---
        if self._flow_state == 1:
            pos = ct.get_position()
            tx, ty = self._flow_target
            dist_sq = (pos.x - tx) ** 2 + (pos.y - ty) ** 2

            # Check if (x,y) is in vision range (builder bot vision r²=20)
            if dist_sq <= 20:
                # Verify it's a conveyor
                tile_pos = Position(tx, ty)
                bid = ct.get_tile_building_id(tile_pos)
                if bid is None:
                    self._flow_reset()
                    return 101  # not a building
                etype = ct.get_entity_type(bid)
                if etype not in (EntityType.CONVEYOR, EntityType.SPLITTER,
                                 EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE):
                    self._flow_reset()
                    return 102  # not a conveyor type
                self._flow_state = 2
            else:
                if no_pathfind:
                    self._flow_reset()
                    return 100  # out of vision, no pathfind
                # Pathfind toward target
                map_w = ct.get_map_width()
                map_h = ct.get_map_height()
                nxt = self._astar_harness(pos.x, pos.y, tx, ty,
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
                return None

        # --- Phase 2: Scan conveyors & measure ---
        if self._flow_state == 2:
            tx, ty = self._flow_target
            conv_forward = self.conv_forward
            conv_reverse = self.conv_reverse

            # Find measurement tiles
            meas_tiles = self._flow_find_meas_tiles(
                conv_forward, conv_reverse, tx, ty)
            self._flow_meas_tiles = meas_tiles

            if len(meas_tiles) == 0:
                self._flow_reset()
                return 103  # no tiles to measure

            # Check resource state on each measurement tile
            checked = 0
            res_count = 0
            for mx, my in meas_tiles:
                mpos = Position(mx, my)
                if not ct.is_in_vision(mpos):
                    continue
                tile_bid = ct.get_tile_building_id(mpos)
                if tile_bid is None:
                    continue
                checked += 1
                try:
                    res_id = ct.get_stored_resource_id(tile_bid)
                    if res_id is not None:
                        res_count += 1
                except Exception:
                    continue

            if checked < 1:
                self._flow_reset()
                return 103  # no visible tiles to measure

            # Not all full -> answer is how many have resources
            if res_count < checked:
                return self._flow_finish(ct, res_count)

            # All full -> need tracking to measure gap between arrivals
            self._flow_state = 3
            self._flow_track_moves = 0
            self._flow_track_round = ct.get_current_round()
            target_bid = ct.get_tile_building_id(Position(tx, ty))
            if target_bid is not None:
                self._flow_track_id = ct.get_stored_resource_id(target_bid)
            else:
                self._flow_track_id = None
            return None

        # --- Phase 3: Tracking mode (bot idles) ---
        # Tracks resource ID changes at target tile.
        # _flow_track_moves:
        #   0 = waiting for first ID change (first cycle) to start timer
        #   1 = timer started, waiting for second ID change to measure gap
        if self._flow_state == 3:
            tx, ty = self._flow_target
            current_round = ct.get_current_round()

            if current_round - self._flow_track_round > FLOW_TRACK_TIMEOUT:
                return self._flow_finish(ct, -FLOW_TRACK_TIMEOUT)

            target_bid = ct.get_tile_building_id(Position(tx, ty))
            if target_bid is None:
                return self._flow_finish(ct, 0)

            current_res_id = ct.get_stored_resource_id(target_bid)

            # Detect a cycle: resource ID changed to a different non-None value
            id_changed = (current_res_id is not None
                          and current_res_id != self._flow_track_id)

            if id_changed:
                if self._flow_track_moves == 0:
                    # First cycle detected — start the timer
                    self._flow_track_round = current_round
                    self._flow_track_moves = 1
                elif self._flow_track_moves == 1:
                    # Second cycle — measure gap
                    gap = current_round - self._flow_track_round
                    if self._flow_went_empty:
                        # True→False→True: return gap if <=4, otherwise -(gap-1)
                        result = gap if gap <= 4 else -(gap - 1)
                    else:
                        # True→True: overloaded, gap=1→4, gap>1→-(gap-1)
                        result = 4 if gap <= 1 else -(gap - 1)
                    return self._flow_finish(ct, result)
                self._flow_track_id = current_res_id

            # Resource disappeared — mark that tile went empty
            if current_res_id is None and self._flow_track_id is not None:
                self._flow_track_id = None
                self._flow_went_empty = True

            return None

        return None
