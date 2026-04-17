# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v11 — Core mixin: spawning, bulletin management, axionite detection."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position, ResourceType

from constants import (
    DIRECTIONS, _DIRECTION_TO_DELTA,
    ROLE_HARVESTER, ROLE_ATTACKER, ROLE_DEFENDER, ROLE_SCOUT,
    ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER, ROLE_MARKER_GUARD,
    ROLE_OFFENSIVE_DEFENSE, ROLE_RANDOM_ATTACK,
    ROLE_ATTACK_AMBUSH, ROLE_ATTACK_SUPPORT, ROLE_ATTACK_OUTER,
    ROLE_ORE_BLOCKER,
    INITIAL_HARVESTERS,
    MAX_SCOUTS, SCOUT_TI_THRESHOLD, SCOUT_ROUND_THRESHOLD,
    MAX_HARVESTERS, HARVESTER_TI_THRESHOLD, HARVESTER_ROUND_THRESHOLD,
    MAX_ATTACKERS, ATTACKER_TI_THRESHOLD, ATTACKER_ROUND_THRESHOLD,
    MAX_HARVESTERS_AX, HARVESTER_AX_TI_THRESHOLD, HARVESTER_AX_ROUND_THRESHOLD,
    MAX_DEFENDERS, MAX_OFFENSIVE_DEFENDERS,
    RANDOM_ATTACK_TI_THRESHOLD, RANDOM_ATTACK_ROUND_THRESHOLD, RANDOM_ATTACK_COOLDOWN,
    MAX_ATTACK_AMBUSH, MAX_ATTACK_SUPPORT, MAX_ATTACK_OUTER, MAX_ATTACK_FOLLOWERS,
    MAX_ORE_BLOCKERS, ORE_BLOCKER_SPAWN_AFTER,
    RESERVE_MULTIPLIER, RESERVE_ROUND_THRESHOLD,
    RING_TILE_OFFSETS, TASK_FOUNDRY, TASK_MERGE,
)
from bulletin import _pick_bulletin_tile, encode_marker

if TYPE_CHECKING:
    from typing import Optional


