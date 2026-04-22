# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Ore blocker role: rush enemy half, place barriers on enemy ore tiles.

Denies the enemy early ore access by walking onto their side of the map and
placing a BARRIER on each ore tile before they can build a harvester there.
Feature-flagged off by default (MAX_ORE_BLOCKERS=0 in constants.py); enable
by raising MAX_ORE_BLOCKERS and setting ORE_BLOCKER_SPAWN_AFTER to control the
spawn timing (after N initial harvesters).

Half-of-map definition (`_ob_in_enemy_half`): a tile is "enemy half" if it's
strictly closer to the predicted enemy core than to our core. Works for all 3
symmetry types without case-splitting.

Phases (self._ob_phase):
    "init"         — compute predicted enemy core from current symmetry
                     assumption, mirror our observed ores, transition to
                     "block_targets".
    "block_targets"— walk through mirrored target list in distance order,
                     placing barriers. Validate symmetry each round.
    "block"        — on a specific target tile, firing/placing barrier.
    "travel_core"  — mirrored targets exhausted but enemy core not yet seen;
                     travel toward predicted enemy core to expand vision.
    "block_all"    — enemy core confirmed; aggressive mode — block every
                     known ore in enemy half, explore to find more.
    "explore"      — visit unexplored enemy-half tiles to find hidden ores.
                     Because symmetry is confirmed, each tile we observe also
                     reveals its mirror (doubles coverage).
    "done"         — every enemy-half tile known and blocked; idle.

On confirmation (enemy core directly visible OR 2 of 3 symmetries eliminated),
the scout-style symmetry-elimination flips _ob_sym_validated=True and the
predicted enemy core becomes authoritative.

Public API (OreBlockerMixin):
    _run_ore_blocker(ct)      — main dispatch from main.run() for ROLE_ORE_BLOCKER.

Helpers:
    _ob_mirror / _ob_compute_enemy_core / _ob_in_enemy_half
    _ob_check_enemy_core_visible(ct)         — direct confirmation.
    _ob_validate_symmetry(ct) / _ob_invalidate_symmetry(ct)
    _ob_scan_and_cache(ct)                    — record our-side ores for mirroring.
    _ob_rebuild_mirrored_targets(ct)          — re-mirror after sym change.
    _ob_pick_nearest_target(px, py)           — next unblocked enemy-half ore.

State on self (all prefixed _ob_*):
    _ob_phase, _ob_assumed_sym, _ob_sym_validated, _ob_sym_attempts,
    _ob_cached_ores, _ob_mirrored_targets, _ob_blocked_tiles,
    _ob_current_target, _ob_enemy_core, _ob_explore_target.

Interactions:
    - Reads self.known_symmetry (bulletin-propagated) to short-circuit validation.
    - Uses _execute_build for barrier placement.
    - Can self-transition to ROLE_RANDOM_ATTACK once all enemy-side ores are
      blocked (frees the slot for more aggressive play).
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from cambc import Controller, Direction, EntityType, Position

from constants import (
    DIRECTIONS, T_ORE_TI, T_ORE_AX, T_WALL, T_EMPTY, T_UNKNOWN,
    E_NONE, E_BARRIER, E_HARVESTER, E_BUILDER_BOT, E_CORE, ENEMY_OFFSET,
    _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
    ROLE_RANDOM_ATTACK,
)

if TYPE_CHECKING:
    from typing import Optional


