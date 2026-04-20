# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Core mixin: bot spawn scheduling, bulletin marker, defense triggers.

The core is stationary and acts as the team's command center. It:
  1. Chooses which role to spawn next based on current resources, round number,
     visible enemies, and scout-reported symmetry.
  2. Writes the role + symmetry into the bulletin-tile marker RIGHT BEFORE
     spawning so the newborn bot can read it on its first run().
  3. Skips the next 1-2 rounds after each spawn (self._wait_turns) so the bot
     has time to see the marker before the core overwrites it for the next spawn.
  4. Detects nearby enemies and schedules emergency defenders / offensive
     defenders / marker guard on demand.
  5. Detects raw axionite carried on friendly conveyors and queues a foundry
     builder once.
  6. Enforces the post-round-50 titanium reserve (2× builder-bot + sentinel
     cost) for non-defense spawns.

Dispatch entry point:
    CoreMixin._run_core(ct) — called from main.run() once per round for the core.
    One-time init:
    CoreMixin._init_core(ct) — computes bulletin_tile and the initial spawn
        direction order for the first 3 harvesters (opp of bulletin, then 135°
        CW/CCW).

Spawn order policy (_refresh_spawn_queue):
    Priority top-to-bottom each round (rebuilt from scratch every call):
      1. Initial harvesters (unconditional, INITIAL_HARVESTERS=3).
      2. Ore blocker (if MAX_ORE_BLOCKERS>0, after INITIAL_HARVESTERS).
      3. Ax conveyor builder (Ti-gated only — spawns as soon as Ti threshold met).
      4. Offensive defense + marker guard + defenders (when enemy detected).
      5. Scout (once symmetry still unknown, Ti+round thresholds met).
      6. Additional harvesters (MAX_HARVESTERS=5 total).
      7. Ax harvester (MAX_HARVESTERS_AX).
      8. Foundry builder (only if _raw_ax_detected).
      9. Attack squad (ambush → support → outer → leader, requires known symmetry).
     10. Random attacker (cooldown-gated).

State on self:
    core_pos, bulletin_tile, my_team, spawn_order, spawn_queue, num_spawned,
    num_*_spawned (per-role counters), _wait_turns (skip rounds after spawn),
    _known_symmetry (core-local copy; bots use self.known_symmetry),
    _bulletin_has_symmetry (True once a scout has reported),
    _last_marker_value (for guard-triggered marker restoration),
    _raw_ax_detected, _marker_guard_spawned, _detected_enemy_pos,
    _last_random_attack_round.

Key helpers:
    _detect_nearby_enemy(ct)   — scan units for closest enemy pos (for defender
                                 spawn direction and _detected_enemy_pos).
    _count_nearby_threats(ct)  — enemy units + enemy turrets visible to core.
    _pick_spawn_direction(ct)  — cycles through spawn_order (opp/135CW/135CCW)
                                 then falls back to any available direction.
    _pick_spawn_toward(ct,pos) — for directed spawns (defender toward enemy,
                                 guard toward bulletin).
    _detect_raw_axionite(ct)   — scan friendly conveyors for RAW_AXIONITE stack;
                                 sets self._raw_ax_detected once.

Interactions:
    - Writes bulletin marker via ct.place_marker; decoded by BulletinMixin
      in each bot's _init_bot.
    - Sets self._known_symmetry from scout report on the bulletin (role=0,
      symmetry bits set).
