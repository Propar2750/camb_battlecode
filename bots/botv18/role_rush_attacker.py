# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — RushAttacker mixin: scouts until enemy core is identified, then attacks.

Role tag: `RU`. Spawned first at match start (see role_core.py's _refresh_spawn_queue).

Phases (self._ru_phase):
    "scouting"  — Reuses ScoutMixin helpers (scan + validate symmetry, travel
                  toward predicted enemy core). Unlike the real scout, it does
                  NOT return to the bulletin to report; it just notes the
                  enemy core position and transitions.
    "walking_to_enemy_core" — A* toward enemy core until dist² ≤ ATTACKER_CORE_ARRIVAL_DIST_SQ.

We pre-run `_scout_scan_for_enemy_core` + `_scout_validate_symmetry` *before*
delegating to `_run_scout` so we catch the "symmetry found" transition before
the scout's own branch runs `_scout_return_and_report` (which would overwrite
the bulletin marker — not our job).
"""

from __future__ import annotations

import random

from cambc import Controller, Direction, EntityType, Position

from constants import (
    ATTACKER_CORE_ARRIVAL_DIST_SQ,
    GOAL_ARRIVAL_DIST_SQ,
    DIRECTIONS, _CARDINAL_DELTAS, _ENEMY_MARKER,
    T_WALL, T_EMPTY, T_ORE_TI, T_ORE_AX,
    E_NONE, E_ROAD, E_MARKER, E_HARVESTER, E_FOUNDRY, E_BUILDER_BOT,
    E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_BRIDGE,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER, E_CORE, E_BARRIER,
    ENEMY_OFFSET, _IMPASSABLE_ENTITIES,
)

_RU_BOT_MAX_HP = 40
_RU_RETREAT_HP_THRESHOLD = 28
_RU_RETREAT_SCAN_R = 5
_HARVESTER_CARDINAL_ALLOWED = frozenset((E_NONE, E_ROAD, E_MARKER, _ENEMY_MARKER))
_FRIENDLY_TURRET_CODES = frozenset((E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER))
_HARVESTER_MAX_FRIENDLY_TURRET_CARDINALS = 1
_RUSH_HARVESTER_SCAN_R2 = 50
_RUSH_TARGET_CODES = frozenset((E_HARVESTER + ENEMY_OFFSET, E_FOUNDRY + ENEMY_OFFSET))

_CONV_SOURCE_CODES = frozenset((
    E_CONVEYOR + ENEMY_OFFSET,
    E_SPLITTER + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_BRIDGE + ENEMY_OFFSET,
))
_FED_TILE_EXCLUDED_CODES = frozenset((
    E_CONVEYOR + ENEMY_OFFSET,
    E_SPLITTER + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_BRIDGE + ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET,
    E_GUNNER + ENEMY_OFFSET,
    E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET,
    E_LAUNCHER + ENEMY_OFFSET,
))
_RUSH_CONV_SCAN_R2 = 50

_STAGING_ALLOWED_ENTITIES = frozenset((
    E_NONE,
    E_ROAD, E_ROAD + ENEMY_OFFSET,
    E_CONVEYOR + ENEMY_OFFSET,
    E_SPLITTER + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_BRIDGE + ENEMY_OFFSET,
))
_STAGING_LAUNCHER_EXCLUSION_DIST_SQ = 2
_STAGING_MAX_DIST_SQ_TO_ENEMY_CORE = 64
_RU_EXPLORE_MAX_DIST_SQ_FROM_CORE = 64
_RU_EXPLORE_STALL_LIMIT = 3

_RU_TIER_RANK = {"fed": 3, "harvester": 2, "staging": 1}
_RU_ETYPE_TO_BUILD = {
    EntityType.SENTINEL: ("sentinel", True),
    EntityType.LAUNCHER: ("launcher", False),
    EntityType.GUNNER:   ("gunner",   True),
}
_STAGING_ALLOWED_TERRAIN = frozenset((T_EMPTY, T_ORE_TI, T_ORE_AX))
_STAGING_BOT_SCAN_R2 = 13
_STAGING_CLOSE_BOT_DIST_SQ = 9
_STAGING_TAG_ORDER = {"none": 0, "far": 1, "close": 2}
_STAGING_CONVEYOR_ENTS = frozenset((
    E_CONVEYOR + ENEMY_OFFSET,
    E_SPLITTER + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_BRIDGE + ENEMY_OFFSET,
))

_RU_FAIL_FORGET_ROUNDS = 100

_RU_FRIENDLY_BLOCK_CODES = frozenset((
    E_CORE, E_BUILDER_BOT, E_HARVESTER, E_FOUNDRY, E_BARRIER,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER, E_MARKER,
))

_RU_ENEMY_TURRETS = frozenset((
    E_GUNNER + ENEMY_OFFSET,
    E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET,
    E_LAUNCHER + ENEMY_OFFSET,
))
_RU_ENEMY_SUPPLY = frozenset((
    E_CONVEYOR + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_SPLITTER + ENEMY_OFFSET,
    E_BRIDGE + ENEMY_OFFSET,
))


class RushAttackerMixin:
    """Rush attacker role — scout-first, then attack (attack phase TODO)."""

    def _find_nearby_attackable_harvesters(self, ct: Controller):
        """Return a distance-sorted (bot→cardinal) list of (cx, cy) empty
        cardinal tiles next to enemy harvesters/foundries within r² ≤ 50.

        A cardinal is *blocked* if off-map, a wall, holds any friendly/enemy
        entity other than road/marker, or has a builder bot on it. Unknown
        tiles (not yet observed) are treated as unblocked. For each harvester
        we pick the cardinal closest to the bot; cardinals are deduped across
        harvesters.
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        terrain_map = self.terrain_map
        entity_map = self.entity_map
        temp_entity_map = self.temp_entity_map

        results = []
        seen = set()
        for (hx, hy), code in entity_map.items():
            if code not in _RUSH_TARGET_CODES:
                continue
            d_h = (hx - px) * (hx - px) + (hy - py) * (hy - py)
            if d_h > _RUSH_HARVESTER_SCAN_R2:
                continue
            friendly_turret_cards = 0
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = hx + ddx, hy + ddy
                if entity_map.get((nx, ny), E_NONE) in _FRIENDLY_TURRET_CODES:
                    friendly_turret_cards += 1
            if friendly_turret_cards > _HARVESTER_MAX_FRIENDLY_TURRET_CARDINALS:
                continue
            best_card = None
            best_d = None
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = hx + ddx, hy + ddy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                if (nx, ny) in terrain_map:
                    if terrain_map[(nx, ny)] == T_WALL:
                        continue
                    if entity_map.get((nx, ny), E_NONE) not in _HARVESTER_CARDINAL_ALLOWED:
                        continue
                    if temp_entity_map.get((nx, ny), E_NONE) == E_BUILDER_BOT:
                        continue
                d_c = (nx - px) * (nx - px) + (ny - py) * (ny - py)
                if best_d is None or d_c < best_d:
                    best_d = d_c
                    best_card = (nx, ny)
            if best_card is None or best_card in seen:
                continue
            seen.add(best_card)
            results.append((best_d, best_card[0], best_card[1]))
        results.sort()
        return [(x, y) for _d, x, y in results]

    def _find_conveyor_fed_targets(self, ct: Controller):
        """Return a distance-sorted list of (x, y) tiles fed by an enemy
        conveyor family (conveyor/splitter/armoured/bridge) where the fed
        tile is NOT an enemy turret, conveyor-family member, or foundry.

        Uses self.conv_forward (maintained in local_map.py) so both friendly
        and enemy conveyor outputs are already resolved — no Controller calls.

        Source must be enemy and within r² ≤ 50 of the bot. Fed tiles inside
        the enemy core's 3×3 footprint are excluded (chain already complete,
        impassable to us).
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        entity_map = self.entity_map
        conv_forward = self.conv_forward

        ec = self.enemy_core_pos
        if ec is not None:
            ecx, ecy = ec
            core_xmin, core_xmax = ecx - 1, ecx + 1
            core_ymin, core_ymax = ecy - 1, ecy + 1

        results = []
        seen = set()
        for (sx, sy), (fx, fy) in conv_forward.items():
            code = entity_map.get((sx, sy), E_NONE)
            if code not in _CONV_SOURCE_CODES:
                continue
            d_src = (sx - px) * (sx - px) + (sy - py) * (sy - py)
            if d_src > _RUSH_CONV_SCAN_R2:
                continue
            if (fx, fy) in seen:
                continue
            if ec is not None and core_xmin <= fx <= core_xmax and core_ymin <= fy <= core_ymax:
                continue
            fed_code = entity_map.get((fx, fy), E_NONE)
            if fed_code in _FED_TILE_EXCLUDED_CODES:
                continue
            seen.add((fx, fy))
            d_fed = (fx - px) * (fx - px) + (fy - py) * (fy - py)
            results.append((d_fed, fx, fy))
        results.sort()
        return [(x, y) for _d, x, y in results]

    def _find_empty_core_staging_tiles(self, ct: Controller):
        """Return a list of (coord, proximity_tag, building_type, dist_from_bot)
        for empty passable tiles within dist² ≤ 13 of the bot.

        A tile qualifies if its terrain is non-wall (T_EMPTY / T_ORE_TI /
        T_ORE_AX) and its entity_map code is E_NONE, E_ROAD (either team), or
        a conveyor-family entity (either team). Tiles currently occupied by
        any builder bot (in temp_entity_map) are excluded.

        proximity_tag is "close" if any visible enemy builder bot is within
        dist² ≤ 9 of the tile, "far" if visible enemy bots exist but none are
        within 9, and "none" if no enemy bots are visible. Sorted so "none"
        then "far" then "close" appear in that order.
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        terrain_map = self.terrain_map
        entity_map = self.entity_map
        temp_entity_map = self.temp_entity_map

        enemy_bot_code = E_BUILDER_BOT + ENEMY_OFFSET
        enemy_bots = [(bx, by) for (bx, by), c in temp_entity_map.items()
                      if c == enemy_bot_code]

        friendly_launchers = [(lx, ly) for (lx, ly), c in entity_map.items()
                              if c == E_LAUNCHER]
        launcher_excl = _STAGING_LAUNCHER_EXCLUSION_DIST_SQ

        enemy_core = self.enemy_core_pos
        core_max_d2 = _STAGING_MAX_DIST_SQ_TO_ENEMY_CORE

        r_bot = _STAGING_BOT_SCAN_R2
        close_r = _STAGING_CLOSE_BOT_DIST_SQ
        span = 3  # dx²+dy² ≤ 13 → |dx|,|dy| ≤ 3
        results = []
        for dx in range(-span, span + 1):
            for dy in range(-span, span + 1):
                d_bot = dx * dx + dy * dy
                if d_bot == 0 or d_bot > r_bot:
                    continue
                tx, ty = px + dx, py + dy
                if (tx, ty) not in terrain_map:
                    continue
                if terrain_map[(tx, ty)] not in _STAGING_ALLOWED_TERRAIN:
                    continue
                ent = entity_map.get((tx, ty), E_NONE)
                if ent not in _STAGING_ALLOWED_ENTITIES:
                    continue
                if (tx, ty) in temp_entity_map:
                    continue
                too_near_launcher = False
                for (lx, ly) in friendly_launchers:
                    if (tx - lx) * (tx - lx) + (ty - ly) * (ty - ly) <= launcher_excl:
                        too_near_launcher = True
                        break
                if too_near_launcher:
                    continue
                if enemy_core is not None:
                    ecx, ecy = enemy_core
                    if (tx - ecx) * (tx - ecx) + (ty - ecy) * (ty - ecy) > core_max_d2:
                        continue
                if not enemy_bots:
                    tag = "none"
                else:
                    tag = "far"
                    for (bx, by) in enemy_bots:
                        if (tx - bx) * (tx - bx) + (ty - by) * (ty - by) <= close_r:
                            tag = "close"
                            break
                results.append(((tx, ty), tag, ent, d_bot))

        # Sort by distance from bot first, then by safety tag. Keeps
        # adjacent tiles preferred over a far "safer" tile, but within the
        # same distance ring we still pick the one with fewer enemy bots
        # nearby.
        results.sort(key=lambda r: (
            _STAGING_TAG_ORDER[r[1]],
            0 if r[2] in _STAGING_CONVEYOR_ENTS else 1,
            r[3],
        ))
        return results

    def _ru_pick_sentinel_dir(self, ct: Controller, sx: int, sy: int) -> Direction:
        """Pick a sentinel facing direction for placement at (sx, sy).

        Priority:
          1. Face the enemy core if that direction is allowed (not the single
             adjacent-harvester blocker, and not the sole ammo-feed dir).
          2. Otherwise score each allowed direction by (turrets, supply, roads,
             bots) visible in the sentinel's attack fan; tiebreak by core
             bearing.

        Exclusions:
          - Adjacent harvester: if there is exactly one adjacent harvester,
            don't shoot along it (it blocks our own fire).
          - Ammo feed: if there is exactly one feeding direction, don't shoot
            back along it (shoot-the-feed self-harm). Multiple feeds leave us
            free to fire along any of them — alternate ammo paths still feed.
        """
        sentinel_pos = Position(sx, sy)
        feed_dirs = self._feed_directions(sx, sy)
        excluded_feeds = feed_dirs if len(feed_dirs) == 1 else set()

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

        # Priority 1: face the enemy core if allowed AND the core is actually
        # inside the sentinel's attack fan for that facing.
        if self.enemy_core_pos is not None:
            ecx, ecy = self.enemy_core_pos
            core_dir = sentinel_pos.direction_to(Position(ecx, ecy))
            if (core_dir != Direction.CENTRE
                    and core_dir != exclude_dir
                    and core_dir not in excluded_feeds):
                fan = ct.get_attackable_tiles_from(sentinel_pos, core_dir,
                                                   EntityType.SENTINEL)
                core_footprint = {(ecx + dx, ecy + dy)
                                  for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
                if any((t.x, t.y) in core_footprint for t in fan):
                    print(f"[RU] pick_sentinel_dir ({sx},{sy}) -> {core_dir} "
                          f"(face core ({ecx},{ecy}), in-fan=True, "
                          f"feeds={feed_dirs}, excl_feeds={excluded_feeds}, "
                          f"excl_harv={exclude_dir})")
                    return core_dir

        best_dir = None
        best_score = (-1, -1, -1, -1)
        candidates = []
        enemy_bot = E_BUILDER_BOT + ENEMY_OFFSET
        enemy_road = E_ROAD + ENEMY_OFFSET
        for d in DIRECTIONS:
            if d == Direction.CENTRE or d == exclude_dir or d in excluded_feeds:
                continue
            tiles = ct.get_attackable_tiles_from(sentinel_pos, d, EntityType.SENTINEL)
            turrets = supply = roads = bots = 0
            for t in tiles:
                ec = self.entity_map.get((t.x, t.y), E_NONE)
                if ec in _RU_ENEMY_TURRETS:
                    turrets += 1
                elif ec in _RU_ENEMY_SUPPLY:
                    supply += 1
                elif ec == enemy_road:
                    roads += 1
                elif ec == enemy_bot:
                    bots += 1
            score = (turrets, supply, roads, bots)
            if score > best_score:
                best_score = score
                best_dir = d
                candidates = [d]
            elif score == best_score:
                candidates.append(d)

        if len(candidates) > 1 and self.enemy_core_pos is not None:
            ecx, ecy = self.enemy_core_pos
            core_dir = sentinel_pos.direction_to(Position(ecx, ecy))
            if (core_dir != Direction.CENTRE
                    and core_dir not in excluded_feeds
                    and core_dir in candidates):
                fan = ct.get_attackable_tiles_from(sentinel_pos, core_dir,
                                                   EntityType.SENTINEL)
                core_footprint = {(ecx + dx, ecy + dy)
                                  for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
                if any((t.x, t.y) in core_footprint for t in fan):
                    best_dir = core_dir

        if best_dir is not None:
            print(f"[RU] pick_sentinel_dir ({sx},{sy}) -> {best_dir} "
                  f"score={best_score} candidates={candidates} "
                  f"feeds={feed_dirs} excl_feeds={excluded_feeds} "
                  f"excl_harv={exclude_dir}")
            return best_dir
        for d in DIRECTIONS:
            if d == Direction.CENTRE or d in excluded_feeds:
                continue
            print(f"[RU] pick_sentinel_dir ({sx},{sy}) -> {d} (fallback)")
            return d
        print(f"[RU] pick_sentinel_dir ({sx},{sy}) -> NORTH (last-resort)")
        return Direction.NORTH

    def _reset_attack_target(self) -> None:
        """Clear per-target attack state. Call before beginning a fresh
        attack cycle (moved to a new target, giving up after a failure,
        etc.) so _execute_attack_on_tile starts from a clean slate."""
        self._ru_atk_target_bid = None
        self._ru_atk_target_hp = None
        self._ru_atk_stalled = False

    def _execute_attack_on_tile(self, ct: Controller, *, reset: bool = False) -> str:
        """Fire on the tile the bot is standing on and track progress across
        rounds. Returns one of:
            "Attack successful" — target destroyed.
            "Attack failed"     — fired but target HP did not drop, or no
                                  target on the tile to begin with.
            "Attack in progress" — fight ongoing (fired or couldn't fire yet).

        Pass reset=True on the first call for a new target (or after the bot
        moved) to re-initialise HP tracking.
        """
        pos = ct.get_position()

        if reset:
            self._reset_attack_target()

        bid = ct.get_tile_building_id(pos)
        if bid is None:
            if self._ru_atk_target_bid is not None:
                # Previously latched target is gone — destroyed.
                self._ru_atk_target_bid = None
                self._ru_atk_target_hp = None
                self._ru_atk_stalled = False
                return "Attack successful"
            return "Attack failed"

        if self._ru_atk_target_bid is None:
            # First visit to a target.
            self._ru_atk_target_bid = bid
            try:
                self._ru_atk_target_hp = ct.get_hp(bid)
            except Exception:
                self._ru_atk_target_bid = None
                self._ru_atk_target_hp = None
                self._ru_atk_stalled = False
                return "Attack successful"
        elif bid != self._ru_atk_target_bid:
            # Old target died and tile already holds a different building.
            self._ru_atk_target_bid = None
            self._ru_atk_target_hp = None
            self._ru_atk_stalled = False
            return "Attack successful"

        if self._ru_atk_stalled:
            return "Attack failed"

        fired = False
        if ct.can_fire(pos):
            ct.fire(pos)
            fired = True

        try:
            new_hp = ct.get_hp(bid)
        except Exception:
            # Shot destroyed the target this tick — id no longer valid.
            new_hp = None
        if new_hp is None or new_hp <= 0:
            self._ru_atk_target_bid = None
            self._ru_atk_target_hp = None
            self._ru_atk_stalled = False
            return "Attack successful"
        if fired and self._ru_atk_target_hp is not None and new_hp >= self._ru_atk_target_hp:
            self._ru_atk_stalled = True
            return "Attack failed"
        self._ru_atk_target_hp = new_hp
        return "Attack in progress"

    def _reset_build_target(self) -> None:
        """Clear per-target build state. Call before starting a fresh build
        attempt (new target tile, or after abandoning)."""
        self._ru_bld_target = None
        self._ru_bld_dir = None
        self._ru_bld_stalled = False
        self._ru_bld_fail_count = 0
        self._ru_bld_attacking = False

    def _execute_build_on_tile(self, ct: Controller, etype: EntityType,
                               *, reset: bool = False) -> str:
        """Build an entity of type `etype` on the tile the bot is standing on
        at first call, and track progress across rounds. Returns one of:
            "Attack successful" — friendly entity of `etype` occupies target.
            "Attack failed"     — cannot build (stalled, blocked, or etype
                                  unsupported).
            "Attack in progress" — stepping off, waiting for cooldown/Ti, or
                                  build command just issued this round.

        Supported `etype`: EntityType.SENTINEL, EntityType.LAUNCHER,
        EntityType.GUNNER. Pass reset=True on the first call for a new target
        (or when switching etype on the same tile) to re-initialise tracking.

        If the target tile is occupied by an enemy walkable structure, this
        helper delegates to _execute_attack_on_tile to destroy it first, then
        proceeds to the step-off/build sequence. Because attack state is
        shared with _execute_attack_on_tile (_ru_atk_*), callers must not
        interleave their own _execute_attack_on_tile calls on a different
        target while a build is live.
        """
        if etype == EntityType.SENTINEL:
            cost_fn = ct.get_sentinel_cost
            def can_build(p): return ct.can_build_sentinel(p, self._ru_bld_dir)
            def do_build(p): return ct.build_sentinel(p, self._ru_bld_dir)
            success_code = E_SENTINEL
            needs_dir = True
        elif etype == EntityType.LAUNCHER:
            cost_fn = ct.get_launcher_cost
            def can_build(p): return ct.can_build_launcher(p)
            def do_build(p): return ct.build_launcher(p)
            success_code = E_LAUNCHER
            needs_dir = False
        elif etype == EntityType.GUNNER:
            cost_fn = ct.get_gunner_cost
            def can_build(p): return ct.can_build_gunner(p, self._ru_bld_dir)
            def do_build(p): return ct.build_gunner(p, self._ru_bld_dir)
            success_code = E_GUNNER
            needs_dir = True
        else:
            self._ru_bld_stalled = True
            return "Attack failed"

        pos = ct.get_position()
        r = ct.get_current_round()

        if reset:
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] reset etype={etype}")
            self._reset_build_target()


        if self._ru_bld_target is None:
            self._ru_bld_target = (pos.x, pos.y)
            if needs_dir:
                self._ru_bld_dir = self._ru_pick_sentinel_dir(ct, pos.x, pos.y)
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] latch target=({pos.x},{pos.y}) "
                  f"dir={self._ru_bld_dir}")
        tx, ty = self._ru_bld_target

        ent = self.entity_map.get((tx, ty), E_NONE)
        if ent == success_code:
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] success ent={ent}=success_code at ({tx},{ty})")
            self._reset_build_target()
            return "Attack successful"

        if self._ru_bld_stalled:
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] stalled (latched)")
            return "Attack failed"

        target_pos = self._ru_target_pos if self._ru_target_pos is not None else Position(tx, ty)
        pos_on_target = (pos.x == tx and pos.y == ty)
        bid = ct.get_tile_building_id(target_pos) if pos_on_target else None

        # Attack-first: if we're standing on the target and it holds an enemy
        # structure, destroy it before trying to step off and build.
        if pos_on_target and ent >= ENEMY_OFFSET and bid is not None:
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] attack-first ent={ent} bid={bid}")
            atk = self._execute_attack_on_tile(ct, reset=not self._ru_bld_attacking)
            self._ru_bld_attacking = True
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] attack-first result={atk}")
            if atk == "Attack successful":
                self._ru_bld_attacking = False
                return "Attack in progress"
            if atk == "Attack failed":
                self._ru_bld_stalled = True
                return "Attack failed"
            return "Attack in progress"

        # Friendly occupant of the target: destroy it (destroy() uses no
        # action cooldown) and fall through to step-off + build this turn.
        # Gate on Ti reserve *before* destroying so we don't leave the tile
        # empty when we can't actually afford the build afterwards.
        if pos_on_target and ent != E_NONE and ent < ENEMY_OFFSET and bid is not None:
            ti_cost, _ = cost_fn()
            ti_have, _ax = ct.get_global_resources()
            reserve_ok = self._check_ti_reserve(ct, ti_cost, discount=0.5)
            if not reserve_ok:
                print(f"[RU-BLD r{r} ({pos.x},{pos.y})] destroy-friendly wait: "
                      f"ti={ti_have} need={ti_cost} reserve_ok=False ent={ent}")
                return "Attack in progress"
            if not ct.can_destroy(target_pos):
                print(f"[RU-BLD r{r} ({pos.x},{pos.y})] can_destroy=False ent={ent} "
                      f"at ({tx},{ty}) — stall")
                self._ru_bld_stalled = True
                return "Attack failed"
            ct.destroy(target_pos)
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] destroyed friendly ent={ent} "
                  f"at ({tx},{ty}) ti_before={ti_have}")
            # Local cache must reflect destruction so the rest of this tick
            # treats the tile as empty.
            self.entity_map[(tx, ty)] = E_NONE
            ent = E_NONE
            bid = None
            # Fall through to the cost/cooldown gate + step-off branch.

        if ent not in _STAGING_ALLOWED_ENTITIES:
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] stall: ent={ent} not in staging-allowed "
                  f"at ({tx},{ty})")
            self._ru_bld_stalled = True
            return "Attack failed"

        ti_cost, _ = cost_fn()
        ti, _ax = ct.get_global_resources()
        cd = ct.get_action_cooldown()
        if cd != 0 or not self._check_ti_reserve(ct, ti_cost, discount=0.5):
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] wait cost: ti={ti} need={ti_cost} "
                  f"cd={cd} reserve_ok={self._check_ti_reserve(ct, ti_cost, discount=0.5)}")
            return "Attack in progress"

        if pos_on_target:
            # Step off + try to build on the same turn. Ent here is E_NONE
            # (friendly/enemy occupants were already handled above).
            for d in DIRECTIONS:
                if d == Direction.CENTRE:
                    continue
                if ct.can_move(d):
                    ct.move(d)
                    new_pos = ct.get_position()
                    cb = can_build(target_pos)
                    print(f"[RU-BLD r{r} ({pos.x},{pos.y})] step_off dir={d} -> "
                          f"({new_pos.x},{new_pos.y}) can_build={cb} "
                          f"ti={ti} cost={ti_cost} dir_arg={self._ru_bld_dir}")
                    if cb:
                        do_build(target_pos)
                        self.entity_map[(tx, ty)] = success_code
                        print(f"[RU-BLD r{r} ({new_pos.x},{new_pos.y})] built etype={etype} "
                              f"at ({tx},{ty}) success_code={success_code} -> Attack successful")
                        self._reset_build_target()
                        return "Attack successful"
                    return "Attack in progress"
            self._ru_bld_fail_count += 1
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] step_off blocked, "
                  f"fail_count={self._ru_bld_fail_count}")
            if self._ru_bld_fail_count >= 2:
                self._ru_bld_stalled = True
                return "Attack failed"
            return "Attack in progress"

        cb = can_build(target_pos)
        if cb:
            do_build(target_pos)
            print(f"[RU-BLD r{r} ({pos.x},{pos.y})] built etype={etype} at ({tx},{ty})")
            self._ru_bld_fail_count = 0
            return "Attack in progress"

        self._ru_bld_fail_count += 1
        print(f"[RU-BLD r{r} ({pos.x},{pos.y})] can_build=False at ({tx},{ty}) "
              f"ent={ent} dir={self._ru_bld_dir} fail_count={self._ru_bld_fail_count}")
        if self._ru_bld_fail_count >= 2:
            self._ru_bld_stalled = True
            return "Attack failed"
        return "Attack in progress"

    def _ru_is_blacklisted(self, xy, cur_round: int) -> bool:
        """Return True if (x, y) should be skipped as a target. Reasons:
        - Tile holds a friendly non-walkable building (we'd attack ourselves).
        - Tile is in goal history with a live success / unexpired failure.
        Failed entries past _RU_FAIL_FORGET_ROUNDS are forgotten so we can
        retry them."""
        ent = self.entity_map.get(xy, E_NONE)
        if ent in _RU_FRIENDLY_BLOCK_CODES:
            print(f"[RU r{cur_round}] blacklist {xy}: friendly_block ent={ent}")
            return True
        if xy in self._ru_unreachable:
            print(f"[RU r{cur_round}] blacklist {xy}: unreachable")
            return True
        entry = self._ru_goal_history.get(xy)
        if entry is None:
            return False
        result, rnd = entry
        if result == "success":
            print(f"[RU r{cur_round}] blacklist {xy}: already success")
            return True
        if result == "failed" and rnd is not None and cur_round - rnd > _RU_FAIL_FORGET_ROUNDS:
            del self._ru_goal_history[xy]
            print(f"[RU r{cur_round}] blacklist {xy}: failed {cur_round - rnd}r ago, forget")
            return False
        print(f"[RU r{cur_round}] blacklist {xy}: history={result}@r{rnd}")
        return True

    def _ru_pick_best_target(self, ct: Controller):
        """Run all three scans, filter out targets in self._ru_goal_history
        (with failed entries expiring after _RU_FAIL_FORGET_ROUNDS rounds),
        and return (x, y, tier) for the highest-priority candidate.
        Priority: harvester > fed > staging. Returns (None, None, None) if
        nothing qualifies.

        If self._ru_last_goal_result == "failed", candidates are re-sorted
        to prefer the one farthest from self._ru_last_goal.
        """
        cur_round = ct.get_current_round()
        danger = self.dangerous_tiles
        harv = [xy for xy in self._find_nearby_attackable_harvesters(ct)
                if not self._ru_is_blacklisted(xy, cur_round)
                and xy not in danger]
        fed = [xy for xy in self._find_conveyor_fed_targets(ct)
               if not self._ru_is_blacklisted(xy, cur_round)
               and xy not in danger]
        stage = [row for row in self._find_empty_core_staging_tiles(ct)
                 if not self._ru_is_blacklisted(row[0], cur_round)
                 and row[0] not in danger]

        reroute = (self._ru_last_goal_result == "failed"
                   and self._ru_last_goal is not None)
        if reroute:
            lx, ly = self._ru_last_goal

            def d2(xy):
                x, y = xy
                return (x - lx) * (x - lx) + (y - ly) * (y - ly)
            harv.sort(key=d2, reverse=True)
            fed.sort(key=d2, reverse=True)
            stage.sort(key=lambda r: (
                -d2(r[0]),
                _STAGING_TAG_ORDER[r[1]],
                0 if r[2] in _STAGING_CONVEYOR_ENTS else 1,
                r[3],
            ))

        pos = ct.get_position()
        stage_xy = [row[0] for row in stage[:3]]
        print(f"[RU r{cur_round} ({pos.x},{pos.y})] pick_best: "
              f"fed={len(fed)} top={fed[:3]} harv={len(harv)} top={harv[:3]} "
              f"stage={len(stage)} top={stage_xy} reroute={reroute}")
        if fed:
            x, y = fed[0]
            print(f"[RU r{cur_round} ({pos.x},{pos.y})] pick_best -> fed ({x},{y})")
            return x, y, "fed"
        if harv:
            x, y = harv[0]
            print(f"[RU r{cur_round} ({pos.x},{pos.y})] pick_best -> harvester ({x},{y})")
            return x, y, "harvester"
        if stage:
            (x, y), _tag, _ent, _d = stage[0]
            print(f"[RU r{cur_round} ({pos.x},{pos.y})] pick_best -> staging ({x},{y}) "
                  f"tag={_tag} ent={_ent} d_bot={_d}")
            return x, y, "staging"
        print(f"[RU r{cur_round} ({pos.x},{pos.y})] pick_best -> NONE")
        return None, None, None

    def _ru_mark_goal_result(self, ct: Controller, x: int, y: int, result: str) -> None:
        """Record the outcome of a target pick. result ∈ {"success", "failed"}.
        Failed entries store the round so they can expire later."""
        if result == "success":
            self._ru_goal_history[(x, y)] = ("success", None)
        else:
            self._ru_goal_history[(x, y)] = ("failed", ct.get_current_round())
        self._ru_last_goal = (x, y)
        self._ru_last_goal_result = result

    def _ru_etype_for(self, tier: str, gx: int, gy: int) -> EntityType:
        """Map (tier, goal-tile content) to the build entity type.
        harvester -> SENTINEL.
        fed -> GUNNER if an enemy bot or enemy core is within dist²≤9 of
               the goal, otherwise SENTINEL.
        staging empty/ore/road -> LAUNCHER, staging conveyor-family -> GUNNER.
        """
        if tier == "harvester" or tier == "fed":
            enemy_bot_code = E_BUILDER_BOT + ENEMY_OFFSET
            for (bx, by), c in self.temp_entity_map.items():
                if c != enemy_bot_code:
                    continue
                if (bx - gx) ** 2 + (by - gy) ** 2 <= 9:
                    print(f"[RU] etype_for {tier} ({gx},{gy}) -> GUNNER "
                          f"(enemy bot at ({bx},{by}) dist²={(bx-gx)**2+(by-gy)**2})")
                    return EntityType.GUNNER
            if self.enemy_core_pos is not None:
                ecx, ecy = self.enemy_core_pos
                d2_core = (ecx - gx) ** 2 + (ecy - gy) ** 2
                if d2_core <= 9:
                    print(f"[RU] etype_for {tier} ({gx},{gy}) -> GUNNER "
                          f"(enemy core at ({ecx},{ecy}) dist²={d2_core})")
                    return EntityType.GUNNER
            print(f"[RU] etype_for {tier} ({gx},{gy}) -> SENTINEL (no enemy bot/core ≤9)")
            return EntityType.SENTINEL
        ent = self.entity_map.get((gx, gy), E_NONE)
        if ent in (E_CONVEYOR, E_CONVEYOR + ENEMY_OFFSET,
                   E_SPLITTER, E_SPLITTER + ENEMY_OFFSET,
                   E_ARMOURED_CONVEYOR, E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
                   E_BRIDGE, E_BRIDGE + ENEMY_OFFSET):
            return EntityType.GUNNER
        return EntityType.LAUNCHER

    def _ru_clear_current_goal(self) -> None:
        """Drop the currently-latched goal and reset per-target build/attack state
        so the next tick starts clean."""
        print(f"[RU-CLR] clearing goal={self._ru_current_goal} tier={self._ru_current_tier} "
              f"etype={self._ru_current_etype} build_started={self._ru_build_started} "
              f"bld_target={self._ru_bld_target} bld_stalled={self._ru_bld_stalled}")
        self._ru_current_goal = None
        self._ru_current_tier = None
        self._ru_current_etype = None
        self._ru_build_started = False
        self._ru_target_pos = None
        self._reset_build_target()
        self._reset_attack_target()

    def _ru_explore_leash_sq(self, ct: Controller) -> int:
        """Max dist² from enemy core for an exploration goal. (W²+H²)/3."""
        w = ct.get_map_width()
        h = ct.get_map_height()
        return (w * w + h * h) // 3

    def _ru_pick_explore_goal(self, ct: Controller) -> None:
        """Pick the next exploration waypoint along self.init_dir, leashed to
        (W²+H²)/3 dist² around enemy_core_pos. Writes self._ru_explore_goal."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        leash_sq = self._ru_explore_leash_sq(ct)
        ecx, ecy = self.enemy_core_pos

        def walk(dx, dy):
            gx, gy = pos.x, pos.y
            n = 0
            all_explored = True
            while n < 10:
                nx, ny = gx + dx, gy + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    break
                if (nx - ecx) ** 2 + (ny - ecy) ** 2 > leash_sq:
                    break
                gx, gy = nx, ny
                if (gx, gy) not in self.terrain_map:
                    all_explored = False
                n += 1
            return gx, gy, n, all_explored

        dx, dy = self.init_dir if self.init_dir != (0, 0) else (1, 0)
        gx, gy, n, all_explored = walk(dx, dy)
        if n == 0 or all_explored:
            self.init_dir = self._least_explored_dir(ct)
            dx, dy = self.init_dir
            gx, gy, n, _ = walk(dx, dy)

        if n == 0:
            gx, gy = ecx, ecy

        self._ru_explore_goal = (gx, gy)

    def _ru_explore_no_target(self, ct: Controller) -> None:
        """Exploration fallback when _ru_pick_best_target finds nothing.
        Extends init_dir harvester-style, leashed around the enemy core."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()

        # Too-far gate: if we've drifted well away from enemy core, head back.
        if self.enemy_core_pos is not None:
            ecx0, ecy0 = self.enemy_core_pos
            d2_core = (px - ecx0) ** 2 + (py - ecy0) ** 2
            if d2_core > _RU_EXPLORE_MAX_DIST_SQ_FROM_CORE:
                print(f"[RU r{r} ({px},{py})] explore too_far dist²={d2_core} "
                      f"> {_RU_EXPLORE_MAX_DIST_SQ_FROM_CORE} -> walk_to_core")
                self._ru_explore_goal = None
                self._ru_explore_stall_count = 0
                self._ru_explore_last_pos = (px, py)
                self._debug_goal = (ecx0, ecy0)
                self.walk_toward(ct, ecx0, ecy0, target_is_e_core=True)
                return

        # Stall detector: if we haven't moved for K ticks in explore, drop goal.
        if self._ru_explore_last_pos == (px, py):
            self._ru_explore_stall_count += 1
        else:
            self._ru_explore_stall_count = 0
        self._ru_explore_last_pos = (px, py)

        if self._ru_explore_stall_count >= _RU_EXPLORE_STALL_LIMIT:
            print(f"[RU r{r} ({px},{py})] explore stalled "
                  f"{self._ru_explore_stall_count} ticks -> "
                  f"drop goal, rotate init_dir")
            self._ru_explore_goal = None
            self._ru_explore_stall_count = 0
            self.init_dir = self._least_explored_dir(ct)

        leash_sq = self._ru_explore_leash_sq(ct)
        ecx, ecy = self.enemy_core_pos

        need_new = False
        if self._ru_explore_goal is None:
            need_new = True
        else:
            gx, gy = self._ru_explore_goal
            dist_sq = (px - gx) ** 2 + (py - gy) ** 2
            if dist_sq <= GOAL_ARRIVAL_DIST_SQ:
                need_new = True
            elif (gx - ecx) ** 2 + (gy - ecy) ** 2 > leash_sq:
                need_new = True

        if need_new:
            if self._at_map_edge(ct):
                self.init_dir = self._least_explored_dir(ct)
            self._ru_pick_explore_goal(ct)
            gx, gy = self._ru_explore_goal
            print(f"[RU r{r} ({px},{py})] explore_no_target new_goal=({gx},{gy}) "
                  f"init_dir={self.init_dir} leash²={leash_sq}")

        gx, gy = self._ru_explore_goal
        self._debug_goal = (gx, gy)

        if (px, py) == (gx, gy):
            self.init_dir = self._least_explored_dir(ct)
            self._ru_explore_goal = None
            return

        self.walk_toward(ct, gx, gy, strict_goal=False, reserve_discount=0.5)

    def _ru_check_under_attack(self, ct: Controller) -> bool:
        """Global HP-drop detection. Returns True iff HP dropped since last
        tick. Always updates self._ru_last_hp. Safe to call every tick in
        every phase."""
        my_hp = ct.get_hp()
        prev = self._ru_last_hp
        self._ru_last_hp = my_hp
        if prev is not None and my_hp < prev:
            pos = ct.get_position()
            r = ct.get_current_round()
            print(f"[RU r{r} ({pos.x},{pos.y})] under_attack detected "
                  f"hp {prev}->{my_hp}")
            return True
        return False

    def _ru_pick_retreat_tile(self, ct: Controller):
        """Scan a _RU_RETREAT_SCAN_R-radius square around the bot and pick
        the closest passable tile that is NOT in self.dangerous_tiles. Falls
        back to the bot's own position if nothing qualifies."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        terrain = self.terrain_map
        entity_map = self.entity_map
        temp_entity_map = self.temp_entity_map
        danger = self.dangerous_tiles
        best = None
        best_d = None
        R = _RU_RETREAT_SCAN_R
        for dx in range(-R, R + 1):
            for dy in range(-R, R + 1):
                if dx == 0 and dy == 0:
                    continue
                tx, ty = px + dx, py + dy
                if tx < 0 or tx >= map_w or ty < 0 or ty >= map_h:
                    continue
                t = terrain.get((tx, ty))
                if t is None or t == T_WALL:
                    continue
                if entity_map.get((tx, ty), E_NONE) in _IMPASSABLE_ENTITIES:
                    continue
                if temp_entity_map.get((tx, ty), E_NONE) == E_BUILDER_BOT:
                    continue
                if (tx, ty) in danger:
                    continue
                d = dx * dx + dy * dy
                if best_d is None or d < best_d:
                    best_d = d
                    best = (tx, ty)
        if best is not None:
            return best

        # No visible turret coverage around us — dangerous_tiles didn't flag
        # anything. Pick a random passable neighbour to move *somewhere*
        # instead of sitting still.
        neighbours = []
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1),
                       (-1, -1), (-1, 1), (1, -1), (1, 1)):
            tx, ty = px + dx, py + dy
            if tx < 0 or tx >= map_w or ty < 0 or ty >= map_h:
                continue
            t = terrain.get((tx, ty))
            if t is None or t == T_WALL:
                continue
            if entity_map.get((tx, ty), E_NONE) in _IMPASSABLE_ENTITIES:
                continue
            if temp_entity_map.get((tx, ty), E_NONE) == E_BUILDER_BOT:
                continue
            neighbours.append((tx, ty))
        if neighbours:
            return random.choice(neighbours)
        return (px, py)

    def _ru_under_attack_response(self, ct: Controller) -> None:
        """Retreat+heal tick. Heals self and steps one tile toward the
        nearest non-dangerous tile. Caller is expected to return after
        this."""
        pos = ct.get_position()
        r = ct.get_current_round()

        if (self._ru_retreat_goal is None
                or self._ru_retreat_goal == (pos.x, pos.y)
                or self._ru_retreat_goal in self.dangerous_tiles):
            self._ru_retreat_goal = self._ru_pick_retreat_tile(ct)
            print(f"[RU r{r} ({pos.x},{pos.y})] retreat new_goal={self._ru_retreat_goal}")

        gx, gy = self._ru_retreat_goal
        self._debug_goal = (gx, gy)

        if ct.can_heal(pos):
            ct.heal(pos)

        if (pos.x, pos.y) != (gx, gy):
            self.walk_toward(ct, gx, gy, strict_goal=False, reserve_discount=0.5)

    def _run_rush_attacker(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()

        if not getattr(self, "_ru_logged_init", False):
            print(f"[RU r{r} ({px},{py})] rush attacker spawned, phase={self._ru_phase}")
            self._ru_logged_init = True

        my_hp = ct.get_hp()
        print(f"[RU r{r} ({px},{py})] tick phase={self._ru_phase} hp={my_hp} "
              f"retreating={self._ru_retreating} goal={self._ru_current_goal} "
              f"tier={self._ru_current_tier} etype={self._ru_current_etype} "
              f"build_started={self._ru_build_started} "
              f"bld_target={self._ru_bld_target} enemy_core={self.enemy_core_pos}")
        self._ru_check_under_attack(ct)

        if self._ru_retreating:
            if my_hp >= _RU_BOT_MAX_HP:
                self._ru_retreating = False
                self._ru_retreat_goal = None
                print(f"[RU r{r} ({px},{py})] retreat->resume hp={my_hp}")
            else:
                self._ru_under_attack_response(ct)
                return
        elif my_hp < _RU_RETREAT_HP_THRESHOLD:
            if self._ru_current_goal is not None:
                gx, gy = self._ru_current_goal
                self._ru_mark_goal_result(ct, gx, gy, "failed")
                self._ru_clear_current_goal()
            self._reset_build_target()
            self._ru_retreating = True
            self._ru_retreat_goal = None
            print(f"[RU r{r} ({px},{py})] retreat enter hp={my_hp} "
                  f"threshold={_RU_RETREAT_HP_THRESHOLD}")
            self._ru_under_attack_response(ct)
            return

        if self._ru_phase == "scouting":
            # Seed predicted enemy core on first run.
            if self._scout_enemy_core is None:
                self._scout_compute_enemy_core(ct)

            # Scan + validate ourselves so we intercept the symmetry-found
            # transition before _run_scout can enter its return-and-report branch.
            if self._scout_found_symmetry is None:
                self._scout_scan_for_enemy_core(ct)
            if self._scout_found_symmetry is None:
                self._scout_validate_symmetry(ct)

            if self._scout_found_symmetry is not None:
                self._ru_phase = "walking_to_enemy_core"
                self.known_symmetry = self._scout_found_symmetry
                self._ensure_enemy_core(ct)
                ecx, ecy = self.enemy_core_pos if self.enemy_core_pos is not None else (None, None)
                print(f"[RU r{r} ({px},{py})] phase=scouting->attacking "
                      f"sym={self._scout_found_symmetry} enemy_core=({ecx},{ecy})")
                return

            print(f"[RU r{r} ({px},{py})] phase=scouting sym_assumed={self._scout_assumed_sym} "
                  f"remaining={self._scout_sym_attempts} predicted_core={self._scout_enemy_core}")
            # Still scouting — delegate movement/goal logic to the scout mixin.
            self._run_scout(ct)
            return

        if self._ru_phase == "walking_to_enemy_core":
            # Travel toward enemy core using A* (target_is_e_core=True makes the
            # harness pick a staging tile in dist²∈(2,25] around enemy_core_pos).
            # Stop once within ATTACKER_CORE_ARRIVAL_DIST_SQ (16).
            if self.enemy_core_pos is None:
                print(f"[RU r{r} ({px},{py})] phase=walking_to_enemy_core no_enemy_core")
                return
            ecx, ecy = self.enemy_core_pos
            dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
            if dist_sq <= ATTACKER_CORE_ARRIVAL_DIST_SQ:
                print(f"[RU r{r} ({px},{py})] phase=walking_to_enemy_core->attacking "
                      f"enemy_core=({ecx},{ecy}) dist²={dist_sq}")
                self._ru_phase = "attacking"
                # fall through to attacking phase this same round
            else:
                print(f"[RU r{r} ({px},{py})] phase=walking_to_enemy_core travel "
                      f"enemy_core=({ecx},{ecy}) dist²={dist_sq}")
                self._debug_goal = (ecx, ecy)
                self.walk_toward(ct, ecx, ecy, target_is_e_core=True)
                return

        if self._ru_phase == "attacking":
            # Re-scan every tick; swap if strictly higher tier (and not
            # already committed to an in-flight build).
            new_gx, new_gy, new_tier = self._ru_pick_best_target(ct)
            commit = (self._ru_build_started
                      and self._ru_bld_target is not None)
            cur_tier = self._ru_current_tier
            cur_rank = _RU_TIER_RANK[cur_tier] if cur_tier else 0
            if new_gx is not None and not commit and (
                    self._ru_current_goal is None
                    or _RU_TIER_RANK[new_tier] > cur_rank):
                if self._ru_current_goal is not None:
                    print(f"[RU r{r} ({px},{py})] upgrade goal "
                          f"{self._ru_current_goal} tier={self._ru_current_tier} "
                          f"-> ({new_gx},{new_gy}) tier={new_tier}")
                    self._ru_clear_current_goal()
                self._ru_current_goal = (new_gx, new_gy)
                self._ru_current_tier = new_tier
                self._ru_current_etype = self._ru_etype_for(new_tier, new_gx, new_gy)
                self._ru_target_pos = Position(new_gx, new_gy)
                self._ru_build_started = False
                print(f"[RU r{r} ({px},{py})] new goal=({new_gx},{new_gy}) "
                      f"tier={new_tier} etype={self._ru_current_etype}")

            if self._ru_current_goal is None:
                self._ru_explore_no_target(ct)
                return

            gx, gy = self._ru_current_goal
            assert gx is not None and gy is not None
            self._debug_goal = (gx, gy)
            etype = self._ru_current_etype
            btype, needs_dir = _RU_ETYPE_TO_BUILD[etype]
            bld_dir = self._ru_pick_sentinel_dir(ct, gx, gy) if needs_dir else None

            result = self._execute_build(ct, btype, gx, gy, build_dir=bld_dir,
                                         is_defender=False)
            self._ru_build_started = True
            if result is True:
                print(f"[RU r{r} ({px},{py})] built {btype} at ({gx},{gy}) "
                      f"tier={self._ru_current_tier}")
                self._ru_mark_goal_result(ct, gx, gy, "success")
                self._ru_clear_current_goal()
                return
            if result is None:
                print(f"[RU r{r} ({px},{py})] build unreachable ({gx},{gy}) "
                      f"tier={self._ru_current_tier}")
                self._ru_unreachable.add((gx, gy))
                self._ru_mark_goal_result(ct, gx, gy, "failed")
                self._ru_clear_current_goal()
                return
            # False: still working. If we're adjacent to an empty goal and
            # couldn't build this tick, step onto the tile to block the
            # enemy from claiming it (move cooldown is independent of
            # action cooldown).
            dist_sq = (px - gx) ** 2 + (py - gy) ** 2
            goal_ent = self.entity_map.get((gx, gy), E_NONE)
            ti_have, ax_have = ct.get_global_resources()
            print(f"[RU r{r} ({px},{py})] build_working goal=({gx},{gy}) "
                  f"dist²={dist_sq} goal_ent={goal_ent} btype={btype} "
                  f"bld_dir={bld_dir} ti={ti_have} ax={ax_have} "
                  f"action_cd={ct.get_action_cooldown()} move_cd={ct.get_move_cooldown()}")
            if 0 < dist_sq <= 2:
                if goal_ent in (E_NONE, E_ROAD):
                    move_dir = pos.direction_to(Position(gx, gy))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                        print(f"[RU r{r} ({px},{py})] block: stepped onto "
                              f"({gx},{gy}) while waiting to build")
                    else:
                        print(f"[RU r{r} ({px},{py})] block: can_move({move_dir})=False "
                              f"for ({gx},{gy})")
                else:
                    print(f"[RU r{r} ({px},{py})] block: skip, goal_ent={goal_ent} "
                          f"not empty at ({gx},{gy})")
            return