class OreBlockerMixin:
    """Mixin for ore blocker role: mirror our ore tiles via symmetry, block enemy-side ore.

    Phase machine: _ob_phase ∈ {"init","block_targets","block","travel_core",
        "block_all","explore","done"}.
    State: _ob_assumed_sym/_sym_validated/_sym_attempts, _ob_cached_ores,
        _ob_mirrored_targets, _ob_blocked_tiles, _ob_current_target,
        _ob_enemy_core, _ob_explore_target.
    """

    core_pos: Optional[tuple]
    known_symmetry: int
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    forbidden_tiles: set

    # ------------------------------------------------------------------ #
    # Symmetry helpers
    # ------------------------------------------------------------------ #

    def _ob_mirror(self, x, y, sym, w, h):
        if sym == SYM_ROTATION:
            return (w - 1 - x, h - 1 - y)
        elif sym == SYM_VERTICAL:
            return (x, h - 1 - y)
        elif sym == SYM_HORIZONTAL:
            return (w - 1 - x, y)
        return (x, y)

    def _ob_get_effective_sym(self):
        if self.known_symmetry != 0:
            self._ob_sym_validated = True
            return self.known_symmetry
        return self._ob_assumed_sym

    def _ob_compute_enemy_core(self, ct):
        cx, cy = self.core_pos.x, self.core_pos.y
        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._ob_get_effective_sym()
        self._ob_enemy_core = self._ob_mirror(cx, cy, sym, w, h)

    # ------------------------------------------------------------------ #
    # Enemy half check — divides map into TWO halves
    # ------------------------------------------------------------------ #

    def _ob_in_enemy_half(self, x, y):
        """Return True if (x, y) is in the enemy half of the map.
        Uses distance: enemy half = closer to enemy core than to our core."""
        cx, cy = self.core_pos.x, self.core_pos.y
        ecx, ecy = self._ob_enemy_core
        our_dist = (x - cx) ** 2 + (y - cy) ** 2
        enemy_dist = (x - ecx) ** 2 + (y - ecy) ** 2
        return enemy_dist < our_dist

    # ------------------------------------------------------------------ #
    # Enemy core detection
    # ------------------------------------------------------------------ #

    def _ob_check_enemy_core_visible(self, ct):
        if self._ob_enemy_core is None:
            return False
        ecx, ecy = self._ob_enemy_core
        if not ct.is_in_vision(Position(ecx, ecy)):
            return False
        return self.entity_map.get((ecx, ecy), E_NONE) == E_CORE + ENEMY_OFFSET

    def _ob_scan_for_enemy_core(self, ct):
        """Scan vision for any enemy core. If found, update position and confirm sym."""
        for bid in ct.get_nearby_buildings():
            if ct.get_entity_type(bid) == EntityType.CORE and ct.get_team(bid) != ct.get_team():
                epos = ct.get_position(bid)
                self._ob_enemy_core = (epos.x, epos.y)
                self._ob_sym_validated = True
                return True
        return False

    # ------------------------------------------------------------------ #
    # Symmetry validation
    # ------------------------------------------------------------------ #

    def _ob_validate_symmetry(self, ct):
        if self._ob_sym_validated:
            return False, None
        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._ob_assumed_sym
        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            mx, my = self._ob_mirror(tx, ty, sym, w, h)
            mirror_terrain = self.terrain_map.get((mx, my), 0)
            if mirror_terrain == 0:
                continue
            our_terrain = self.terrain_map.get((tx, ty), 0)
            if our_terrain == 0:
                continue
            mismatch = False
            ore_tile = None
            if our_terrain == T_WALL and mirror_terrain != T_WALL:
                mismatch = True
            elif mirror_terrain == T_WALL and our_terrain != T_WALL:
                mismatch = True
            elif our_terrain in (T_ORE_TI, T_ORE_AX) and mirror_terrain == T_EMPTY:
                mismatch = True
                ore_tile = (tx, ty)
            elif mirror_terrain in (T_ORE_TI, T_ORE_AX) and our_terrain == T_EMPTY:
                mismatch = True
                ore_tile = (mx, my)
            if mismatch:
                self._ob_invalidate_symmetry(ct, ore_tile)
                return True, ore_tile
        return False, None

    def _ob_invalidate_symmetry(self, ct, ore_to_block):
        old_sym = self._ob_assumed_sym
        if old_sym in self._ob_sym_attempts:
            self._ob_sym_attempts.remove(old_sym)

        if not self._ob_sym_attempts:
            #print(f"OB: all symmetries exhausted, keeping sym={self._ob_assumed_sym}", file=sys.stderr)
            self._ob_compute_enemy_core(ct)
            self._ob_rebuild_mirrored_targets(ct)
            self._ob_reset_nav()
            self._ob_current_target = None
            self._ob_phase = "block_targets"
            return

        self._ob_assumed_sym = self._ob_sym_attempts[0]
        #print(f"OB: sym {old_sym} invalidated -> trying sym={self._ob_assumed_sym}", file=sys.stderr)

        if len(self._ob_sym_attempts) == 1:
            self._ob_sym_validated = True
            #print(f"OB: only sym={self._ob_assumed_sym} left, confirmed by elimination", file=sys.stderr)

        self._ob_compute_enemy_core(ct)
        self._ob_rebuild_mirrored_targets(ct)
        self._ob_reset_nav()

        if ore_to_block is not None and self._ob_in_enemy_half(*ore_to_block):
            self._ob_current_target = ore_to_block
            self._ob_phase = "block"
            #print(f"OB: blocking confirmed ore {ore_to_block}", file=sys.stderr)
        elif self._ob_sym_validated:
            self._ob_current_target = None
            self._ob_phase = "travel_core"
            #print(f"OB: symmetry locked, heading to enemy core {self._ob_enemy_core}", file=sys.stderr)
        else:
            self._ob_current_target = None
            self._ob_phase = "block_targets"
            #print(f"OB: new enemy_core={self._ob_enemy_core}, retargeting", file=sys.stderr)

    def _ob_reset_nav(self):
        self._astar_saved = None
        self._intermediate_goal = None
        self._visited_tiles.clear()

    # ------------------------------------------------------------------ #
    # Ore caching & mirroring
    # ------------------------------------------------------------------ #

    def _ob_scan_and_cache(self, ct):
        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            t = self.terrain_map.get((tx, ty), T_UNKNOWN)
            if t in (T_ORE_TI, T_ORE_AX):
                if (tx, ty) not in self._ob_cached_ores:
                    self._ob_cached_ores.append((tx, ty))

    def _ob_mirror_visible_terrain(self, ct):
        """Once symmetry confirmed, mirror visible tiles into terrain_map."""
        if not self._ob_sym_validated:
            return
        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._ob_get_effective_sym()
        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            t = self.terrain_map.get((tx, ty), T_UNKNOWN)
            if t == T_UNKNOWN:
                continue
            mx, my = self._ob_mirror(tx, ty, sym, w, h)
            if self.terrain_map.get((mx, my), T_UNKNOWN) == T_UNKNOWN:
                self.terrain_map[(mx, my)] = t
                if t in (T_ORE_TI, T_ORE_AX):
                    if (mx, my) not in self._ob_cached_ores:
                        self._ob_cached_ores.append((mx, my))

    def _ob_rebuild_mirrored_targets(self, ct):
        """Mirror cached ores. Only keeps targets in the ENEMY HALF."""
        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._ob_get_effective_sym()
        seen = set()
        targets = []
        for (x, y) in self._ob_cached_ores:
            mx, my = self._ob_mirror(x, y, sym, w, h)
            if (mx, my) in seen or (mx, my) in self._ob_blocked_tiles:
                continue
            if not self._ob_in_enemy_half(mx, my):
                continue
            seen.add((mx, my))
            ore_type = self.terrain_map.get((x, y), T_ORE_TI)
            targets.append((mx, my, ore_type))
        self._ob_mirrored_targets = targets

    # ------------------------------------------------------------------ #
    # Target picking — all filtered to enemy half only
    # ------------------------------------------------------------------ #

    def _ob_find_adjacent_ore(self, ct, px, py):
        """Adjacent ore (dist² ≤ 2) in enemy half only."""
        best = None
        best_dist = float('inf')
        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            bot_dist = (tx - px) ** 2 + (ty - py) ** 2
            if bot_dist > 2:
                continue
            t = self.terrain_map.get((tx, ty), T_UNKNOWN)
            if t not in (T_ORE_TI, T_ORE_AX):
                continue
            if (tx, ty) in self._ob_blocked_tiles:
                continue
            if not self._ob_in_enemy_half(tx, ty):
                continue
            ent = self.entity_map.get((tx, ty), E_NONE)
            if ent in (E_BARRIER, E_BARRIER + ENEMY_OFFSET,
                       E_HARVESTER, E_HARVESTER + ENEMY_OFFSET):
                continue
            if bot_dist < best_dist:
                best_dist = bot_dist
                best = (tx, ty)
        return best

    def _ob_find_any_visible_ore(self, ct, px, py):
        """Closest visible ore in enemy half (full vision range)."""
        best = None
        best_dist = float('inf')
        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            t = self.terrain_map.get((tx, ty), T_UNKNOWN)
            if t not in (T_ORE_TI, T_ORE_AX):
                continue
            if (tx, ty) in self._ob_blocked_tiles or (tx, ty) in self.unreachable_tiles:
                continue
            if not self._ob_in_enemy_half(tx, ty):
                continue
            ent = self.entity_map.get((tx, ty), E_NONE)
            if ent in (E_BARRIER, E_BARRIER + ENEMY_OFFSET,
                       E_HARVESTER, E_HARVESTER + ENEMY_OFFSET):
                continue
            bot_dist = (tx - px) ** 2 + (ty - py) ** 2
            if t == T_ORE_AX:
                bot_dist -= 1
            if bot_dist < best_dist:
                best_dist = bot_dist
                best = (tx, ty)
        return best

    def _ob_pick_nearest_mirrored(self, px, py):
        """Nearest mirrored target (already filtered to enemy half in rebuild)."""
        best = None
        best_dist = float('inf')
        for (mx, my, ore_type) in self._ob_mirrored_targets:
            if (mx, my) in self._ob_blocked_tiles or (mx, my) in self.unreachable_tiles:
                continue
            ent = self.entity_map.get((mx, my), E_NONE)
            if ent == E_BARRIER or ent == E_BARRIER + ENEMY_OFFSET:
                continue
            dist = (px - mx) ** 2 + (py - my) ** 2
            if ore_type == T_ORE_AX:
                dist -= 1
            if dist < best_dist:
                best_dist = dist
                best = (mx, my)
        return best

    # ------------------------------------------------------------------ #
    # Exploration — enemy half only
    # ------------------------------------------------------------------ #

    def _ob_pick_explore_target(self, ct, px, py):
        """Nearest unexplored tile in enemy half."""
        w, h = ct.get_map_width(), ct.get_map_height()
        best = None
        best_dist = float('inf')
        for x in range(0, w, 2):
            for y in range(0, h, 2):
                if not self._ob_in_enemy_half(x, y):
                    continue
                if (x, y) in self.unreachable_tiles:
                    continue
                if self.terrain_map.get((x, y), T_UNKNOWN) != T_UNKNOWN:
                    continue
                dist = (px - x) ** 2 + (py - y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best = (x, y)
        return best

    # ------------------------------------------------------------------ #
    # Debug drawing
    # ------------------------------------------------------------------ #

    def _ob_draw_debug(self, ct):
        pos = ct.get_position()
        for (mx, my, _) in self._ob_mirrored_targets:
            if (mx, my) not in self._ob_blocked_tiles:
                ct.draw_indicator_dot(Position(mx, my), 255, 255, 0)
        if self._ob_current_target is not None:
            tx, ty = self._ob_current_target
            ct.draw_indicator_dot(Position(tx, ty), 255, 0, 0)
            ct.draw_indicator_line(pos, Position(tx, ty), 0, 128, 0)
        for (bx, by) in self._ob_blocked_tiles:
            ct.draw_indicator_dot(Position(bx, by), 0, 255, 255)
        if self._ob_enemy_core is not None:
            ecx, ecy = self._ob_enemy_core
            ct.draw_indicator_dot(Position(ecx, ecy), 255, 0, 255)

    # ------------------------------------------------------------------ #
    # Main run method
    # ------------------------------------------------------------------ #

    def _run_ore_blocker(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()

        # --- Position-stuck reset: clear A* state if pinned for 10+ rounds ---
        cur = (px, py)
        if cur == self._stuck_pos:
            self._stuck_count += 1
        else:
            self._stuck_pos = cur
            self._stuck_count = 0
        if self._stuck_count >= 10:
            print(f"[OB r{r} ({px},{py})] STUCK>=10 reset astar_saved/visited")
            self._astar_saved = None
            self._visited_tiles.clear()
            self._intermediate_goal = None
            self._stuck_count = 0

        # --- First-run init ---
        if self._ob_phase == "init":
            if self.known_symmetry != 0:
                self._ob_sym_validated = True
                self._ob_assumed_sym = self.known_symmetry
            self._ob_compute_enemy_core(ct)
            self._ob_phase = "block_targets"
            print(f"[OB r{r} ({px},{py})] phase=init->block_targets sym={self._ob_get_effective_sym()} enemy_core={self._ob_enemy_core}")

        # --- Every round ---
        self._ob_scan_and_cache(ct)
        self._ob_mirror_visible_terrain(ct)
        self._ob_validate_symmetry(ct)
        self._ob_rebuild_mirrored_targets(ct)
        # Sync canonical enemy_core_pos with role belief so the harness's
        # target_is_e_core picker uses _ob_enemy_core (which tracks the assumed
        # symmetry; canonical may still be None pre-validation).
        if self._ob_enemy_core is not None:
            self.enemy_core_pos = self._ob_enemy_core
        #self._ob_draw_debug(ct)

        # --- Enemy core detection — any phase ---
        if not self._ob_sym_validated and self._ob_scan_for_enemy_core(ct):
            self._ob_phase = "block_all"
            self._ob_current_target = None
            self._ob_explore_target = None
            self._ob_reset_nav()
            self._ob_rebuild_mirrored_targets(ct)
            print(f"[OB r{r} ({px},{py})] phase=*->block_all enemy_core={self._ob_enemy_core}")
            return

        # ============================================================== #
        # Phase: block_targets — visit mirrored ore in enemy half
        # ============================================================== #
        if self._ob_phase == "block_targets":
            adj_ore = self._ob_find_adjacent_ore(ct, px, py)
            if adj_ore is not None and adj_ore != self._ob_current_target:
                self._ob_current_target = adj_ore
                self._ob_reset_nav()

            if self._ob_current_target is None:
                target = self._ob_pick_nearest_mirrored(px, py)
                if target is None:
                    self._ob_phase = "travel_core"
                    self._ob_reset_nav()
                    print(f"[OB r{r} ({px},{py})] phase=block_targets->travel_core no_mirrored_targets")
                    return
                self._ob_current_target = target
                self._ob_reset_nav()

            tx, ty = self._ob_current_target
            result = self._ob_do_block(ct, px, py, tx, ty)
            if result == "done":
                self._ob_current_target = None
                self._ob_reset_nav()
            return

        # ============================================================== #
        # Phase: block — single confirmed ore from validation
        # ============================================================== #
        if self._ob_phase == "block":
            if self._ob_current_target is None:
                self._ob_phase = "block_targets"
                return

            adj_ore = self._ob_find_adjacent_ore(ct, px, py)
            if adj_ore is not None and adj_ore != self._ob_current_target:
                self._ob_current_target = adj_ore
                self._ob_reset_nav()

            tx, ty = self._ob_current_target
            result = self._ob_do_block(ct, px, py, tx, ty)
            if result == "done" or result == "skip":
                self._ob_current_target = None
                self._ob_phase = "block_targets"
                self._ob_reset_nav()
            return

        # ============================================================== #
        # Phase: travel_core — reach enemy core to confirm symmetry
        # ============================================================== #
        if self._ob_phase == "travel_core":
            ecx, ecy = self._ob_enemy_core

            adj_ore = self._ob_find_adjacent_ore(ct, px, py)
            if adj_ore is not None:
                self._ob_current_target = adj_ore
                self._ob_phase = "block"
                self._ob_reset_nav()
                return

            if not self._ob_sym_validated:
                target = self._ob_pick_nearest_mirrored(px, py)
                if target is not None:
                    self._ob_current_target = target
                    self._ob_phase = "block_targets"
                    self._ob_reset_nav()
                    return

            if self._ob_check_enemy_core_visible(ct):
                self._ob_sym_validated = True
                self._ob_phase = "block_all"
                self._ob_current_target = None
                self._ob_reset_nav()
                self._ob_rebuild_mirrored_targets(ct)
                print(f"[OB r{r} ({px},{py})] phase=travel_core->block_all sym_confirmed @({ecx},{ecy})")
                return

            # Symmetry already validated and bot is in the staging band (dist² ≤ 25
            # from predicted enemy core) → handoff to block_all without waiting for
            # actual core visibility. Mirrors the old "arrived at travel_goal AND
            # sym_validated" branch.
            dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
            if self._ob_sym_validated and 2 < dist_sq <= 25:
                self._ob_phase = "block_all"
                self._ob_current_target = None
                self._ob_reset_nav()
                self._ob_rebuild_mirrored_targets(ct)
                return

            self._attacker_move_toward(ct, 0, 0, target_is_e_core=True)
            return

        # ============================================================== #
        # Phase: block_all — symmetry confirmed, block all enemy half ores
        # ============================================================== #
        if self._ob_phase == "block_all":
            adj_ore = self._ob_find_adjacent_ore(ct, px, py)
            if adj_ore is not None and adj_ore != self._ob_current_target:
                self._ob_current_target = adj_ore
                self._ob_reset_nav()

            vis_ore = self._ob_find_any_visible_ore(ct, px, py)

            if self._ob_current_target is None:
                target = vis_ore
                if target is None:
                    target = self._ob_pick_nearest_mirrored(px, py)
                if target is None:
                    self._ob_phase = "explore"
                    self._ob_explore_target = None
                    self._ob_reset_nav()
                    print(f"[OB r{r} ({px},{py})] phase=block_all->explore known_ores_blocked")
                    return
                self._ob_current_target = target
                self._ob_reset_nav()
            else:
                if vis_ore is not None:
                    vo_dist = (px - vis_ore[0]) ** 2 + (py - vis_ore[1]) ** 2
                    cur_dist = (px - self._ob_current_target[0]) ** 2 + (py - self._ob_current_target[1]) ** 2
                    if vo_dist < cur_dist:
                        self._ob_current_target = vis_ore
                        self._ob_reset_nav()

            tx, ty = self._ob_current_target
            result = self._ob_do_block(ct, px, py, tx, ty)
            if result == "done" or result == "skip":
                self._ob_current_target = None
                self._ob_reset_nav()
            return

        # ============================================================== #
        # Phase: explore — roam enemy half, discover remaining ores
        # ============================================================== #
        if self._ob_phase == "explore":
            adj_ore = self._ob_find_adjacent_ore(ct, px, py)
            if adj_ore is not None:
                self._ob_current_target = adj_ore
                self._ob_phase = "block_all"
                self._ob_explore_target = None
                self._ob_reset_nav()
                return

            vis_ore = self._ob_find_any_visible_ore(ct, px, py)
            if vis_ore is not None:
                self._ob_current_target = vis_ore
                self._ob_phase = "block_all"
                self._ob_explore_target = None
                self._ob_reset_nav()
                return

            target = self._ob_pick_nearest_mirrored(px, py)
            if target is not None:
                self._ob_current_target = target
                self._ob_phase = "block_all"
                self._ob_explore_target = None
                self._ob_reset_nav()
                return

            # Check if current target already explored
            if self._ob_explore_target is not None:
                ex, ey = self._ob_explore_target
                if self.terrain_map.get((ex, ey), T_UNKNOWN) != T_UNKNOWN:
                    self._ob_explore_target = None
                    self._ob_reset_nav()
                elif (px - ex) ** 2 + (py - ey) ** 2 <= 4:
                    self._ob_explore_target = None
                    self._ob_reset_nav()

            if self._ob_explore_target is None:
                self._ob_explore_target = self._ob_pick_explore_target(ct, px, py)
                self._ob_reset_nav()
                if self._ob_explore_target is None:
                    self._ob_phase = "done"
                    print(f"[OB r{r} ({px},{py})] phase=explore->done all_explored")
                    return

            ex, ey = self._ob_explore_target
            self._debug_goal = (ex, ey)
            w, h = ct.get_map_width(), ct.get_map_height()
            nxt = self._astar_harness(px, py, ex, ey,
                                       self.terrain_map, self.entity_map,
                                       w, h, self.temp_entity_map)
            if nxt is False:
                return
            if nxt is None:
                print(f"[OB r{r} ({px},{py})] phase=explore A*=None target=({ex},{ey}) -> unreachable")
                self.unreachable_tiles.add((ex, ey))
                self._ob_explore_target = None
                self._ob_reset_nav()
                return
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # ============================================================== #
        # Phase: done — switch to random attacker role
        # ============================================================== #
        if self._ob_phase == "done":
            # New mirrored targets may appear from terrain mirroring each round
            target = self._ob_pick_nearest_mirrored(px, py)
            if target is not None:
                self._ob_current_target = target
                self._ob_phase = "block_all"
                self._ob_reset_nav()
                return

            # All enemy ore blocked — become a random attacker
            print(f"[OB r{r} ({px},{py})] phase=done->random_attack all_blocked")
            self.role = ROLE_RANDOM_ATTACK
            self._ra_midpoint = None
            self._ra_phase = "travel_mid"
            self._ra_move_count = 0
            self._ra_current_target = None
            self._ra_sentinel_dir = None
            self._ra_conv_target = None
            self._ra_conv_output_dir = None
            self._ra_destroyed = False
            self._ra_stepoff_pos = None
            self._ra_walk_target = None
            self._astar_saved = None
            self._intermediate_goal = None
            self._visited_tiles.clear()
            return

    # ------------------------------------------------------------------ #
    # Shared blocking logic
    # ------------------------------------------------------------------ #

    def _ob_do_block(self, ct, px, py, tx, ty):
        """Navigate to (tx, ty) and place barrier.
        Returns: "done", "skip", or "working"."""
        ent = self.entity_map.get((tx, ty), E_NONE)
        if ent == E_BARRIER or ent == E_BARRIER + ENEMY_OFFSET:
            self._ob_blocked_tiles.add((tx, ty))
            self._ob_current_target = None
            self._ob_reset_nav()
            return "skip"

        if ct.is_in_vision(Position(tx, ty)):
            actual_terrain = self.terrain_map.get((tx, ty), T_UNKNOWN)
            if actual_terrain not in (T_ORE_TI, T_ORE_AX, T_UNKNOWN):
                self._ob_blocked_tiles.add((tx, ty))
                self._ob_current_target = None
                self._ob_reset_nav()
                #print(f"OB: ({tx},{ty}) not ore (t={actual_terrain}), skip", file=sys.stderr)
                return "skip"
            if ent == E_HARVESTER or ent == E_HARVESTER + ENEMY_OFFSET:
                self._ob_blocked_tiles.add((tx, ty))
                self._ob_current_target = None
                self._ob_reset_nav()
                return "skip"

        self._debug_goal = (tx, ty)

        result = self._execute_build(ct, "barrier", tx, ty)
        r = ct.get_current_round()
        if result is True:
            self._ob_blocked_tiles.add((tx, ty))
            print(f"[OB r{r} ({px},{py})] phase={self._ob_phase} BUILD=True barrier @({tx},{ty})")
            return "done"
        elif result is None:
            print(f"[OB r{r} ({px},{py})] phase={self._ob_phase} BUILD=None barrier @({tx},{ty}) -> unreachable|blocked")
            # Check if a temp entity (builder bot) is blocking the tile —
            # it'll move away, so don't blacklist, just retry later
            temp_ent = self.temp_entity_map.get((tx, ty), E_NONE)
            if temp_ent == E_BUILDER_BOT or temp_ent == E_BUILDER_BOT + ENEMY_OFFSET:
                self._ob_current_target = None
                self._ob_reset_nav()
                #print(f"OB: ({tx},{ty}) blocked by builder bot, will retry", file=sys.stderr)
                return "skip"
            self.unreachable_tiles.add((tx, ty))
            self._ob_current_target = None
            self._ob_reset_nav()
            #print(f"OB: ({tx},{ty}) unreachable, skip", file=sys.stderr)
            return "skip"
        return "working"
