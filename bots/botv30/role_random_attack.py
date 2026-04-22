# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Random attack role: roam enemy half, hunt harvesters & conveyors, place sentinels.

Spawned on a cooldown (RANDOM_ATTACK_COOLDOWN=200 rounds) once Ti/round
thresholds are met (RANDOM_ATTACK_TI_THRESHOLD=60, RANDOM_ATTACK_ROUND_THRESHOLD=51).
A random attacker never picks a specific target — it mirrors friendly ore
positions and friendly harvester positions via the (possibly assumed) symmetry,
and visits the mirrored positions in order. Along the way it destroys enemy
harvesters and enemy conveyors by placing sentinels next to them.

Phases (self._ra_phase):
    "travel_mid"       — move to the midpoint between own core and enemy core
                         to get a first look at the enemy half.
    "visit_targets"    — walk to mirrored Ti ore / friendly harvester positions.
                         Validate symmetry along the way (terrain cross-check
                         vs cached _ra_cached_ti tiles).
    "attack_harvester" — enemy harvester spotted: find a cardinal neighbor,
                         place sentinel facing the harvester.
    "attack_conv"      — enemy conveyor spotted: walk onto it, destroy it,
                         place sentinel on the vacated tile facing enemy core.
    "placing_sentinel" — same-turn step-off + sentinel build (may span 2 rounds).
    "random_walk"      — all mirrored targets exhausted; walk to least-explored
                         tile in enemy half, keep validating symmetry.

Symmetry handling:
    Starts with _ra_assumed_sym=1 (SYM_ROTATION). Each round, if
    _ra_sym_validated is False, cross-check visible terrain against the mirrored
    tile (terrain_map entries only — robust against vision lag). On mismatch,
    rotate to next candidate in _ra_sym_attempts and rebuild _ra_mirrored_targets.
    Flips to True the instant self.known_symmetry becomes non-zero (which
    happens when BulletinMixin._refresh_symmetry picks up a scout report).