"""

from __future__ import annotations

import sys

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position, ResourceType

_CP_CONV_ETYPES = (EntityType.CONVEYOR, EntityType.SPLITTER,
                   EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE)

from constants import (
    DIRECTIONS,
    ROLE_HARVESTER, ROLE_ATTACKER, ROLE_DEFENDER, ROLE_SCOUT,
    ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER, ROLE_MARKER_GUARD,
    ROLE_OFFENSIVE_DEFENSE, ROLE_RANDOM_ATTACK,
    ROLE_ATTACK_AMBUSH, ROLE_ATTACK_SUPPORT, ROLE_ATTACK_OUTER,
    ROLE_ORE_BLOCKER, ROLE_AX_CONVEYOR,
    INITIAL_HARVESTERS,
    MAX_SCOUTS, SCOUT_TI_THRESHOLD, SCOUT_ROUND_THRESHOLD,
    MAX_HARVESTERS, HARVESTER_TI_THRESHOLD, HARVESTER_ROUND_THRESHOLD,
    MAX_ATTACKERS, ATTACKER_TI_THRESHOLD, ATTACKER_ROUND_THRESHOLD,
    MAX_HARVESTERS_AX, HARVESTER_AX_TI_THRESHOLD, HARVESTER_AX_ROUND_THRESHOLD,
    MAX_DEFENDERS, MAX_OFFENSIVE_DEFENDERS,
    RANDOM_ATTACK_TI_THRESHOLD, RANDOM_ATTACK_ROUND_THRESHOLD, RANDOM_ATTACK_COOLDOWN,
    MAX_ATTACK_AMBUSH, MAX_ATTACK_SUPPORT, MAX_ATTACK_OUTER, MAX_ATTACK_FOLLOWERS,
    MAX_ORE_BLOCKERS, ORE_BLOCKER_SPAWN_AFTER,
    MAX_AX_CONVEYOR, AX_CONVEYOR_TI_THRESHOLD, AX_CONVEYOR_ROUND_THRESHOLD,
    MAX_CONVEYOR_PATROL, CONVEYOR_PATROL_TI_THRESHOLD, CONVEYOR_PATROL_ROUND_THRESHOLD,
    ROLE_CONVEYOR_PATROL,
    ROLE_RUSH_ATTACKER, MAX_RUSH_ATTACKERS,
    RESERVE_MULTIPLIER, RESERVE_ROUND_THRESHOLD,
    BULLETIN_SYM_SHIFT, BULLETIN_SYM_MASK,
)
from bulletin import _pick_bulletin_tile

if TYPE_CHECKING:
    from typing import Optional


class CoreMixin:
    """Mixin for core entity logic: spawning bots, bulletin markers, axionite detection.

    Key state:
        # --- spawn_queue: list[int] of role codes to spawn, rebuilt each turn
        # --- spawn_order: list[Direction] preferred spawn directions
        # --- num_*_spawned: per-role counters (for MAX_* gating)
        # --- _wait_turns: idle rounds after spawning so the bot reads the marker
        # --- _known_symmetry: core-local symmetry code from scout report
        # --- _bulletin_has_symmetry: True once scout reports; unlocks attackers
        # --- _raw_ax_detected: triggers foundry builder spawn
        # --- _marker_guard_spawned: True after first guard spawn
        # --- _detected_enemy_pos, _last_random_attack_round: defense scheduling
    """

    core_pos: Optional[Position]
    my_team: int
    bulletin_tile: Optional[Position]
    spawn_order: list
    spawn_queue: list
    num_spawned: int
    num_harvesters_spawned: int
    num_attackers_spawned: int
    num_scouts_spawned: int
    num_harvesters_ax_spawned: int
    num_foundry_builders_spawned: int
    num_defenders_spawned: int
    num_offensive_defenders_spawned: int
    num_random_attackers_spawned: int
    _last_random_attack_round: int
    num_attack_ambush_spawned: int
    num_attack_support_spawned: int
    num_ore_blockers_spawned: int
    num_ax_conveyor_spawned: int
    num_conveyor_patrol_spawned: int
    _marker_guard_spawned: bool
    _raw_ax_detected: bool
    _wait_turns: int
    _known_symmetry: int
    _last_marker_value: Optional[int]
    _detected_enemy_pos: Optional[Position]

    def _init_core(self, ct: Controller):
        self.core_pos = ct.get_position()
        self.my_team = ct.get_team()
        self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)
        self._bulletin_has_symmetry = False

        # Compute directional spawn order for initial harvesters.
        # H1 (the "odd one out") spawns opposite the bulletin tile.
        # H2/H3 are 135° CW/CCW from H1, giving gaps of 90°, 135°, 135°.
        bulletin_dir = self.core_pos.direction_to(self.bulletin_tile)
        opp = bulletin_dir.opposite()
        h2 = opp.rotate_right().rotate_right().rotate_right()  # 135° CW
        h3 = opp.rotate_left().rotate_left().rotate_left()     # 135° CCW
        self.spawn_order = [opp, h2, h3]

    def _refresh_spawn_queue(self, ct: Controller):
        """Rebuild spawn queue based on current resources and spawn counts.
        First 4 spawns are always harvesters (no resource gate).
        After that, resource thresholds control additional spawns."""
        self.spawn_queue.clear()
        ti, _ax = ct.get_global_resources()
        current_round = ct.get_current_round()
        scale = (100 + ct.get_scale_percent()) / 100

        # Rush attacker — spawn first, before any harvesters, to pressure enemy
        # economy in the opening.
        if self.num_rush_attackers_spawned < MAX_RUSH_ATTACKERS:
            self.spawn_queue.append(ROLE_RUSH_ATTACKER)
            return

        # TESTING: only rush_attacker is enabled; all other roles disabled.
        return

        # Initial harvesters spawn unconditionally
        if self.num_harvesters_spawned < INITIAL_HARVESTERS:
            needed = INITIAL_HARVESTERS - self.num_harvesters_spawned
            self.spawn_queue.extend([ROLE_HARVESTER] * needed)
            return

        # Ore blocker spawns right after initial harvesters
        if self.num_ore_blockers_spawned < MAX_ORE_BLOCKERS and self.num_harvesters_spawned >= ORE_BLOCKER_SPAWN_AFTER:
            self.spawn_queue.append(ROLE_ORE_BLOCKER)
            return

        # Ax conveyor builder — spawned early, only gated by Ti threshold.
        # If Ti is short, this check just fails and re-runs next round until it passes.
        if self.num_ax_conveyor_spawned < MAX_AX_CONVEYOR and ti > AX_CONVEYOR_TI_THRESHOLD * scale and current_round > AX_CONVEYOR_ROUND_THRESHOLD:
            self.spawn_queue.append(ROLE_AX_CONVEYOR)
            return

        # Conveyor patrol — one bot per resource currently sitting on a friendly
        # conveyor whose chain terminates at this core. Hard-capped by
        # MAX_CONVEYOR_PATROL and gated on Ti/round thresholds.
        if (self.core_pos is not None
                and self.num_conveyor_patrol_spawned < MAX_CONVEYOR_PATROL
                and ti > CONVEYOR_PATROL_TI_THRESHOLD * scale
                and current_round > CONVEYOR_PATROL_ROUND_THRESHOLD):
            desired = min(self._cp_count_total_resources(ct), MAX_CONVEYOR_PATROL)
            if self.num_conveyor_patrol_spawned < desired:
                self.spawn_queue.append(ROLE_CONVEYOR_PATROL)
                print(
                    f"[core r{ct.get_current_round()}] queue CONVEYOR_PATROL "
                    f"(spawned={self.num_conveyor_patrol_spawned}, desired={desired})",
                    file=sys.stderr,
                )
                return

        # Defenders — any enemy near the core. Odef only when an enemy turret
        # is actually visible (odef is tuned for cracking turret emplacements).
        enemy_pos = self._detect_nearby_enemy(ct)
        if enemy_pos is not None:
            self._detected_enemy_pos = enemy_pos
            threat_count = self._count_nearby_threats(ct)
            defender_cap = min(MAX_DEFENDERS, threat_count)
            if self.num_defenders_spawned < defender_cap:
                self.spawn_queue.append(ROLE_DEFENDER)
            if self._enemy_turret_visible(ct):
                odef_cap = 1 if threat_count <= 2 else MAX_OFFENSIVE_DEFENDERS
                if self.num_offensive_defenders_spawned < odef_cap:
                    self.spawn_queue.append(ROLE_OFFENSIVE_DEFENSE)

        # Marker guard — independent trigger: enemy within dist² ≤ 9 of bulletin tile.
        if (not self._marker_guard_spawned
                and self.bulletin_tile is not None
                and self._enemy_near_bulletin(ct)):
            self.spawn_queue.append(ROLE_MARKER_GUARD)

        # Scouts
        if not self._bulletin_has_symmetry and ti > SCOUT_TI_THRESHOLD * scale and current_round > SCOUT_ROUND_THRESHOLD and self.num_scouts_spawned < MAX_SCOUTS:
            needed = MAX_SCOUTS - self.num_scouts_spawned
            self.spawn_queue.extend([ROLE_SCOUT] * needed)

        # Additional harvesters
        if ti > HARVESTER_TI_THRESHOLD * scale and current_round > HARVESTER_ROUND_THRESHOLD and self.num_harvesters_spawned < MAX_HARVESTERS:
            needed = MAX_HARVESTERS - self.num_harvesters_spawned
            self.spawn_queue.extend([ROLE_HARVESTER] * needed)

        # Axionite harvesters
        # WARNING: TEMPORARILY DISABLED — `current_round > 2000` is unreachable
        # (matches end at round 2000), so ROLE_HARVESTER_AX will NEVER spawn.
        # Remove the `and current_round > 2000` clause to re-enable ax harvesters.
        if ti > HARVESTER_AX_TI_THRESHOLD * scale and current_round > HARVESTER_AX_ROUND_THRESHOLD and self.num_harvesters_ax_spawned < MAX_HARVESTERS_AX and current_round > 2000:
            needed = MAX_HARVESTERS_AX - self.num_harvesters_ax_spawned
            self.spawn_queue.extend([ROLE_HARVESTER_AX] * needed)

        # Foundry builder (triggered when raw axionite detected on conveyors near core)
        if self._raw_ax_detected and self.num_foundry_builders_spawned < 1:
            self.spawn_queue.append(ROLE_FOUNDRY_BUILDER)

        # Attack squad (requires known symmetry) — ambush, support, outer, then leader
        if ti > ATTACKER_TI_THRESHOLD * scale and current_round > ATTACKER_ROUND_THRESHOLD and self._bulletin_has_symmetry:
            if self.num_attack_ambush_spawned < MAX_ATTACK_AMBUSH:
                needed = MAX_ATTACK_AMBUSH - self.num_attack_ambush_spawned
                self.spawn_queue.extend([ROLE_ATTACK_AMBUSH] * needed)
            elif self.num_attack_support_spawned < MAX_ATTACK_SUPPORT:
                needed = MAX_ATTACK_SUPPORT - self.num_attack_support_spawned
                self.spawn_queue.extend([ROLE_ATTACK_SUPPORT] * needed)
            elif self.num_attack_outer_spawned < MAX_ATTACK_OUTER:
                needed = MAX_ATTACK_OUTER - self.num_attack_outer_spawned
                self.spawn_queue.extend([ROLE_ATTACK_OUTER] * needed)
            total_followers = self.num_attack_ambush_spawned + self.num_attack_support_spawned + self.num_attack_outer_spawned
            if total_followers >= MAX_ATTACK_FOLLOWERS and self.num_attackers_spawned < MAX_ATTACKERS:
                needed = MAX_ATTACKERS - self.num_attackers_spawned
                self.spawn_queue.extend([ROLE_ATTACKER] * needed)

        # Random attackers (cooldown-based, no cap)
        if (ti > RANDOM_ATTACK_TI_THRESHOLD * scale
                and current_round > RANDOM_ATTACK_ROUND_THRESHOLD
                and current_round - self._last_random_attack_round >= RANDOM_ATTACK_COOLDOWN):
            self.spawn_queue.append(ROLE_RANDOM_ATTACK)

    def _pick_spawn_direction(self, ct: Controller):
        """Next available spawn direction, or None."""
        idx = self.num_spawned % len(self.spawn_order)
        preferred = self.spawn_order[idx]
        if ct.can_spawn(self.core_pos.add(preferred)):
            return preferred
        for d in DIRECTIONS:
            if ct.can_spawn(self.core_pos.add(d)):
                return d
        return None

    def _detect_nearby_enemy(self, ct: Controller) -> Optional[Position]:
        """Scan nearby units for enemy builder bots. Returns position of closest, or None."""
        my_team = ct.get_team()
        best_pos = None
        best_dist = float('inf')
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            epos = ct.get_position(uid)
            d = self.core_pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best_pos = epos
        return best_pos

    def _count_nearby_threats(self, ct: Controller) -> int:
        """Count enemy units (builder bots) and enemy turrets visible to the core."""
        my_team = ct.get_team()
        count = 0
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                count += 1
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                etype = ct.get_entity_type(bid)
                if etype in (EntityType.GUNNER, EntityType.SENTINEL,
                             EntityType.BREACH, EntityType.LAUNCHER):
                    count += 1
        return count

    def _enemy_turret_visible(self, ct: Controller) -> bool:
        """True iff any enemy turret is visible to the core."""
        my_team = ct.get_team()
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in (EntityType.GUNNER, EntityType.SENTINEL,
                         EntityType.BREACH, EntityType.LAUNCHER):
                return True
        return False

    def _enemy_near_bulletin(self, ct: Controller) -> bool:
        """True iff an enemy unit/turret is within dist² ≤ 9 of the bulletin tile."""
        if self.bulletin_tile is None:
            return False
        my_team = ct.get_team()
        bt = self.bulletin_tile
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            if bt.distance_squared(ct.get_position(uid)) <= 9:
                return True
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.GUNNER, EntityType.SENTINEL,
                             EntityType.BREACH, EntityType.LAUNCHER):
                continue
            if bt.distance_squared(ct.get_position(bid)) <= 9:
                return True
        return False

    def _pick_spawn_toward(self, ct: Controller, target: Position):
        """Pick the spawn tile (adjacent to core) closest to target. Falls back to any available."""
        best_dir = None
        best_dist = float('inf')
        for d in DIRECTIONS:
            sp = self.core_pos.add(d)
            if ct.can_spawn(sp):
                dist = sp.distance_squared(target)
                if dist < best_dist:
                    best_dist = dist
                    best_dir = d
        return best_dir

    def _detect_raw_axionite(self, ct: Controller):
        """Scan nearby buildings for conveyors carrying raw axionite toward core."""
        if self._raw_ax_detected:
            return
        my_team = ct.get_team()
        for bid in ct.get_nearby_buildings():
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.BRIDGE, EntityType.SPLITTER):
                continue
            if ct.get_team(bid) != my_team:
                continue
            res = ct.get_stored_resource(bid)
            if res == ResourceType.RAW_AXIONITE:
                self._raw_ax_detected = True
                return

    def _cp_find_final_blocks(self, ct: Controller) -> list:
        """Friendly conveyor tiles (within core vision) whose output is the core tile.
        These are the up-to-12 'final blocks' feeding each resource line into core."""
        if self.core_pos is None:
            return []
        cx, cy = self.core_pos.x, self.core_pos.y
        core_tiles = {(cx + dx, cy + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
        conv_forward = self.conv_forward
        my_team = self.my_team
        get_entity_type = ct.get_entity_type
        get_team = ct.get_team
        get_position = ct.get_position
        final = []
        for bid in ct.get_nearby_buildings():
            if get_team(bid) != my_team:
                continue
            if get_entity_type(bid) not in _CP_CONV_ETYPES:
                continue
            pos = get_position(bid)
            key = (pos.x, pos.y)
            if conv_forward.get(key) in core_tiles:
                final.append(key)
        return final

    def _cp_line_resource_count(self, ct: Controller, final_tile) -> int:
        """Reverse BFS along conv_reverse from `final_tile`. Counts tiles with a
        resource stack currently loaded. Visited set prevents double counting at
        splitter merges."""
        conv_reverse = self.conv_reverse
        get_tile_building_id = ct.get_tile_building_id
        get_stored_resource = ct.get_stored_resource
        visited = set()
        stack = [final_tile]
        count = 0
        while stack:
            tile = stack.pop()
            if tile in visited:
                continue
            visited.add(tile)
            bid = get_tile_building_id(Position(tile[0], tile[1]))
            if bid is not None:
                res = get_stored_resource(bid)
                if res is not None:
                    count += 1
            for upstream in conv_reverse.get(tile, ()):  # empty set on missing
                if upstream not in visited:
                    stack.append(upstream)
        return count

    def _cp_count_total_resources(self, ct: Controller) -> int:
        """Total resources on all lines feeding this core."""
        total = 0
        for fb in self._cp_find_final_blocks(ct):
            total += self._cp_line_resource_count(ct, fb)
        return total

    def _run_core(self, ct: Controller):
        """Core logic: spawn one bot every two rounds.
        Round N  : place marker + spawn bot.
        Round N+1: skip (let the bot read its marker).
        Round N+2: place next marker + spawn next bot.
        Bulletin encoding: (symmetry << 5) | role."""
        # --- Debug: print scaling info once per round ---
        scale_pct = ct.get_scale_percent()
        scale = (100 + scale_pct) / 100
        bot_ti, _ = ct.get_builder_bot_cost()
        sent_ti, _ = ct.get_sentinel_cost()
        harv_ti, _ = ct.get_harvester_cost()
        conv_ti, _ = ct.get_conveyor_cost()
        ti_threshold = RESERVE_MULTIPLIER * (bot_ti + sent_ti)
        print(f"[R{ct.get_current_round()}] scale={scale_pct}% ({scale:.2f}x) "
              f"Ti_reserve={ti_threshold} | bot={bot_ti} sent={sent_ti} "
              f"harv={harv_ti} conv={conv_ti}")

        # Check bulletin for scout report (role bits = 0, symmetry bits set)
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is not None:
            if (ct.get_entity_type(bid) == EntityType.MARKER
                    and ct.get_team(bid) == ct.get_team()):
                val = ct.get_marker_value(bid)
                sym = (val >> BULLETIN_SYM_SHIFT) & BULLETIN_SYM_MASK
                if sym != 0:
                    self._bulletin_has_symmetry = True
                    if self._known_symmetry == 0:
                        self._known_symmetry = sym

        # --- Detect raw axionite on nearby conveyors ---
        self._detect_raw_axionite(ct)

        # --- Emergency Ax -> Ti conversion when below reserve ---
        if RESERVE_ROUND_THRESHOLD < ct.get_current_round() <= 300:
            ti, ax = ct.get_global_resources()
            if ax > 10:
                bot_ti, _ = ct.get_builder_bot_cost()
                sent_ti, _ = ct.get_sentinel_cost()
                unit = bot_ti + sent_ti
                reserve = RESERVE_MULTIPLIER * unit
                if ti < reserve:
                    target = (RESERVE_MULTIPLIER + 1) * unit
                    needed_ti = target - ti
                    ax_needed = (needed_ti + 3) // 4
                    ax_to_convert = min(ax_needed, ax)
                    if ax_to_convert > 0:
                        ct.convert(ax_to_convert)

        # Re-place marker if tile is empty (guard clears threats, core restores)
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is None and self._last_marker_value is not None:
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, self._last_marker_value)
                print(f"[CORE r{ct.get_current_round()} ({self.core_pos.x},{self.core_pos.y})] re-placed marker val={self._last_marker_value} tile=({self.bulletin_tile.x},{self.bulletin_tile.y})")

        self._refresh_spawn_queue(ct)

        if not self.spawn_queue:
            return

        if ct.get_action_cooldown() != 0:
            return

        # After spawning, wait N turns so the bot can read the bulletin
        if self._wait_turns > 0:
            self._wait_turns -= 1
            if self._wait_turns == 0:
                print(f"[CORE r{ct.get_current_round()} ({self.core_pos.x},{self.core_pos.y})] wait_turns exhausted, resuming spawn")
            return

        role = self.spawn_queue[0]
        marker_value = (self._known_symmetry << BULLETIN_SYM_SHIFT) | role

        # Offensive defense & defenders spawn toward enemy; guard spawns toward bulletin tile
        chosen_line = None
        if role in (ROLE_OFFENSIVE_DEFENSE, ROLE_DEFENDER) and self._detected_enemy_pos is not None:
            spawn_dir = self._pick_spawn_toward(ct, self._detected_enemy_pos)
        elif role in (ROLE_MARKER_GUARD, ROLE_AX_CONVEYOR):
            spawn_dir = self._pick_spawn_toward(ct, self.bulletin_tile)
        elif role == ROLE_CONVEYOR_PATROL:
            final_blocks = self._cp_find_final_blocks(ct)
            if len(final_blocks) == 1:
                chosen_line = final_blocks[0]
            elif len(final_blocks) > 1:
                for fb in final_blocks:
                    sent = self._cp_bots_sent_per_line.get(fb, 0)
                    res = self._cp_line_resource_count(ct, fb)
                    if sent < res:
                        chosen_line = fb
                        break
                if chosen_line is None:
                    chosen_line = min(final_blocks, key=lambda fb: self._cp_bots_sent_per_line.get(fb, 0))
            if chosen_line is not None:
                spawn_dir = self._pick_spawn_toward(ct, Position(chosen_line[0], chosen_line[1]))
            else:
                spawn_dir = self._pick_spawn_direction(ct)
        else:
            spawn_dir = self._pick_spawn_direction(ct)
        if spawn_dir is None:
            return

        spawn_pos = self.core_pos.add(spawn_dir)

        # Reserve check: non-defense roles must leave titanium reserve intact (after round 50)
        if role not in (ROLE_OFFENSIVE_DEFENSE, ROLE_DEFENDER, ROLE_MARKER_GUARD):
            current_round = ct.get_current_round()
            if current_round > RESERVE_ROUND_THRESHOLD:
                ti, _ = ct.get_global_resources()
                bot_ti, _ = ct.get_builder_bot_cost()
                sent_ti, _ = ct.get_sentinel_cost()
                reserve = RESERVE_MULTIPLIER * (bot_ti + sent_ti)
                if (ti - bot_ti) < reserve:
                    print(f"[CORE r{ct.get_current_round()} ({self.core_pos.x},{self.core_pos.y})] reserve block role={role} ti={ti} need_reserve={reserve} bot_cost={bot_ti}")
                    return

        if ct.can_spawn(spawn_pos):
            # Place marker right before spawning so it's never written without a bot to read it
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, marker_value)
                self._last_marker_value = marker_value
            ct.spawn_builder(spawn_pos)
            print(f"[CORE r{ct.get_current_round()} ({self.core_pos.x},{self.core_pos.y})] spawn role={role} at=({spawn_pos.x},{spawn_pos.y}) marker_val={marker_value} tile=({self.bulletin_tile.x},{self.bulletin_tile.y})")
            # action_cooldown provides 1 idle round, then _wait_turns adds more.
            # Normal roles: 1 explicit wait (same as original _wait_turn bool).
            # Leader: 2 explicit waits (1 extra so followers can identify it).
            self._wait_turns = 2 if role == ROLE_ATTACKER else 1
            self.num_spawned += 1
            if role == ROLE_HARVESTER:
                self.num_harvesters_spawned += 1
            elif role == ROLE_ATTACKER:
                self.num_attackers_spawned += 1
            elif role == ROLE_SCOUT:
                self.num_scouts_spawned += 1
            elif role == ROLE_HARVESTER_AX:
                self.num_harvesters_ax_spawned += 1
            elif role == ROLE_FOUNDRY_BUILDER:
                self.num_foundry_builders_spawned += 1
            elif role == ROLE_MARKER_GUARD:
                self._marker_guard_spawned = True
            elif role == ROLE_DEFENDER:
                self.num_defenders_spawned += 1
            elif role == ROLE_OFFENSIVE_DEFENSE:
                self.num_offensive_defenders_spawned += 1
            elif role == ROLE_RANDOM_ATTACK:
                self.num_random_attackers_spawned += 1
                self._last_random_attack_round = ct.get_current_round()
            elif role == ROLE_ATTACK_AMBUSH:
                self.num_attack_ambush_spawned += 1
            elif role == ROLE_ATTACK_SUPPORT:
                self.num_attack_support_spawned += 1
            elif role == ROLE_ATTACK_OUTER:
                self.num_attack_outer_spawned += 1
            elif role == ROLE_ORE_BLOCKER:
                self.num_ore_blockers_spawned += 1
            elif role == ROLE_AX_CONVEYOR:
                self.num_ax_conveyor_spawned += 1
            elif role == ROLE_RUSH_ATTACKER:
                self.num_rush_attackers_spawned += 1
            elif role == ROLE_CONVEYOR_PATROL:
                self.num_conveyor_patrol_spawned += 1
                if chosen_line is not None:
                    self._cp_bots_sent_per_line[chosen_line] = self._cp_bots_sent_per_line.get(chosen_line, 0) + 1
                print(
                    f"[core r{ct.get_current_round()}] spawn CONVEYOR_PATROL "
                    f"at {(spawn_pos.x, spawn_pos.y)} line={chosen_line} "
                    f"total_spawned={self.num_conveyor_patrol_spawned}",
                    file=sys.stderr,
                )
            self.spawn_queue.pop(0)
