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
    E_NONE, E_CORE, E_CONVEYOR, E_SPLITTER, E_BRIDGE, E_ROAD,
    E_ARMOURED_CONVEYOR, ENEMY_OFFSET,
    _ENEMY_PASSABLE, _ENEMY_MARKER,
)
from pathfinding import dbg

# Toggle for foundry-builder debug traces. Flip to True to re-enable the
# [fb R<round>] phase/sub-step logs on stderr.
_FB_DBG = False
def _fdbg(*args):
    if _FB_DBG:
        dbg(*args)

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
    _fb_target_kind: Optional[str]  # 'conveyor' | 'bridge' | None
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
        _p = ct.get_position()
        _r = ct.get_current_round()
        if not getattr(self, "_fb_entry_logged", False):
            self._fb_entry_logged = True
            print(f"[FB r{_r} ({_p.x},{_p.y})] phase=entry first_run role=FOUNDRY_BUILDER fb_phase={self._fb_phase}")
        if self._fb_phase == 1:
            self._run_fb_phase1(ct)
        elif self._fb_phase == 2:
            self._run_fb_phase2(ct)
        elif self._fb_phase == 3:
            self._run_fb_phase3(ct)
        elif self._fb_phase == 4:
            self._run_fb_phase4(ct)
        elif self._fb_phase == 5:
            self._run_fb_phase5(ct)

    def _is_core_tile(self, x: int, y: int) -> bool:
        """True if (x, y) is one of the 9 tiles of the core's 3x3 footprint."""
        if self.core_pos is None:
            return False
        cx, cy = self.core_pos.x, self.core_pos.y
        return cx - 1 <= x <= cx + 1 and cy - 1 <= y <= cy + 1

    def _is_core_cardinal_adjacent(self, x: int, y: int) -> bool:
        """True if (x, y) is cardinally adjacent to the core's 3x3 footprint.
        That is one of the 12 perimeter tiles directly N/S/E/W of the footprint."""
        if self.core_pos is None:
            return False
        cx, cy = self.core_pos.x, self.core_pos.y
        if (y == cy - 2 or y == cy + 2) and (cx - 1 <= x <= cx + 1):
            return True
        if (x == cx - 2 or x == cx + 2) and (cy - 1 <= y <= cy + 1):
            return True
        return False

    def _fb_trace_downstream(self, ct: Controller, start_x: int, start_y: int):
        """Walk the chain downstream from (start_x, start_y) until the core is
        reached. Returns (kind, (tx, ty)):
            'conveyor' — a plain/armoured conveyor that outputs directly INTO
                         the core's 3x3 footprint (break + splitter target).
            'bridge'   — a bridge whose landing is a core tile (shorten scenario).
            'abort'    — splitter in chain (already processed), out-of-vision,
                         non-friendly terminus, unresolved direction, or loop.
        """
        my_team = ct.get_team()
        visited = set()
        cx, cy = start_x, start_y
        for _ in range(40):  # hard cap against runaway loops
            if (cx, cy) in visited:
                return 'abort', None
            visited.add((cx, cy))
            cur_pos = Position(cx, cy)
            if not ct.is_in_vision(cur_pos):
                return 'abort', None
            bid = ct.get_tile_building_id(cur_pos)
            if bid is None or ct.get_team(bid) != my_team:
                return 'abort', None
            etype = ct.get_entity_type(bid)
            if etype == EntityType.SPLITTER:
                return 'abort', None  # chain already has our splitter
            if etype == EntityType.BRIDGE:
                target = ct.get_bridge_target(bid)
                if target is None:
                    return 'abort', None
                if self._is_core_tile(target.x, target.y):
                    return 'bridge', (cx, cy)
                # Bridge lands elsewhere — continue tracing from landing tile.
                cx, cy = target.x, target.y
                continue
            if etype in (EntityType.CONVEYOR, EntityType.ARMOURED_CONVEYOR):
                direction = ct.get_direction(bid)
                delta = _DIRECTION_TO_DELTA.get(direction)
                if delta is None:
                    return 'abort', None
                ox, oy = cx + delta[0], cy + delta[1]
                if self._is_core_tile(ox, oy):
                    return 'conveyor', (cx, cy)
                cx, cy = ox, oy
                continue
            return 'abort', None
        return 'abort', None

    def _fb_find_raw_ax_conveyor(self, ct: Controller):
        """Scan visible friendly conveyors/armoured/bridges for RAW_AXIONITE,
        then trace each chain DOWNSTREAM to its core-feeding terminus.
        Returns (kind, Position, terminus_bid) or ('none', None, None).

        kind is 'conveyor' (plain/armoured conveyor adjacent to core, feeds core
        directly) or 'bridge' (bridge whose landing is a core tile — Part 2).
        Already-processed chains and terminuses are skipped."""
        my_team = ct.get_team()
        pos = ct.get_position()
        candidates = []
        for bid in ct.get_nearby_buildings():
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.ARMOURED_CONVEYOR,
                             EntityType.BRIDGE):
                continue
            if ct.get_team(bid) != my_team:
                continue
            res = ct.get_stored_resource(bid)
            if res != ResourceType.RAW_AXIONITE:
                continue
            bpos = ct.get_position(bid)
            if (bpos.x, bpos.y) in self._fb_all_processed_chains:
                continue
            candidates.append(bpos)

        best = None  # (dist, kind, Position, bid)
        for bpos in candidates:
            kind, term = self._fb_trace_downstream(ct, bpos.x, bpos.y)
            if kind == 'abort' or term is None:
                continue
            tx, ty = term
            if (tx, ty) in self._fb_all_processed_chains:
                continue
            term_pos = Position(tx, ty)
            term_bid = ct.get_tile_building_id(term_pos)
            if term_bid is None:
                continue
            dist = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
            if best is None or dist < best[0]:
                best = (dist, kind, term_pos, term_bid)
        if best is None:
            return 'none', None, None
        return best[1], best[2], best[3]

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

    def _fb_idle_heal(self, ct: Controller) -> bool:
        """Idle behaviour: heal damaged friendly buildings in vision.

        Used when phase 1 has no raw-ax chain to act on. Each round we still
        re-scan first (via the caller); only if there's nothing to do do we
        run this. Heal priority is nearest-first via
        _find_damaged_friendly_buildings (shared.py). If a damaged tile is
        within builder-bot action radius (dist² ≤ 2) and heal is legal we
        spend the 1 Ti; otherwise we walk one step toward the nearest
        damaged tile so we close the gap for next round.

        Returns True if a heal or step was issued (caller should return),
        False if nothing to do (caller falls back to walk-to-core).
        """
        damaged = self._find_damaged_friendly_buildings(ct)
        if not damaged:
            return False
        pos = ct.get_position()
        # Try to heal anything already in action range — heal cost is 1 Ti and
        # we still respect the defense reserve via _check_ti_reserve.
        for (x, y) in damaged:
            d_sq = (x - pos.x) ** 2 + (y - pos.y) ** 2
            if d_sq > 2:
                continue
            tpos = Position(x, y)
            if not self._check_ti_reserve(ct, 1):
                return False
            if ct.can_heal(tpos):
                ct.heal(tpos)
                return True
        # Nothing in range — close the distance toward the nearest damaged
        # building so we can heal it on a future round.
        tx, ty = damaged[0]
        result = self.walk_toward(ct, tx, ty)
        return result is not None

    def _run_fb_phase1(self, ct: Controller):
        """Phase 1: find raw-ax conveyor, walk to it, destroy it, place splitter."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Scan for target every round until found ---
        if self._fb_target_pos is None:
            kind, term_pos, term_bid = self._fb_find_raw_ax_conveyor(ct)
            if kind == 'conveyor' and term_pos is not None and term_bid is not None:
                self._fb_target_pos = (term_pos.x, term_pos.y)
                self._fb_target_dir = ct.get_direction(term_bid)
                self._fb_target_kind = 'conveyor'
                print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=1 new_target raw_ax_conv=({term_pos.x},{term_pos.y}) dir={self._fb_target_dir}")
            elif kind == 'bridge' and term_pos is not None:
                # Bridge directly delivers raw ax into a core tile. We don't
                # have a bridge-shorten strategy yet, so just blacklist this
                # chain (terminus + everything upstream) and keep scanning
                # for another raw-ax chain. Without the blacklist
                # _fb_find_raw_ax_conveyor would return the same bridge
                # terminus every round and the bot would spin forever.
                _fdbg(f"[fb] bridge-to-core terminus at ({term_pos.x},{term_pos.y}) — skipping chain")
                self._fb_all_processed_chains.add((term_pos.x, term_pos.y))
                self._fb_all_processed_chains |= self._fb_trace_upstream_from(
                    ct, term_pos.x, term_pos.y)
                # Idle this round: heal damaged friendlies in vision; fall
                # back to walking to core if there's nothing to heal. Next
                # round we re-scan for a non-bridge raw-ax chain.
                if self._fb_idle_heal(ct):
                    return
                cx, cy = self.core_pos.x, self.core_pos.y
                self.walk_toward(ct, cx, cy)
                return
            else:
                # No raw-ax chain anywhere in vision — idle: heal damaged
                # friendlies; fall back to walking to core.
                if self._fb_idle_heal(ct):
                    return
                cx, cy = self.core_pos.x, self.core_pos.y
                self.walk_toward(ct, cx, cy)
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
                        print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=1 splitter OK at=({tx},{ty}) dir={splitter_dir} -> phase=2")
                        self._fb_phase = 2
                    return
            return

        # --- Adjacent (dist² ≤ 2) ---
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.SPLITTER:
                    print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=1 splitter already present at=({tx},{ty}) -> phase=2")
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
                print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=1 splitter OK (adj) at=({tx},{ty}) dir={splitter_dir} -> phase=2")
                self._fb_phase = 2
            return

        # --- Walk toward target conveyor (dist² > 2) ---
        if self.walk_toward(ct, tx, ty) is None:
            print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=1 walk_toward=None target=({tx},{ty}) -> retarget")
            self._fb_target_pos = None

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

        Foundry must land on a PERIMETER tile (one of the 12 tiles cardinally
        adjacent to the core 3x3). A foundry on a perimeter tile auto-delivers
        refined ax directly into the core, so phase 3 (connect) can be skipped
        entirely and we jump straight to phase 4. Corner tiles and any tile
        outside the 16-ring (e.g. the splitter's primary output pointing into
        a core tile) are not valid foundry positions — corners would require a
        conveyor hop, which we explicitly avoid.

        Priority among perimeter candidates: empty / road (no demolition) >
        existing conveyor (destroy then build). _execute_build handles the
        navigate → destroy (only when foundry+reserve is affordable) → step
        off → build sequence in one call.
        """
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Pick foundry target tile once and save ---
        # Priority order: perimeter-empty > perimeter-conveyor > corner-empty
        # > corner-conveyor. Perimeter (12 cardinal-adjacent tiles) auto-
        # delivers refined ax into the core. Corner (4 diagonal tiles) is
        # only used as a fallback — refined ax won't reach core without
        # extra connection but at least the foundry exists. If no slot at
        # all is usable, restart from phase 1 so the bot looks for a fresh
        # raw-ax chain instead of waiting forever on a dead splitter.
        if self._fb_foundry_target is None:
            if self.core_pos is None:
                return
            cx, cy = self.core_pos.x, self.core_pos.y
            output_tiles = self._get_splitter_output_tiles()
            perim_empty = None
            perim_conv = None
            corner_empty = None
            corner_conv = None
            for (ox, oy) in output_tiles:
                if ox < 0 or ox >= map_w or oy < 0 or oy >= map_h:
                    continue
                t = self.terrain_map.get((ox, oy), T_UNKNOWN)
                if t == T_WALL:
                    continue
                is_perim = self._is_core_cardinal_adjacent(ox, oy)
                is_corner = (abs(ox - cx) == 2 and abs(oy - cy) == 2)
                if not (is_perim or is_corner):
                    continue  # not on the 16-ring (core tile or further out)
                ent = self.entity_map.get((ox, oy), E_NONE)
                # Explicitly reject splitters: the splitter we just placed
                # in phase 1 sits on a perimeter tile too, and another bot's
                # splitter could land on one of these output tiles. Tearing
                # down a splitter to put a foundry on top would cripple a
                # working supply chain. Same goes for foundries, harvesters,
                # bridges, turrets, and any enemy building — only an empty/
                # road tile or a plain conveyor is a valid foundry slot here.
                if ent == E_SPLITTER:
                    continue
                # Enemy markers don't block builds — treat as empty.
                if ent in (E_NONE, E_ROAD, _ENEMY_MARKER):
                    if is_perim and perim_empty is None:
                        perim_empty = (ox, oy)
                    elif is_corner and corner_empty is None:
                        corner_empty = (ox, oy)
                elif ent == E_CONVEYOR:
                    if is_perim and perim_conv is None:
                        perim_conv = (ox, oy)
                    elif is_corner and corner_conv is None:
                        corner_conv = (ox, oy)

            target = perim_empty or perim_conv or corner_empty or corner_conv
            if target is None:
                # No valid slot anywhere on the 16-ring. The splitter we
                # placed in phase 1 has no usable foundry neighbour (e.g.
                # walls, enemy buildings, splitters everywhere). Restart
                # phase 1 to look for a different raw-ax chain rather than
                # spinning here forever.
                _fdbg(f"[fb R{ct.get_current_round()}] phase2: no foundry slot on 16-ring; restarting phase 1")
                self._fb_target_pos = None
                self._fb_target_dir = None
                self._fb_target_kind = None
                self._fb_foundry_target = None
                self._fb_stepped_off = False
                print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=2 no foundry slot on 16-ring -> phase=1")
                self._fb_phase = 1
                return
            self._fb_foundry_target = target
            # Track whether we picked a conveyor — if so, foundry placement
            # demolishes a supply chain and phase 5 must reconnect it.
            self._fb_foundry_replaced_conveyor = target in (perim_conv, corner_conv)
            print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=2 foundry_target={target} replaced_conv={self._fb_foundry_replaced_conveyor}")
            is_corner_pick = target in (corner_empty, corner_conv)
            _fdbg(f"[fb R{ct.get_current_round()}] phase2: target={target} corner={is_corner_pick} replaced_conveyor={self._fb_foundry_replaced_conveyor}")

        fx, fy = self._fb_foundry_target

        # Pre-gate the whole approach on full foundry + reserve affordability.
        # _execute_build's adjacent-destroy branch (CASE 3a) is properly gated
        # by _can_afford, but its on-tile-destroy branch (CASE 2b, shared.py
        # ~line 424) tears down friendly buildings on the bot's own tile
        # WITHOUT any affordability check. The target conveyor is walkable, so
        # if A* routes the bot onto it before we can afford the foundry the
        # conveyor gets demolished anyway. Holding here until ti >=
        # foundry_ti + reserve and ax >= foundry_ax avoids that path entirely
        # and matches the reserve-aware behaviour the user wants. Cost values
        # come from get_*_cost which the engine already returns scaled, and
        # the reserve formula mirrors shared._check_ti_reserve but without its
        # round<RESERVE_ROUND_THRESHOLD short-circuit.
        from constants import RESERVE_MULTIPLIER
        foundry_ti, foundry_ax = ct.get_foundry_cost()
        bot_ti, _ = ct.get_builder_bot_cost()
        sent_ti, _ = ct.get_sentinel_cost()
        reserve = RESERVE_MULTIPLIER * (bot_ti + sent_ti)
        ti, ax = ct.get_global_resources()
        if (ti - foundry_ti) < reserve or ax < foundry_ax:
            _fdbg(f"[fb R{ct.get_current_round()}] phase2: waiting funds ti={ti}/{foundry_ti}+{reserve} ax={ax}/{foundry_ax}")
            return  # wait — not enough Ti for foundry + reserve yet

        result = self._execute_build(ct, "foundry", fx, fy)
        if result is True:
            _fdbg(f"[fb R{ct.get_current_round()}] phase2: FOUNDRY placed at {(fx,fy)}")
            print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=2 foundry OK at=({fx},{fy})")
            # Perimeter foundry auto-delivers into core — skip the legacy
            # phase 3 (connect) entirely. Mark the upstream ax chain as
            # processed so the next foundry builder spawn doesn't re-replace
            # the same conveyors.
            self._fb_ax_chain = self._fb_trace_ax_chain(ct)
            self._fb_all_processed_chains |= self._fb_ax_chain
            if self._fb_foundry_replaced_conveyor:
                # Foundry replaced a conveyor — supply chain is broken.
                # Phase 5 reconnects it via a 2nd splitter on the upstream tile.
                self._fb_p5_step = 'find'
                self._fb_phase = 5
                _fdbg(f"[fb R{ct.get_current_round()}] -> phase 5 (reconnect supply)")
                print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=2 -> phase=5 (reconnect supply)")
            else:
                self._fb_phase = 4
                _fdbg(f"[fb R{ct.get_current_round()}] -> phase 4 (no conveyor replaced)")
                print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=2 -> phase=4 (no conveyor replaced)")
        elif result is None:
            # A* unreachable — pick a new output tile next round.
            _fdbg(f"[fb R{ct.get_current_round()}] phase2: target {(fx,fy)} unreachable — retargeting")
            print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=2 foundry build=None target=({fx},{fy}) -> retarget")
            self._fb_foundry_target = None
            self._fb_stepped_off = False
        return

        # --- Far (dist² > 2): A* navigate ---
        if self.walk_toward(ct, fx, fy) is None:
            self._fb_foundry_target = None
            self._fb_stepped_off = False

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
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        while queue:
            cx, cy = queue.pop(0)
            if len(chain) >= 15:
                break
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = cx + ddx, cy + ddy
                if (nx, ny) in chain:
                    continue
                # Bounds check — get_tile_building_id raises GameError on
                # out-of-bounds positions when the splitter sits on a map edge.
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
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

            # Foundry on a perimeter tile (cardinal-adjacent to core 3x3)
            # auto-delivers refined ax directly into the core — no connect
            # phase needed. Only corner-placed foundries need a conveyor hop.
            fx, fy = self._fb_foundry_target
            if self._is_core_cardinal_adjacent(fx, fy):
                self._fb_all_processed_chains |= self._fb_ax_chain
                print(f"[FB r{ct.get_current_round()}] phase=3 foundry on perimeter -> phase=4")
                self._fb_phase = 4
                return
            # Corner foundry: only short-circuit if a cardinal-adjacent
            # conveyor/bridge actually OUTPUTS into the core 3x3 (i.e.
            # delivers refined ax). Merely having an adjacent conveyor (e.g.
            # the splitter's own feeder chain or an unrelated harvester chain)
            # is not a real connection and must not skip the build step.
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = fx + ddx, fy + ddy
                if (nx, ny) in self._fb_ax_chain:
                    continue
                ent = self.entity_map.get((nx, ny), E_NONE)
                if ent not in (E_CONVEYOR, E_BRIDGE):
                    continue
                out = self.conv_forward.get((nx, ny))
                if out is None:
                    continue
                if self._is_core_tile(out[0], out[1]):
                    self._fb_all_processed_chains |= self._fb_ax_chain
                    print(f"[FB r{ct.get_current_round()}] phase=3 foundry already connected via ({nx},{ny}) -> phase=4")
                    self._fb_phase = 4
                    return

            # Not connected — enter conveyor build mode
            print(f"[FB r{ct.get_current_round()}] phase=3 entering conveyor_mode (corner foundry connect)")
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
            print(f"[FB r{ct.get_current_round()}] phase=3 conveyor build complete -> phase=4")
            self._fb_phase = 4

    def _fb_find_upstream_conveyor(self, ct: Controller, fx: int, fy: int):
        """Find a friendly conveyor cardinally adjacent to (fx, fy) that
        outputs INTO (fx, fy). Returns ((ux, uy), Direction) — the conveyor's
        position and its current output direction (= direction from upstream
        toward the foundry tile). Returns (None, None) if none found.
        Splitters and bridges are skipped — we only care about replaceable
        plain conveyors (armoured included)."""
        my_team = ct.get_team()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = fx + dx, fy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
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
            if etype not in (EntityType.CONVEYOR, EntityType.ARMOURED_CONVEYOR):
                continue
            direction = ct.get_direction(bid)
            delta = _DIRECTION_TO_DELTA.get(direction)
            if delta is None:
                continue
            out_x, out_y = nx + delta[0], ny + delta[1]
            if out_x == fx and out_y == fy:
                return (nx, ny), direction
        return None, None

    def _fb_trace_upstream_from(self, ct: Controller, sx: int, sy: int):
        """BFS upstream from (sx, sy) — same logic as _fb_trace_ax_chain but
        with an arbitrary start tile. Returns the set of upstream tiles
        (including the start). Used to mark phase-5's 2nd-splitter chain as
        processed so future raw-ax detection skips it."""
        chain = {(sx, sy)}
        queue = [(sx, sy)]
        my_team = ct.get_team()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        while queue:
            cx, cy = queue.pop(0)
            if len(chain) >= 15:
                break
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = cx + ddx, cy + ddy
                if (nx, ny) in chain:
                    continue
                # Bounds check before any cambc query — get_tile_building_id
                # raises GameError on out-of-bounds positions (e.g. splitter
                # placed on a map edge expanding into x=-1 / y=-1).
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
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

    def _run_fb_phase5(self, ct: Controller):
        """Phase 5: reconnect the supply chain that phase 2 broke.

        Foundry placement demolished a conveyor that had been feeding core.
        Items now go to the foundry instead of through to core. To preserve
        throughput:
          1. 'find'          — locate the upstream conveyor U that was feeding
                               the foundry tile. None → nothing to reconnect.
          2. 'place'         — destroy U and place a 2nd splitter there with
                               primary direction toward the foundry (so the
                               foundry still gets fed). _execute_build is
                               pre-gated on splitter+reserve so we don't tear
                               down U we can't replace.
          3. 'check_connect' — examine the 2 perpendicular outputs:
                                 both covered (existing conveyor / bridge /
                                 core tile) → done.
                                 otherwise pick an uncovered terminal to
                                 route to core.
          4. 'connect'       — walk the bot onto the chosen perpendicular
                               output and drive _run_conveyor_build to lay
                               a chain to core.
        After phase 5 finishes the 2nd splitter's upstream chain is added
        to _fb_all_processed_chains so it isn't re-processed later.
        """
        from constants import RESERVE_MULTIPLIER

        # ------------------------------------------------------------------
        # Sub-step: find upstream conveyor of the foundry tile
        # ------------------------------------------------------------------
        if self._fb_p5_step == 'find':
            if self._fb_foundry_target is None:
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/find: no foundry target; -> phase 4")
                self._fb_phase = 4
                return
            fx, fy = self._fb_foundry_target
            u_pos, u_dir = self._fb_find_upstream_conveyor(ct, fx, fy)
            if u_pos is None:
                # No upstream conveyor — chain ended at the broken tile. Done.
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/find: no upstream conveyor at foundry {(fx,fy)}; -> phase 4")
                self._fb_phase = 4
                return
            # Splitter primary = same direction U was outputting (toward
            # foundry). Use _fb_find_upstream_dir for upstream-aware
            # orientation; fall back to U's own direction if no feeder found.
            upstream_dir = self._fb_find_upstream_dir(ct, u_pos[0], u_pos[1])
            self._fb_p5_splitter_pos = u_pos
            self._fb_p5_splitter_dir = upstream_dir if upstream_dir is not None else u_dir
            _fdbg(f"[fb R{ct.get_current_round()}] phase5/find: upstream U={u_pos} u_dir={u_dir} splitter_dir={self._fb_p5_splitter_dir} -> place")
            print(f"[FB r{ct.get_current_round()}] phase=5/find upstream_U={u_pos} splitter_dir={self._fb_p5_splitter_dir} -> step=place")
            self._fb_p5_step = 'place'
            return

        # ------------------------------------------------------------------
        # Sub-step: place the 2nd splitter (gated on splitter + reserve)
        # ------------------------------------------------------------------
        if self._fb_p5_step == 'place':
            if self._fb_p5_splitter_pos is None or self._fb_p5_splitter_dir is None:
                self._fb_phase = 4
                return
            # Pre-gate on splitter cost + reserve — same pattern as phase 2.
            split_ti, split_ax = ct.get_splitter_cost()
            bot_ti, _ = ct.get_builder_bot_cost()
            sent_ti, _ = ct.get_sentinel_cost()
            reserve = RESERVE_MULTIPLIER * (bot_ti + sent_ti)
            ti, ax = ct.get_global_resources()
            if (ti - split_ti) < reserve or ax < split_ax:
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/place: waiting funds ti={ti}/{split_ti}+{reserve} ax={ax}/{split_ax}")
                return  # wait
            sx, sy = self._fb_p5_splitter_pos
            result = self._execute_build(ct, "splitter", sx, sy,
                                          build_dir=self._fb_p5_splitter_dir)
            if result is True:
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/place: 2nd SPLITTER placed at {(sx,sy)} dir={self._fb_p5_splitter_dir}")
                print(f"[FB r{ct.get_current_round()}] phase=5/place 2nd splitter OK at=({sx},{sy}) -> step=check_connect")
                # Mark this chain's upstream so future raw-ax detection skips it.
                self._fb_all_processed_chains |= self._fb_trace_upstream_from(ct, sx, sy)
                self._fb_p5_step = 'check_connect'
            elif result is None:
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/place: splitter target {(sx,sy)} unreachable; -> phase 4")
                print(f"[FB r{ct.get_current_round()}] phase=5/place splitter build=None at=({sx},{sy}) -> phase=4")
                # Couldn't reach / place — give up on phase 5.
                self._fb_phase = 4
            return

        # ------------------------------------------------------------------
        # Sub-step: decide which perpendicular terminal to connect (if any)
        # ------------------------------------------------------------------
        if self._fb_p5_step == 'check_connect':
            sx, sy = self._fb_p5_splitter_pos
            sdir = self._fb_p5_splitter_dir
            dx, dy = _DIRECTION_TO_DELTA[sdir]
            # Perpendicular outputs (left = rotate 90° left, right = right).
            left = (sx + dy, sy - dx)
            right = (sx - dy, sy + dx)
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()

            def covered(tx, ty):
                """True if terminal is already routed (conveyor/bridge/core)
                or unusable (off-map / wall) — no extra connect needed."""
                if tx < 0 or tx >= map_w or ty < 0 or ty >= map_h:
                    return True
                if self.terrain_map.get((tx, ty), T_UNKNOWN) == T_WALL:
                    return True
                if self._is_core_tile(tx, ty):
                    return True
                ent = self.entity_map.get((tx, ty), E_NONE)
                if ent in (E_CONVEYOR, E_BRIDGE):
                    return True
                return False

            left_done = covered(*left)
            right_done = covered(*right)
            _fdbg(f"[fb R{ct.get_current_round()}] phase5/check_connect: left={left} done={left_done} right={right} done={right_done}")
            if left_done and right_done:
                _fdbg(f"[fb R{ct.get_current_round()}] phase5: both perpendiculars covered; -> phase 4")
                self._fb_phase = 4
                return
            # Pick the uncovered terminal (or either if both uncovered).
            self._fb_p5_connect_pos = left if not left_done else right
            _fdbg(f"[fb R{ct.get_current_round()}] phase5: connect terminal = {self._fb_p5_connect_pos} -> connect")
            print(f"[FB r{ct.get_current_round()}] phase=5/check_connect terminal={self._fb_p5_connect_pos} -> step=connect")
            self._fb_p5_step = 'connect'
            return

        # ------------------------------------------------------------------
        # Sub-step: walk to the chosen terminal, then route to core via
        # _run_conveyor_build
        # ------------------------------------------------------------------
        if self._fb_p5_step == 'connect':
            cpos = self._fb_p5_connect_pos
            if cpos is None:
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/connect: no connect pos; -> phase 4")
                self._fb_phase = 4
                return
            pos = ct.get_position()
            cx, cy = cpos
            if (pos.x, pos.y) != cpos and not self._conveyor_mode:
                # Walk to the perpendicular terminal first.
                if self.walk_toward(ct, cx, cy) is None:
                    _fdbg(f"[fb R{ct.get_current_round()}] phase5/connect: terminal {cpos} unreachable; -> phase 4")
                    print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=5/connect walk_toward=None terminal={cpos} -> phase=4")
                    self._fb_phase = 4  # unreachable, give up
                return
            # On terminal: enter conveyor build mode if not already.
            if not self._conveyor_mode:
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/connect: on terminal {cpos}; entering conveyor_mode")
                print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=5/connect on terminal -> conveyor_mode=True")
                self._conveyor_mode = True
                self._my_chain_tiles = set()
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
            if not self._conveyor_mode:
                # Done — chain to core complete.
                _fdbg(f"[fb R{ct.get_current_round()}] phase5/connect: chain to core complete; -> phase 4")
                print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=5/connect chain complete -> phase=4")
                self._fb_phase = 4
            return

        # Unknown sub-step — bail.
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
            print(f"[FB r{ct.get_current_round()} ({pos.x},{pos.y})] phase=4 reached core -> reset to phase=1")
            self._fb_target_pos = None
            self._fb_target_dir = None
            self._fb_target_kind = None
            self._fb_foundry_target = None
            self._fb_stepped_off = False
            self._fb_ax_chain = set()
            self._fb_foundry_replaced_conveyor = False
            self._fb_p5_step = None
            self._fb_p5_splitter_pos = None
            self._fb_p5_splitter_dir = None
            self._fb_p5_connect_pos = None
            self._fb_phase = 1
            self._astar_saved = None
            self._intermediate_goal = None
            return

        # Walk toward core
        if self.walk_toward(ct, cx, cy) is None:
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