class CoreMixin:
    """Mixin for core entity logic: spawning bots, bulletin markers, axionite detection."""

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
    _marker_guard_spawned: bool
    _raw_ax_detected: bool
    _ring_tiles: tuple
    _ring_ti_delivered: dict
    _ring_ax_delivered: dict
    _ring_dispatch_attempted: set
    _wait_turns: int
    _known_symmetry: int
    _last_marker_value: Optional[int]
    _detected_enemy_pos: Optional[Position]

    def _init_core(self, ct: Controller):
        self.core_pos = ct.get_position()
        self.my_team = ct.get_team()
        self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)
        self._bulletin_has_symmetry = False

        # 16 tiles surrounding the 3x3 core (core_pos is the centre).
        cx, cy = self.core_pos.x, self.core_pos.y
        self._ring_tiles = tuple(
            Position(cx + dx, cy + dy) for dx, dy in RING_TILE_OFFSETS
        )
        self._ring_ti_delivered = {(p.x, p.y): False for p in self._ring_tiles}
        self._ring_ax_delivered = {(p.x, p.y): False for p in self._ring_tiles}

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

        # Initial harvesters spawn unconditionally
        if self.num_harvesters_spawned < INITIAL_HARVESTERS:
            needed = INITIAL_HARVESTERS - self.num_harvesters_spawned
            self.spawn_queue.extend([ROLE_HARVESTER] * needed)
            return

        # Ore blocker spawns right after initial harvesters
        if self.num_ore_blockers_spawned < MAX_ORE_BLOCKERS and self.num_harvesters_spawned >= ORE_BLOCKER_SPAWN_AFTER:
            self.spawn_queue.append(ROLE_ORE_BLOCKER)
            return

        # Offensive defense, marker guard & defenders — on-demand when enemy detected near core
        enemy_pos = self._detect_nearby_enemy(ct)
        if enemy_pos is not None:
            self._detected_enemy_pos = enemy_pos
            threat_count = self._count_nearby_threats(ct)
            odef_cap = 1 if threat_count <= 2 else MAX_OFFENSIVE_DEFENDERS
            if self.num_offensive_defenders_spawned < odef_cap:
                self.spawn_queue.append(ROLE_OFFENSIVE_DEFENSE)
            if not self._marker_guard_spawned:
                self.spawn_queue.append(ROLE_MARKER_GUARD)
            defender_cap = min(MAX_DEFENDERS, threat_count)
            if self.num_defenders_spawned < defender_cap:
                self.spawn_queue.append(ROLE_DEFENDER)

        # Scouts
        if not self._bulletin_has_symmetry and ti > SCOUT_TI_THRESHOLD * scale and current_round > SCOUT_ROUND_THRESHOLD and self.num_scouts_spawned < MAX_SCOUTS:
            needed = MAX_SCOUTS - self.num_scouts_spawned
            self.spawn_queue.extend([ROLE_SCOUT] * needed)

        # Additional harvesters
        if ti > HARVESTER_TI_THRESHOLD * scale and current_round > HARVESTER_ROUND_THRESHOLD and self.num_harvesters_spawned < MAX_HARVESTERS:
            needed = MAX_HARVESTERS - self.num_harvesters_spawned
            self.spawn_queue.extend([ROLE_HARVESTER] * needed)

        # Axionite harvesters
        if ti > HARVESTER_AX_TI_THRESHOLD * scale and current_round > HARVESTER_AX_ROUND_THRESHOLD and self.num_harvesters_ax_spawned < MAX_HARVESTERS_AX:
            needed = MAX_HARVESTERS_AX - self.num_harvesters_ax_spawned
            self.spawn_queue.extend([ROLE_HARVESTER_AX] * needed)

        # Foundry builder: spawn once any ring tile has seen titanium AND any ring
        # tile has seen raw axionite (possibly the same tile). Flags are cleared on
        # dispatch so subsequent deliveries are required before the next spawn.
        any_ti = any(self._ring_ti_delivered.values())
        any_ax = any(self._ring_ax_delivered.values())
        if any_ti and any_ax:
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
        """Legacy: detect raw axionite anywhere in vision. No longer drives foundry
        spawning (see _scan_ring_deliveries), but kept as a latch for other readers."""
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

    def _scan_ring_deliveries(self, ct: Controller):
        """Each round, inspect the 16 ring tiles around the 3x3 core and flag
        whether a friendly conveyor/splitter/bridge/armoured-conveyor on that
        tile has ever carried titanium or raw axionite. Flags are sticky."""
        my_team = ct.get_team()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        for p in self._ring_tiles:
            if not (0 <= p.x < map_w and 0 <= p.y < map_h):
                continue
            bid = ct.get_tile_building_id(p)
            if bid is None:
                continue
            if ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE):
                continue
            try:
                res = ct.get_stored_resource(bid)
            except Exception:
                continue
            if res is None:
                continue
            key = (p.x, p.y)
            if res == ResourceType.TITANIUM:
                self._ring_ti_delivered[key] = True
            elif res == ResourceType.RAW_AXIONITE:
                self._ring_ax_delivered[key] = True

    def _pick_foundry_target(self, ct: Controller):
        """Select the ring-tile index the dispatched foundry-builder should target.
        Priority:
          1. Lowest index with BOTH ti and ax flags set  → TASK_FOUNDRY.
          2. Else lowest index with only ax flag set     → TASK_MERGE.
        Skips tiles that appear to already have been handled:
          - Tiles currently hosting a SPLITTER (foundry task already done).
          - Tiles whose conveyor points away from all core tiles (already merged).
        Returns (task_mode, ring_index) or None if no unfinished work is available."""
        my_team = ct.get_team()
        cx = self.core_pos.x if self.core_pos is not None else 0
        cy = self.core_pos.y if self.core_pos is not None else 0

        def is_already_handled(p):
            bid = ct.get_tile_building_id(p)
            if bid is None or ct.get_team(bid) != my_team:
                return False
            etype = ct.get_entity_type(bid)
            if etype == EntityType.SPLITTER:
                return True  # foundry task was already performed here
            if etype in (EntityType.CONVEYOR, EntityType.ARMOURED_CONVEYOR):
                try:
                    d = ct.get_direction(bid)
                except Exception:
                    return False
                # A "handled" merge is a conveyor no longer pointing into the core.
                delta = _DIRECTION_TO_DELTA.get(d)
                if delta is None:
                    return False
                out_x, out_y = p.x + delta[0], p.y + delta[1]
                # If output is a core tile, it's still the "original" state.
                if abs(out_x - cx) <= 1 and abs(out_y - cy) <= 1:
                    return False
                return True
            return False

        both = None
        ax_only = None
        for idx, p in enumerate(self._ring_tiles):
            if is_already_handled(p):
                continue
            key = (p.x, p.y)
            ti = self._ring_ti_delivered.get(key, False)
            ax = self._ring_ax_delivered.get(key, False)
            if ti and ax and (TASK_FOUNDRY, idx) not in self._ring_dispatch_attempted and both is None:
                both = idx
            if ax and not ti and (TASK_MERGE, idx) not in self._ring_dispatch_attempted and ax_only is None:
                ax_only = idx
        if both is not None:
            return (TASK_FOUNDRY, both)
        if ax_only is not None:
            return (TASK_MERGE, ax_only)
        return None

    def _reset_ring_flags(self):
        """Clear all ring delivery flags. Called after dispatching a foundry-builder
        so the spawn condition won't re-fire until new deliveries arrive."""
        for key in self._ring_ti_delivered:
            self._ring_ti_delivered[key] = False
        for key in self._ring_ax_delivered:
            self._ring_ax_delivered[key] = False

    def _run_core(self, ct: Controller):
        """Core logic: spawn one bot every two rounds.
        Round N  : place marker + spawn bot.
        Round N+1: skip (let the bot read its marker).
        Round N+2: place next marker + spawn next bot.
        Bulletin encoding: (symmetry << 4) | role."""
        # Check bulletin for scout report (role bits = 0, symmetry bits set)
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is not None:
            if (ct.get_entity_type(bid) == EntityType.MARKER
                    and ct.get_team(bid) == ct.get_team()):
                val = ct.get_marker_value(bid)
                sym = (val >> 4) & 0b11
                if sym != 0:
                    self._bulletin_has_symmetry = True
                    if self._known_symmetry == 0:
                        self._known_symmetry = sym

        # --- Detect raw axionite (legacy latch) + scan ring tiles for Ti/Ax deliveries ---
        self._detect_raw_axionite(ct)
        self._scan_ring_deliveries(ct)

        # Re-place marker if tile is empty (guard clears threats, core restores)
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is None and self._last_marker_value is not None:
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, self._last_marker_value)

        self._refresh_spawn_queue(ct)

        if not self.spawn_queue:
            return

        if ct.get_action_cooldown() != 0:
            return

        # After spawning, wait N turns so the bot can read the bulletin
        if self._wait_turns > 0:
            self._wait_turns -= 1
            return

        role = self.spawn_queue[0]
        # Build marker. For foundry-builders, encode target ring tile + task mode.
        fb_target = None
        if role == ROLE_FOUNDRY_BUILDER:
            fb_target = self._pick_foundry_target(ct)
            if fb_target is None:
                # Spawn condition met but no concrete target picked this round —
                # drop the queued spawn and retry next round.
                self.spawn_queue.pop(0)
                return
            task, ring_idx = fb_target
            marker_value = encode_marker(role, self._known_symmetry, task, ring_idx)
        else:
            marker_value = encode_marker(role, self._known_symmetry)

        # Offensive defense & defenders spawn toward enemy; guard spawns toward bulletin tile
        if role in (ROLE_OFFENSIVE_DEFENSE, ROLE_DEFENDER) and self._detected_enemy_pos is not None:
            spawn_dir = self._pick_spawn_toward(ct, self._detected_enemy_pos)
        elif role == ROLE_MARKER_GUARD:
            spawn_dir = self._pick_spawn_toward(ct, self.bulletin_tile)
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
                    return

        if ct.can_spawn(spawn_pos):
            # Place marker right before spawning so it's never written without a bot to read it
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, marker_value)
                self._last_marker_value = marker_value
            ct.spawn_builder(spawn_pos)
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
                # One attempt per (task, ring_index) — if this bot dies or fails
                # to complete, we won't pile more spawns onto the same target.
                self._ring_dispatch_attempted.add(fb_target)
                # Ring flags stay sticky until a bot is dispatched — clear them now
                # so the spawn condition requires fresh deliveries next time.
                self._reset_ring_flags()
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
            self.spawn_queue.pop(0)