Sentinel direction picking (_ra_pick_sentinel_dir_validated, reused by
HarvesterMixin's bridge-walk fallback):
    1. If exactly 1 cardinal neighbor is a harvester (friendly or enemy),
       EXCLUDE that direction (so the sentinel's back doesn't face it).
    2. For remaining 7 dirs, use get_attackable_tiles_from to count enemies
       in each attack cone. Score = (turrets, conveyors, roads, bots).
    3. Tiebreak by facing enemy core.

Public API (RandomAttackMixin):
    _run_random_attack(ct)    — main dispatch from main.run() for ROLE_RANDOM_ATTACK.

Helpers (major):
    _ra_mirror(x, y, sym, w, h)                  — coord mirroring.
    _ra_compute_midpoint(ct)                      — sets _ra_midpoint and
                                                    enemy_core_pos.
    _ra_validate_symmetry(ct) / _ra_invalidate_symmetry(ct)
                                                  — drives symmetry elimination.
    _ra_scan_and_cache(ct)                        — record Ti ores + friendly
                                                    harvesters for mirroring.
    _ra_rebuild_mirrored_targets(ct)              — re-mirror caches after
                                                    a symmetry flip.
    _ra_pick_nearest_target(px, py)               — next mirrored target.
    _ra_pick_sentinel_dir_validated(ct, sx, sy)   — direction picker.
    _ra_best_sentinel_spot(ct, hx, hy)            — cardinal neighbor of harvester.

State on self (all prefixed _ra_*):
    _ra_phase, _ra_assumed_sym, _ra_sym_validated, _ra_sym_attempts,
    _ra_cached_ti, _ra_cached_harvesters, _ra_mirrored_targets,
    _ra_current_target, _ra_midpoint, _ra_move_count, _ra_sentinel_dir,
    _ra_conv_target, _ra_conv_output_dir, _ra_destroyed, _ra_stepoff_pos,
    _ra_walk_target.

Interactions:
    - Calls _attacker_move_toward (role_attacker.py) and _execute_build.
    - Reads bulletin-propagated symmetry via self.known_symmetry.
    - Sets self.enemy_core_pos (consumed by attacker helpers).
"""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

from cambc import Controller, Direction, EntityType, Position

from constants import (
    DIRECTIONS, _CARDINAL_DELTAS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    E_NONE, E_ROAD, E_HARVESTER, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_SPLITTER, E_BRIDGE,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER, E_BARRIER, E_BUILDER_BOT, E_MARKER,
    ENEMY_OFFSET, T_WALL, T_ORE_TI, T_ORE_AX, T_EMPTY,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
)

_RA_SENTINEL_RANGE_SQ = 32

# Enemy codes grouped by priority for sentinel targeting
_RA_ENEMY_HARVESTERS = frozenset((E_HARVESTER + ENEMY_OFFSET,))
_RA_ENEMY_SUPPLY = frozenset((
    E_CONVEYOR + ENEMY_OFFSET, E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_SPLITTER + ENEMY_OFFSET, E_BRIDGE + ENEMY_OFFSET,
))
_RA_ENEMY_TURRETS = frozenset((
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET, E_LAUNCHER + ENEMY_OFFSET,
))
_RA_ENEMY_OTHER = frozenset((E_BARRIER + ENEMY_OFFSET,))

if TYPE_CHECKING:
    from typing import Optional
    from cambc import Position as PositionType


class RandomAttackMixin:
    """Mixin for random attack role: mirror friendly positions, visit them on enemy side.

    Phase machine: _ra_phase ∈ {"travel_mid","visit_targets","attack_harvester",
        "attack_conv","placing_sentinel","random_walk"}.
    State: _ra_assumed_sym/_sym_validated/_sym_attempts, _ra_cached_ti/_harvesters,
        _ra_mirrored_targets, _ra_current_target, _ra_midpoint,
        _ra_sentinel_dir, _ra_conv_target/_output_dir/_destroyed/_stepoff_pos,
        _ra_walk_target, _ra_move_count.
    """

    core_pos: Optional[PositionType]
    known_symmetry: int
    enemy_core_pos: Optional[tuple]
    entity_map: dict
    terrain_map: dict
    temp_entity_map: dict

    # ------------------------------------------------------------------ #
    # Symmetry helpers
    # ------------------------------------------------------------------ #

    def _ra_mirror(self, x, y, sym, w, h):
        """Mirror (x, y) according to symmetry type."""
        if sym == SYM_ROTATION:
            return (w - 1 - x, h - 1 - y)
        elif sym == SYM_VERTICAL:
            return (x, h - 1 - y)
        elif sym == SYM_HORIZONTAL:
            return (w - 1 - x, y)
        return (x, y)

    def _ra_get_effective_sym(self):
        """Return the effective symmetry: known if available, else assumed."""
        if self.known_symmetry != 0:
            self._ra_sym_validated = True
            return self.known_symmetry
        return self._ra_assumed_sym

    def _ra_compute_enemy_core(self, ct):
        """Compute enemy core position from effective symmetry."""
        cx, cy = self.core_pos.x, self.core_pos.y
        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._ra_get_effective_sym()
        return self._ra_mirror(cx, cy, sym, w, h)

    def _ra_compute_midpoint(self, ct):
        """Compute midpoint between own core and enemy core."""
        ecx, ecy = self._ra_compute_enemy_core(ct)
        cx, cy = self.core_pos.x, self.core_pos.y
        self._ra_midpoint = ((cx + ecx) // 2, (cy + ecy) // 2)
        # Also update enemy_core_pos for _attacker_move_toward
        self.enemy_core_pos = (ecx, ecy)

    # ------------------------------------------------------------------ #
    # Symmetry validation
    # ------------------------------------------------------------------ #

    def _ra_get_terrain_code(self, x, y):
        """Get terrain code at (x, y), treating harvester tiles as underlying ore."""
        t = self.terrain_map.get((x, y), 0)
        if t == 0:
            return 0  # unknown
        # If there's a harvester here, the terrain is ore — return it as-is
        # (harvesters sit on ore tiles, terrain_map already stores the ore code)
        return t

    def _ra_validate_symmetry(self, ct):
        """Check visible tiles against mirrored positions to validate current symmetry.
        If mismatch found, switch to next symmetry assumption."""
        if self._ra_sym_validated:
            return  # confirmed from bulletin, no need to check

        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._ra_assumed_sym

        # Check tiles in vision
        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            mx, my = self._ra_mirror(tx, ty, sym, w, h)

            # Only compare if mirror has been observed
            mirror_terrain = self.terrain_map.get((mx, my), 0)
            if mirror_terrain == 0:
                continue  # mirror not yet seen

            our_terrain = self._ra_get_terrain_code(tx, ty)
            mir_terrain = self._ra_get_terrain_code(mx, my)

            # Only validate with walls and ores
            # Mismatch: wall vs non-wall, or ore vs different terrain type
            mismatch = False
            if our_terrain == T_WALL and mir_terrain != T_WALL:
                mismatch = True
            elif mir_terrain == T_WALL and our_terrain != T_WALL:
                mismatch = True
            elif our_terrain in (T_ORE_TI, T_ORE_AX) and mir_terrain not in (T_ORE_TI, T_ORE_AX, 0):
                # Ore here but not ore there (and not unknown)
                if mir_terrain == T_EMPTY:
                    mismatch = True
            elif mir_terrain in (T_ORE_TI, T_ORE_AX) and our_terrain not in (T_ORE_TI, T_ORE_AX, 0):
                if our_terrain == T_EMPTY:
                    mismatch = True

            if mismatch:
                # Current symmetry is wrong — try next
                self._ra_invalidate_symmetry(ct)
                return

    def _ra_invalidate_symmetry(self, ct):
        """Current symmetry assumption is wrong. Try the next one."""
        # Remove current assumption from attempts list
        if self._ra_assumed_sym in self._ra_sym_attempts:
            self._ra_sym_attempts.remove(self._ra_assumed_sym)

        r = ct.get_current_round()
        pos = ct.get_position()
        if self._ra_sym_attempts:
            self._ra_assumed_sym = self._ra_sym_attempts[0]
            print(f"[RA r{r} ({pos.x},{pos.y})] symmetry invalidated, trying sym={self._ra_assumed_sym}")
        else:
            print(f"[RA r{r} ({pos.x},{pos.y})] all symmetries exhausted, keeping sym={self._ra_assumed_sym}")
            return

        # Recalculate enemy core + midpoint
        self._ra_compute_midpoint(ct)

        # Re-mirror cached positions
        self._ra_rebuild_mirrored_targets(ct)

        # Reset A* state since goal changed
        self._astar_saved = None
        self._intermediate_goal = None

    # ------------------------------------------------------------------ #
    # Caching and target management
    # ------------------------------------------------------------------ #

    def _ra_scan_and_cache(self, ct):
        """Scan vision and cache Ti ore tiles and friendly harvester positions."""
        my_team = ct.get_team()
        for tile_pos in ct.get_nearby_tiles():
            tx, ty = tile_pos.x, tile_pos.y
            if self.terrain_map.get((tx, ty)) == T_ORE_TI:
                if (tx, ty) not in self._ra_cached_ti:
                    self._ra_cached_ti.append((tx, ty))

        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                continue
            if ct.get_entity_type(uid) != EntityType.BUILDER_BOT:
                # Check for harvesters (buildings)
                continue

        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            if ct.get_entity_type(bid) == EntityType.HARVESTER:
                hpos = ct.get_position(bid)
                key = (hpos.x, hpos.y)
                if key not in self._ra_cached_harvesters:
                    self._ra_cached_harvesters.append(key)

    def _ra_rebuild_mirrored_targets(self, ct):
        """Mirror all cached Ti/harvester positions using current symmetry."""
        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self._ra_get_effective_sym()
        seen = set()
        targets = []
        for (x, y) in self._ra_cached_ti:
            mx, my = self._ra_mirror(x, y, sym, w, h)
            if (mx, my) not in seen and (mx, my) not in self.forbidden_tiles:
                seen.add((mx, my))
                targets.append((mx, my))
        for (x, y) in self._ra_cached_harvesters:
            mx, my = self._ra_mirror(x, y, sym, w, h)
            if (mx, my) not in seen and (mx, my) not in self.forbidden_tiles:
                seen.add((mx, my))
                targets.append((mx, my))
        self._ra_mirrored_targets = targets

    def _ra_pick_nearest_target(self, px, py):
        """Pick the nearest mirrored target and set it as current."""
        if not self._ra_mirrored_targets:
            return None
        best = None
        best_dist = float('inf')
        for (tx, ty) in self._ra_mirrored_targets:
            if (tx, ty) in self.forbidden_tiles:
                continue
            d = (px - tx) ** 2 + (py - ty) ** 2
            if d < best_dist:
                best_dist = d
                best = (tx, ty)
        return best

    # ------------------------------------------------------------------ #
    # Sentinel direction: ODEF-style can_fire_from validation
    # ------------------------------------------------------------------ #

    def _ra_pick_sentinel_dir_validated(self, ct, sx, sy):
        """Pick sentinel direction by maximising enemy entities in attack region.

        1. If exactly 1 harvester (friendly or enemy) is cardinally adjacent,
           exclude the direction toward it.  Otherwise exclude nothing.
        2. If the enemy core is within sentinel vision range (dist² ≤ 32),
           face directly toward it (unless that direction is excluded).
        3. For remaining dirs, count enemies in attack region via
           get_attackable_tiles_from.  Tiebreak order:
           enemy turrets > enemy conveyors > enemy roads > enemy builder bots.
        4. Final tiebreaker: face toward enemy core (uses assumed symmetry).

        Returns a Direction, or DIRECTIONS[0] as last resort.
        """
        sentinel_pos = Position(sx, sy)

        # Step 1: exclude direction if exactly 1 adjacent harvester
        exclude_dir = None
        harv_count = 0
        harv_dir = None
        enemy_harv = E_HARVESTER + ENEMY_OFFSET
        for dx, dy in _CARDINAL_DELTAS:
            ec = self.entity_map.get((sx + dx, sy + dy), E_NONE)
            if ec == E_HARVESTER or ec == enemy_harv:
                harv_count += 1
                harv_dir = sentinel_pos.direction_to(Position(sx + dx, sy + dy))
        if harv_count == 1:
            exclude_dir = harv_dir

        # Step 2: if enemy core is in vision range, face it (highest priority)
        ecx, ecy = self._ra_compute_enemy_core(ct)
        enemy_core_pos = Position(ecx, ecy)
        if sentinel_pos.distance_squared(enemy_core_pos) <= _RA_SENTINEL_RANGE_SQ:
            core_dir = sentinel_pos.direction_to(enemy_core_pos)
            if core_dir != Direction.CENTRE and core_dir != exclude_dir:
                return core_dir

        # Step 3: score each direction by enemy entity counts
        best_dir = None
        best_score = (-1, -1, -1, -1)
        candidates = []
        enemy_bot = E_BUILDER_BOT + ENEMY_OFFSET
        enemy_road = E_ROAD + ENEMY_OFFSET
        for d in DIRECTIONS:
            if d == exclude_dir:
                continue
            tiles = ct.get_attackable_tiles_from(sentinel_pos, d, EntityType.SENTINEL)
            turrets = convs = roads = bots = 0
            for t in tiles:
                ec = self.entity_map.get((t.x, t.y), E_NONE)
                if ec in _RA_ENEMY_TURRETS:
                    turrets += 1
                elif ec in _RA_ENEMY_SUPPLY:
                    convs += 1
                elif ec == enemy_road:
                    roads += 1
                elif ec == enemy_bot:
                    bots += 1
            score = (turrets, convs, roads, bots)
            if score > best_score:
                best_score = score
                best_dir = d
                candidates = [d]
            elif score == best_score:
                candidates.append(d)

        # Step 3: tiebreaker — face toward enemy core
        if len(candidates) > 1:
            ecx, ecy = self._ra_compute_enemy_core(ct)
            core_dir = sentinel_pos.direction_to(Position(ecx, ecy))
            if core_dir != Direction.CENTRE and core_dir in candidates:
                best_dir = core_dir

        return best_dir if best_dir is not None else DIRECTIONS[0]

    # ------------------------------------------------------------------ #
    # Harvester attack: find closest adjacent cardinal tile, place sentinel
    # ------------------------------------------------------------------ #

    def _ra_best_sentinel_spot(self, ct, hx, hy):
        """Find the closest valid cardinal tile to the bot for sentinel placement
        adjacent to enemy harvester. Uses can_fire_from for direction validation.
        Returns ((nx, ny), best_dir) or (None, None)."""
        if self.terrain_map.get((hx, hy)) == T_ORE_AX:
            return None, None

        friendly_sentinel_count = 0
        for dx, dy in _CARDINAL_DELTAS:
            if self.entity_map.get((hx + dx, hy + dy), E_NONE) == E_SENTINEL:
                friendly_sentinel_count += 1
                if friendly_sentinel_count >= 2:
                    return None, None

        pos = ct.get_position()
        px, py = pos.x, pos.y

        candidates = []
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = hx + dx, hy + dy
            terrain = self.terrain_map.get((nx, ny), 0)
            entity = self.entity_map.get((nx, ny), 0)
            if terrain in _IMPASSABLE_TERRAIN or terrain == 0:
                continue
            if entity in _IMPASSABLE_ENTITIES:
                continue
            # Enemy markers don't block builds — treat like empty for candidate selection.
            if (entity != E_NONE and entity != E_ROAD
                    and entity != E_ROAD + ENEMY_OFFSET
                    and entity != E_MARKER + ENEMY_OFFSET):
                continue
            dist_sq = (px - nx) ** 2 + (py - ny) ** 2
            candidates.append((dist_sq, nx, ny))

        if not candidates:
            return None, None

        # Pick closest to bot
        candidates.sort()
        _, nx, ny = candidates[0]
        best_dir = self._ra_pick_sentinel_dir_validated(ct, nx, ny)
        return (nx, ny), best_dir

    def _ra_check_enemy_harvester_nearby(self, ct):
        """Scan vision for enemy harvesters. Returns (hx, hy) of first one with a
        valid sentinel placement spot, or None."""
        enemy_harvester = E_HARVESTER + ENEMY_OFFSET
        for (x, y), ecode in self.entity_map.items():
            if ecode != enemy_harvester:
                continue
            if not ct.is_in_vision(Position(x, y)):
                continue
            tile, _ = self._ra_best_sentinel_spot(ct, x, y)
            if tile is not None:
                return (x, y)
        return None

    # ------------------------------------------------------------------ #
    # Sentinel direction picking for conveyor attacks
    # ------------------------------------------------------------------ #

    def _ra_pick_sentinel_dir(self, ct, sx, sy):
        """Pick sentinel facing direction using can_fire_from validation."""
        return self._ra_pick_sentinel_dir_validated(ct, sx, sy)

    # ------------------------------------------------------------------ #
    # Conveyor attack helpers
    # ------------------------------------------------------------------ #

    def _ra_find_enemy_conveyor(self, ct):
        """Find the nearest visible enemy conveyor. Returns (x, y) or None."""
        enemy_supply_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))
        pos = ct.get_position()
        px, py = pos.x, pos.y
        best = None
        best_dist = float('inf')
        for (x, y), ecode in self.entity_map.items():
            if ecode not in enemy_supply_codes:
                continue
            if not ct.is_in_vision(Position(x, y)):
                continue
            d = (px - x) ** 2 + (py - y) ** 2
            if d < best_dist:
                best_dist = d
                best = (x, y)
        return best

    # ------------------------------------------------------------------ #
    # Main run method
    # ------------------------------------------------------------------ #

    def _run_random_attack(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        w, h = ct.get_map_width(), ct.get_map_height()
        r = ct.get_current_round()

        # --- First-run setup ---
        if self._ra_midpoint is None:
            # Use known symmetry from bulletin if available, else assume
            if self.known_symmetry != 0:
                self._ra_sym_validated = True
                self._ra_assumed_sym = self.known_symmetry
            self._ra_compute_midpoint(ct)
            print(f"[RA r{r} ({px},{py})] init phase={self._ra_phase} sym={self._ra_assumed_sym} validated={self._ra_sym_validated} midpoint={self._ra_midpoint} enemy_core={self.enemy_core_pos}")

        # --- Every round: scan, cache, validate symmetry ---
        self._ra_scan_and_cache(ct)
        self._ra_validate_symmetry(ct)

        # --- Opportunistic heal: damaged friendlies within dist² ≤ 13 (non-combat phases only) ---
        if self._ra_phase in ("travel_mid", "visit_targets", "random_walk"):
            should_heal = False
            if self._def_phase is not None:
                should_heal = True
            else:
                target = self._find_damaged_friendly(ct)
                if target is not None and target != (px, py):
                    tx, ty = target
                    hdist = (px - tx) ** 2 + (py - ty) ** 2
                    if hdist <= 13:
                        self._def_heal_target = target
                        self._def_phase = "heal" if hdist <= 2 else "heal_walk"
                        should_heal = True
            if should_heal:
                self._run_defender(ct)
                return

        # --- Check for enemy harvesters at any point ---
        # (interrupts current phase if one is found)
        if self._ra_phase not in ("attack_harvester", "attack_conv", "placing_sentinel"):
            harv = self._ra_check_enemy_harvester_nearby(ct)
            if harv is not None:
                hx, hy = harv
                tile, sdir = self._ra_best_sentinel_spot(ct, hx, hy)
                if tile is not None:
                    self._ra_current_target = tile
                    self._ra_sentinel_dir = sdir
                    self._ra_phase = "attack_harvester"
                    self._astar_saved = None
                    self._intermediate_goal = None
                    print(f"[RA r{r} ({px},{py})] enemy harvester @ ({hx},{hy}) -> attack_harvester tile={tile} dir={sdir}")

        # --- Check for enemy conveyors after enough moves ---
        move_threshold = 2 * (w + h)
        if (self._ra_phase not in ("attack_harvester", "attack_conv", "placing_sentinel")
                and self._ra_move_count > move_threshold):
            conv = self._ra_find_enemy_conveyor(ct)
            if conv is not None:
                self._ra_conv_target = conv
                self._ra_phase = "attack_conv"
                self._ra_destroyed = False
                self._astar_saved = None
                self._intermediate_goal = None
                print(f"[RA r{r} ({px},{py})] enemy conveyor @ {conv} -> attack_conv (moves={self._ra_move_count})")

        # ============================================================== #
        # Phase: travel to midpoint
        # ============================================================== #
        if self._ra_phase == "travel_mid":
            mx, my = self._ra_midpoint
            dist_sq = (px - mx) ** 2 + (py - my) ** 2
            if dist_sq <= 4:
                # Arrived at midpoint — build mirrored target list
                self._ra_rebuild_mirrored_targets(ct)
                self._ra_phase = "visit_targets"
                self._astar_saved = None
                self._intermediate_goal = None
                print(f"[RA r{r} ({px},{py})] arrived midpoint, {len(self._ra_mirrored_targets)} mirrored targets -> visit_targets")
                return

            self._debug_goal = (mx, my)
            self._attacker_move_toward(ct, mx, my)
            if ct.get_position() != pos:
                self._ra_move_count += 1
            return

        # ============================================================== #
        # Phase: visit mirrored targets
        # ============================================================== #
        if self._ra_phase == "visit_targets":
            if not self._ra_mirrored_targets:
                self._ra_phase = "random_walk"
                print(f"[RA r{r} ({px},{py})] no mirrored targets -> random_walk")
                return

            if self._ra_current_target is None:
                target = self._ra_pick_nearest_target(px, py)
                if target is None:
                    self._ra_phase = "random_walk"
                    print(f"[RA r{r} ({px},{py})] pick_nearest=None -> random_walk")
                    return
                self._ra_current_target = target
                self._astar_saved = None
                self._intermediate_goal = None
                print(f"[RA r{r} ({px},{py})] new target={target} (remaining={len(self._ra_mirrored_targets)})")

            tx, ty = self._ra_current_target
            dist_sq = (px - tx) ** 2 + (py - ty) ** 2

            if dist_sq <= 4:
                # Arrived — check for enemy harvester here
                harv = self._ra_check_enemy_harvester_nearby(ct)
                if harv is not None:
                    hx, hy = harv
                    tile, sdir = self._ra_best_sentinel_spot(ct, hx, hy)
                    if tile is not None:
                        self._ra_current_target = tile
                        self._ra_sentinel_dir = sdir
                        self._ra_phase = "attack_harvester"
                        self._astar_saved = None
                        self._intermediate_goal = None
                        return

                # No harvester found here — discard and move on
                if (tx, ty) in self._ra_mirrored_targets:
                    self._ra_mirrored_targets.remove((tx, ty))
                self._ra_current_target = None
                self._astar_saved = None
                self._intermediate_goal = None
                return

            self._debug_goal = (tx, ty)
            nxt = self._astar_harness(px, py, tx, ty,
                                       self.terrain_map, self.entity_map,
                                       w, h, self.temp_entity_map)
            if nxt is False:
                return  # budget exhausted, wait
            if nxt is None:
                # Unreachable — discard and mark forbidden so we never retry
                print(f"[RA r{r} ({px},{py})] visit_targets A*=None target=({tx},{ty}) -> forbid + drop")
                self.forbidden_tiles.add((tx, ty))
                if (tx, ty) in self._ra_mirrored_targets:
                    self._ra_mirrored_targets.remove((tx, ty))
                self._ra_current_target = None
                self._astar_saved = None
                self._intermediate_goal = None
                return

            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
                self._ra_move_count += 1
            return

        # ============================================================== #
        # Phase: attack enemy harvester (path to adjacent tile, place sentinel)
        # ============================================================== #
        if self._ra_phase == "attack_harvester":
            if self._ra_current_target is None:
                self._ra_phase = "visit_targets"
                return

            tx, ty = self._ra_current_target
            self._debug_goal = (tx, ty)
            sentinel_dir = self._ra_sentinel_dir if self._ra_sentinel_dir is not None else DIRECTIONS[0]
            result = self._execute_build(ct, "sentinel", tx, ty, build_dir=sentinel_dir)
            if result is True:
                print(f"[RA r{r} ({px},{py})] sentinel placed @ ({tx},{ty}) dir={sentinel_dir} -> visit_targets")
                self._ra_current_target = None
                self._ra_sentinel_dir = None
                self._ra_phase = "visit_targets"
                self._astar_saved = None
                self._intermediate_goal = None
            elif result is None:
                print(f"[RA r{r} ({px},{py})] attack_harvester build=None target=({tx},{ty}) -> visit_targets")
                self._ra_current_target = None
                self._ra_sentinel_dir = None
                self._ra_phase = "visit_targets"
                self._astar_saved = None
                self._intermediate_goal = None
            # result is False means still working (moving/waiting)
            return

        # ============================================================== #
        # Phase: attack enemy conveyor
        # ============================================================== #
        if self._ra_phase == "attack_conv":
            if self._ra_conv_target is None:
                self._ra_phase = "visit_targets"
                return

            tx, ty = self._ra_conv_target
            enemy_supply_codes = frozenset((
                E_CONVEYOR + ENEMY_OFFSET,
                E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
                E_SPLITTER + ENEMY_OFFSET,
                E_BRIDGE + ENEMY_OFFSET,
            ))

            on_target = (px == tx and py == ty)
            conveyor_here = self.entity_map.get((tx, ty), E_NONE) in enemy_supply_codes

            if not on_target and not self._ra_destroyed:
                if not conveyor_here and ct.is_in_vision(Position(tx, ty)):
                    # Conveyor gone before we got there
                    print(f"[RA r{r} ({px},{py})] conveyor @ ({tx},{ty}) vanished pre-arrival -> visit_targets")
                    self._ra_conv_target = None
                    self._ra_phase = "visit_targets"
                    self._astar_saved = None
                    self._intermediate_goal = None
                    return

                # Path to conveyor
                self._debug_goal = (tx, ty)
                nxt = self._astar_harness(px, py, tx, ty,
                                           self.terrain_map, self.entity_map,
                                           w, h, self.temp_entity_map)
                if nxt is False:
                    return
                if nxt is None:
                    print(f"[RA r{r} ({px},{py})] attack_conv A*=None target=({tx},{ty}) -> visit_targets (NOT forbidden)")
                    self._ra_conv_target = None
                    self._ra_phase = "visit_targets"
                    self._astar_saved = None
                    self._intermediate_goal = None
                    return

                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                road_ti, _ = ct.get_road_cost()
                if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                    self._ra_move_count += 1

                    # Check if we just arrived on the conveyor
                    new_pos = ct.get_position()
                    if new_pos.x == tx and new_pos.y == ty:
                        # Record output direction before destroying
                        tpos = Position(tx, ty)
                        bid = ct.get_tile_building_id(tpos)
                        if bid is not None:
                            try:
                                self._ra_conv_output_dir = ct.get_direction(bid)
                            except Exception:
                                self._ra_conv_output_dir = None
                        else:
                            self._ra_conv_output_dir = None
                return

            if on_target and conveyor_here:
                # Record output direction on first contact
                if self._ra_conv_output_dir is None:
                    tpos = Position(tx, ty)
                    bid = ct.get_tile_building_id(tpos)
                    if bid is not None:
                        try:
                            self._ra_conv_output_dir = ct.get_direction(bid)
                        except Exception:
                            pass
                # Destroy it
                fired = ct.can_fire(pos)
                if fired:
                    ct.fire(pos)
                self._ra_destroyed = True
                print(f"[RA r{r} ({px},{py})] on enemy conveyor @ ({tx},{ty}), fired={fired} out_dir={self._ra_conv_output_dir}")
                return

            if on_target and not conveyor_here and self._ra_destroyed:
                # Destroyed — wait for resources, then step off and place sentinel
                sentinel_ti, _ = ct.get_sentinel_cost()
                ti, _ = ct.get_global_resources()
                if ct.get_action_cooldown() != 0 or ti < sentinel_ti:
                    return  # wait

                self._ra_stepoff_pos = (px, py)
                sentinel_dir = self._ra_pick_sentinel_dir(ct, px, py)
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        sentinel_pos = Position(px, py)
                        if ct.can_build_sentinel(sentinel_pos, sentinel_dir):
                            ct.build_sentinel(sentinel_pos, sentinel_dir)
                            self._ra_conv_target = None
                            self._ra_destroyed = False
                            self._ra_conv_output_dir = None
                            self._ra_stepoff_pos = None
                            self._ra_phase = "visit_targets"
                        else:
                            self._ra_phase = "placing_sentinel"
                        return
                return

            if not on_target and self._ra_destroyed:
                # Destroyed and stepped off already
                self._ra_phase = "placing_sentinel"
                return

            # Conveyor vanished without us destroying it
            self._ra_conv_target = None
            self._ra_destroyed = False
            self._ra_phase = "visit_targets"
            self._astar_saved = None
            self._intermediate_goal = None
            return

        # ============================================================== #
        # Phase: placing sentinel (after step-off)
        # ============================================================== #
        if self._ra_phase == "placing_sentinel":
            if self._ra_stepoff_pos is None:
                self._ra_phase = "visit_targets"
                return

            sx, sy = self._ra_stepoff_pos
            sentinel_dir = self._ra_sentinel_dir if self._ra_sentinel_dir is not None else self._ra_pick_sentinel_dir(ct, sx, sy)
            result = self._execute_build(ct, "sentinel", sx, sy, build_dir=sentinel_dir)
            if result is True:
                print(f"[RA r{r} ({px},{py})] placing_sentinel built @ ({sx},{sy}) dir={sentinel_dir} -> visit_targets")
                self._ra_conv_target = None
                self._ra_destroyed = False
                self._ra_conv_output_dir = None
                self._ra_stepoff_pos = None
                self._ra_current_target = None
                self._ra_sentinel_dir = None
                self._ra_phase = "visit_targets"
                self._astar_saved = None
                self._intermediate_goal = None
            elif result is None:
                print(f"[RA r{r} ({px},{py})] placing_sentinel build=None @ ({sx},{sy}) -> visit_targets")
                self._ra_stepoff_pos = None
                self._ra_current_target = None
                self._ra_phase = "visit_targets"
                self._astar_saved = None
                self._intermediate_goal = None
            return

        # ============================================================== #
        # Phase: random walk
        # ============================================================== #
        if self._ra_phase == "random_walk":
            # Check if new targets appeared (conveyors after threshold)
            move_threshold = 2 * (w + h)
            if self._ra_move_count > move_threshold:
                conv = self._ra_find_enemy_conveyor(ct)
                if conv is not None:
                    self._ra_conv_target = conv
                    self._ra_phase = "attack_conv"
                    self._ra_destroyed = False
                    self._ra_walk_target = None
                    self._astar_saved = None
                    self._intermediate_goal = None
                    return

            # Check for enemy harvesters
            harv = self._ra_check_enemy_harvester_nearby(ct)
            if harv is not None:
                hx, hy = harv
                tile, sdir = self._ra_best_sentinel_spot(ct, hx, hy)
                if tile is not None:
                    self._ra_current_target = tile
                    self._ra_sentinel_dir = sdir
                    self._ra_phase = "attack_harvester"
                    self._ra_walk_target = None
                    self._astar_saved = None
                    self._intermediate_goal = None
                    return

            # Compute a walk target 10 steps in least-explored direction
            if self._ra_walk_target is not None:
                tx, ty = self._ra_walk_target
                if (px - tx) ** 2 + (py - ty) ** 2 < 25:
                    self._ra_walk_target = None

            if self._ra_walk_target is None:
                d = self._least_explored_direction(ct)
                dx, dy = d.delta()
                tx, ty = px, py
                for _ in range(10):
                    nx, ny = tx + dx, ty + dy
                    if nx < 0 or nx >= w or ny < 0 or ny >= h:
                        break
                    tx, ty = nx, ny
                if tx == px and ty == py:
                    return  # nowhere to go
                self._ra_walk_target = (tx, ty)
                self._astar_saved = None
                self._intermediate_goal = None

            tx, ty = self._ra_walk_target
            self._debug_goal = (tx, ty)
            nxt = self._astar_harness(px, py, tx, ty,
                                       self.terrain_map, self.entity_map,
                                       w, h, self.temp_entity_map)
            if nxt is False:
                return  # budget exhausted, wait
            if nxt is None:
                print(f"[RA r{r} ({px},{py})] random_walk A*=None target=({tx},{ty}) -> clear walk_target")
                self._ra_walk_target = None
                return

            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            road_ti, _ = ct.get_road_cost()
            if self._check_ti_reserve(ct, road_ti) and ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
                self._ra_move_count += 1
            return
