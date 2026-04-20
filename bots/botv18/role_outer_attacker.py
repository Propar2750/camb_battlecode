# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Bot v18 — Outer attacker mixin: break enemy conveyors 6-7 tiles out from core.

Complements the inner attacker (role_attacker.py): while the leader targets
conveyors within dist²<=13 of the enemy core (gunner range), the outer
attacker targets the 36 < dist² <= 64 band — cutting off the supply chain
further out where one sentinel can lock down a larger area. Only 1 spawned
per game (MAX_ATTACK_OUTER=1). Spawned BEFORE the leader so it can use the
same bulletin-based leader detection as followers.

Phase machine (uses TWO state vars because it reuses AttackerMixin):
    self._oatk_phase:
        "wait"       — idle near core, poll bulletin for ROLE_ATTACKER leader spawn.
    self._atk_phase (inherited from AttackerMixin, driven after phase "wait"):
        "travel"     — move toward enemy core, stop at dist²<=_OUTER_ARRIVAL_DIST_SQ (49).
        "attack"     — find an active enemy conveyor in the 36-64 band and path to it.
        "attacking"  — fire until destroyed, step off, build sentinel.

"Active" conveyor detection (self._oatk_res_seen[(x,y)] = last round we saw a
resource on that tile) ensures we don't waste time breaking empty/disconnected
conveyors. A tile counts as active if it carried a resource within the last
_RES_SEEN_RECENCY (3) rounds.

Reuses AttackerMixin helpers freely (_attacker_move_toward,
_attacker_destroy_conveyor, _attacker_circle_enemy_core, _trace_upstream_chain,
_trace_downstream_chain) — each unit is its own Player instance, so there's no
state collision with the leader.

Public API (OuterAttackerMixin):
    _run_outer_attacker(ct)  — main dispatch from main.run() for ROLE_ATTACK_OUTER.
    _oatk_phase_wait(ct)     — phase 0 (leader detect).
    _oatk_scan_all_visible(ct) — helper for bulletin-based leader detection.

State on self:
    _oatk_phase (starts "wait"), _oatk_leader_spawning, _oatk_known_bots,
    _oatk_known_bots_snapshot, _oatk_upstream_dirs, _oatk_res_seen.

Interactions:
    - Mirrors AttackFollowerMixin's phase-1 leader-detection protocol.
    - Flips self._atk_phase to "travel" on leader spawn to engage the inherited
      AttackerMixin state machine.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

from constants import (
    ROLE_ATTACKER,
    DIRECTIONS, CARDINALS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    _CARDINAL_DELTAS,
    E_NONE, E_CONVEYOR, E_ARMOURED_CONVEYOR, E_SPLITTER, E_BRIDGE,
    ENEMY_OFFSET,
)

if TYPE_CHECKING:
    from typing import Optional

# Outer attacker stops traveling when within this dist² of enemy core
_OUTER_ARRIVAL_DIST_SQ = 49  # ~7 tiles

# Conveyors closer than this dist² to enemy core are ignored (leader handles those)
_OUTER_MIN_CORE_DIST_SQ = 36  # ~6 tiles

# Conveyors further than this dist² from enemy core are too far out
_OUTER_MAX_CORE_DIST_SQ = 64  # ~8 tiles

# A conveyor line is considered "active" if resources were seen within this many rounds
_RES_SEEN_RECENCY = 3


class OuterAttackerMixin:
    """Mixin for outer attacker: break conveyors 6-7 tiles from enemy core, place sentinels.

    Phase 0 (_oatk_phase=="wait"): bulletin-based leader detection.
    After leader spawns, switches to AttackerMixin's phase machine
    (_atk_phase: travel → attack → attacking) using inherited helpers.
    Targets active conveyors in the 36 < dist² <= 64 band around enemy core.

    State: _oatk_phase, _oatk_leader_spawning, _oatk_known_bots/_snapshot,
        _oatk_upstream_dirs, _oatk_res_seen.
    """

    _oatk_phase: str  # "wait", "travel", "attack", "attacking", "placing_sentinel"
    _oatk_leader_spawning: bool
    _oatk_known_bots: set

    def _oatk_scan_all_visible(self, ct: Controller):
        """Scan vision for friendly builder bots. Returns (core_bots, all_bots)."""
        my_team = ct.get_team()
        core_bots = set()
        all_bots = set()
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                continue
            if ct.get_entity_type(uid) != EntityType.BUILDER_BOT:
                continue
            all_bots.add(uid)
            if self.core_pos.distance_squared(ct.get_position(uid)) <= 2:
                core_bots.add(uid)
        return core_bots, all_bots

    def _oatk_phase_wait(self, ct: Controller):
        """Phase 0: wait near core until leader is spawned via bulletin detection."""
        my_team = ct.get_team()
        core_bots, all_visible = self._oatk_scan_all_visible(ct)

        if self._oatk_leader_spawning:
            # Re-check bulletin in case core overwrote with different role
            if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
                bid = ct.get_tile_building_id(self.bulletin_tile)
                if bid is not None:
                    if (ct.get_entity_type(bid) == EntityType.MARKER
                            and ct.get_team(bid) == my_team):
                        value = ct.get_marker_value(bid)
                        role = value & 0b11111
                        if role != ROLE_ATTACKER:
                            self._oatk_leader_spawning = False
                            self._oatk_known_bots |= all_visible
                            return

            # Diff against snapshot taken before bulletin detection
            new_bots = core_bots - self._oatk_known_bots_snapshot
            self._oatk_known_bots |= all_visible
            if new_bots:
                # Leader has spawned — start traveling independently
                self._oatk_phase = "travel"
                self._atk_phase = "travel"
                print("OUTER_ATK: leader spawned, starting travel", file=sys.stderr)
                pos = ct.get_position()
                print(f"[OA r{ct.get_current_round()} ({pos.x},{pos.y})] phase=travel, from=wait, reason=leader_spawned")
            return

        # Check bulletin for ROLE_ATTACKER
        if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                if (ct.get_entity_type(bid) == EntityType.MARKER
                        and ct.get_team(bid) == my_team):
                    value = ct.get_marker_value(bid)
                    role = value & 0b11111
                    if role == ROLE_ATTACKER:
                        self._oatk_leader_spawning = True
                        print("OUTER_ATK: bulletin shows ATTACKER, leader spawning next round", file=sys.stderr)
                        self._oatk_known_bots_snapshot = self._oatk_known_bots.copy()
                        self._oatk_known_bots |= all_visible
                        return

        # Normal round — track bots
        self._oatk_known_bots |= all_visible

    def _oatk_find_travel_goal(self, ct: Controller, px, py):
        """Find a passable tile ~6-7 tiles from enemy core (dist² 36-49).
        Picks the closest passable tile to the bot within that ring."""
        ecx, ecy = self.enemy_core_pos
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        impass_t = _IMPASSABLE_TERRAIN
        impass_e = _IMPASSABLE_ENTITIES
        t_get = self.terrain_map.get
        e_get = self.entity_map.get

        best = None
        best_atk_dist = float('inf')
        for dx in range(-9, 10):
            for dy in range(-9, 10):
                core_dist = dx * dx + dy * dy
                if core_dist < _OUTER_MIN_CORE_DIST_SQ or core_dist > _OUTER_ARRIVAL_DIST_SQ:
                    continue
                nx, ny = ecx + dx, ecy + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                key = (nx, ny)
                if t_get(key, 0) in impass_t:
                    continue
                if e_get(key, 0) in impass_e:
                    continue
                atk_dist = (px - nx) ** 2 + (py - ny) ** 2
                if atk_dist < best_atk_dist:
                    best_atk_dist = atk_dist
                    best = (nx, ny)
        return best

    def _oatk_reach_conveyor(self, ct: Controller, px, py, ecx, ecy):
        """Find and pathfind to enemy conveyor/bridge at 6-7 tiles from core."""
        enemy_supply_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))

        # Check if current target is still valid
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if ct.is_in_vision(Position(tx, ty)):
                if self.entity_map.get((tx, ty), 0) not in enemy_supply_codes:
                    self._atk_target = None
                    self._astar_saved = None
                    self._visited_tiles.clear()

        # Scan visible enemy supply tiles for stored resources
        cur_round = ct.get_current_round()
        for (ex, ey), ecode in self.entity_map.items():
            if ecode not in enemy_supply_codes:
                continue
            epos = Position(ex, ey)
            if not ct.is_in_vision(epos):
                continue
            bid = ct.get_tile_building_id(epos)
            if bid is None:
                continue
            try:
                if ct.get_stored_resource_id(bid) is not None:
                    self._oatk_res_seen[(ex, ey)] = cur_round
            except Exception:
                pass

        # Acquire target — conveyors in the 6-7 tile ring from core
        if self._atk_target is None:
            res_seen = self._oatk_res_seen
            active = []       # visible, on a line with recent resources
            inactive = []     # visible, no recent resources
            from_memory = []  # from entity_map cache, within our ring
            for (ex, ey), ecode in self.entity_map.items():
                if ecode not in enemy_supply_codes:
                    continue
                if (ex, ey) in self._atk_protected_tiles:
                    continue
                dist_to_core = (ex - ecx) ** 2 + (ey - ecy) ** 2
                # Only target conveyors in our operating ring
                if dist_to_core <= _OUTER_MIN_CORE_DIST_SQ or dist_to_core > _OUTER_MAX_CORE_DIST_SQ:
                    continue
                dist_to_atk = (px - ex) ** 2 + (py - ey) ** 2
                visible = ct.is_in_vision(Position(ex, ey))
                if visible:
                    # Check if this tile or any cardinal neighbor had resources recently
                    has_flow = False
                    if cur_round - res_seen.get((ex, ey), -999) <= _RES_SEEN_RECENCY:
                        has_flow = True
                    else:
                        for dx, dy in _CARDINAL_DELTAS:
                            if cur_round - res_seen.get((ex + dx, ey + dy), -999) <= _RES_SEEN_RECENCY:
                                has_flow = True
                                break
                    if has_flow:
                        active.append((dist_to_atk, ex, ey))
                    else:
                        inactive.append((dist_to_atk, ex, ey))
                else:
                    from_memory.append((dist_to_atk, ex, ey))
            for candidates in (active, inactive, from_memory):
                if candidates:
                    candidates.sort()
                    _, tx, ty = candidates[0]
                    self._atk_target = (tx, ty)
                    self._atk_target_blocked_count = 0
                    print(f"[OA r{ct.get_current_round()} ({px},{py})] new conveyor target, tx={tx}, ty={ty}")
                    break

        # Move toward the target
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if px == tx and py == ty:
                # Find all upstream feeder directions before we destroy it
                tpos = Position(tx, ty)
                upstream = set()
                my_team = ct.get_team()
                enemy_supply_set = frozenset((
                    E_CONVEYOR + ENEMY_OFFSET,
                    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
                    E_SPLITTER + ENEMY_OFFSET,
                    E_BRIDGE + ENEMY_OFFSET,
                ))
                # Check each cardinal neighbor for conveyors/splitters pointing into our tile
                for cd in CARDINALS:
                    npos = tpos.add(cd)
                    if not ct.is_in_vision(npos):
                        continue
                    nbid = ct.get_tile_building_id(npos)
                    if nbid is None:
                        continue
                    if ct.get_team(nbid) == my_team:
                        continue
                    ntype = ct.get_entity_type(nbid)
                    if ntype == EntityType.BRIDGE:
                        # Bridge neighbor: feeds us if its target is our tile
                        try:
                            bt = ct.get_bridge_target(nbid)
                            if bt is not None and bt.x == tx and bt.y == ty:
                                upstream.add(cd)
                        except Exception:
                            pass
                    elif ntype in (EntityType.CONVEYOR, EntityType.ARMOURED_CONVEYOR, EntityType.SPLITTER):
                        # Cardinal conveyor: feeds us if its output direction points to our tile
                        try:
                            out_dir = ct.get_direction(nbid)
                            if out_dir is not None and out_dir == cd.opposite():
                                upstream.add(cd)
                        except Exception:
                            pass
                # Also check visible bridges anywhere whose target is our tile
                for (bx, by), bcode in self.entity_map.items():
                    if bcode != E_BRIDGE + ENEMY_OFFSET:
                        continue
                    if bx == tx and by == ty:
                        continue
                    bpos = Position(bx, by)
                    if not ct.is_in_vision(bpos):
                        continue
                    bbid = ct.get_tile_building_id(bpos)
                    if bbid is None:
                        continue
                    try:
                        bt = ct.get_bridge_target(bbid)
                        if bt is not None and bt.x == tx and bt.y == ty:
                            upstream.add(tpos.direction_to(bpos))
                    except Exception:
                        pass
                self._oatk_upstream_dirs = upstream
                self._atk_phase = "attacking"
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_target_blocked_count = 0
                print(f"[OA r{ct.get_current_round()} ({px},{py})] phase=attacking, target=({tx},{ty})")
            else:
                te = self.temp_entity_map.get((tx, ty), 0)
                if te != 0:
                    self._atk_target_blocked_count += 1
                    if self._atk_target_blocked_count >= 5:
                        self._atk_protected_tiles.add((tx, ty))
                        self._atk_target = None
                        self._astar_saved = None
                        self._visited_tiles.clear()
                        self._atk_target_blocked_count = 0
                        return
                    return
                else:
                    self._atk_target_blocked_count = 0
                self._attacker_move_toward(ct, tx, ty)

    def _oatk_pick_sentinel_dir(self, ct: Controller, sx, sy, ecx, ecy):
        """Pick the best sentinel facing direction.
        Excludes: direction toward core, direction toward upstream feeder.
        Among remaining, picks the direction whose attack pattern covers the most enemy conveyors."""
        sentinel_pos = Position(sx, sy)
        enemy_conv_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))

        # Direction toward core — exclude this
        dir_to_core = sentinel_pos.direction_to(Position(ecx, ecy))

        # Upstream feeding directions — all directions from which feeders approach
        # Exclude these so the sentinel doesn't shoot its own ammo supply
        excluded = {dir_to_core}
        excluded.update(self._oatk_upstream_dirs)

        # All 8 directions (exclude CENTRE)
        candidates = [d for d in DIRECTIONS if d not in excluded]
        if not candidates:
            candidates = list(DIRECTIONS)  # fallback: use all

        best_dir = candidates[0]
        best_count = -1
        for d in candidates:
            tiles = ct.get_attackable_tiles_from(sentinel_pos, d, EntityType.SENTINEL)
            count = 0
            for t in tiles:
                if self.entity_map.get((t.x, t.y), E_NONE) in enemy_conv_codes:
                    count += 1
            if count > best_count:
                best_count = count
                best_dir = d
        return best_dir

    def _run_outer_attacker(self, ct: Controller):
        """Outer attacker: wait for leader, travel independently, break conveyors at 6-7 tiles."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        rnd = ct.get_current_round()

        if not getattr(self, "_oatk_logged_init", False):
            print(f"[OA r{rnd} ({px},{py})] init, oatk_phase={self._oatk_phase}, atk_phase={getattr(self, '_atk_phase', None)}")
            self._oatk_logged_init = True

        # --- Position-stuck reset: clear A* state if pinned for 10+ rounds ---
        # Skip during wait phase (intentional idle).
        if self._oatk_phase != "wait":
            cur = (px, py)
            if cur == self._stuck_pos:
                self._stuck_count += 1
            else:
                self._stuck_pos = cur
                self._stuck_count = 0
            if self._stuck_count >= 10:
                print(f"[OA r{rnd} ({px},{py})] STUCK>=10 reset astar_saved/visited")
                self._astar_saved = None
                self._visited_tiles.clear()
                self._intermediate_goal = None
                self._stuck_count = 0

        # --- WAIT phase: poll bulletin for leader spawn ---
        if self._oatk_phase == "wait":
            self._oatk_phase_wait(ct)
            return

        # From here on, need enemy core position
        if self.enemy_core_pos is None:
            self._ensure_enemy_core(ct)
        if self.enemy_core_pos is None:
            return

        ecx, ecy = self.enemy_core_pos

        # --- TRAVEL phase: move toward enemy core, stop at ~7 tiles ---
        if self._atk_phase == "travel":
            dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
            if dist_sq <= _OUTER_ARRIVAL_DIST_SQ:
                self._atk_phase = "attack"
                self._intermediate_goal = None
                self._astar_saved = None
                self._visited_tiles.clear()
                print(f"OUTER_ATK: arrived near enemy core (dist²={dist_sq})", file=sys.stderr)
                print(f"[OA r{rnd} ({px},{py})] phase=attack, from=travel, dist_sq={dist_sq}")
            else:
                if self._atk_travel_goal is None:
                    self._atk_travel_goal = self._oatk_find_travel_goal(ct, px, py)
                if self._atk_travel_goal:
                    gx, gy = self._atk_travel_goal
                    if px == gx and py == gy:
                        self._atk_travel_goal = None
                    elif (self.terrain_map.get((gx, gy), 0) in _IMPASSABLE_TERRAIN
                          or self.entity_map.get((gx, gy), 0) in _IMPASSABLE_ENTITIES):
                        self._atk_travel_goal = None
                        self._astar_saved = None
                        self._visited_tiles.clear()
                    else:
                        self._attacker_move_toward(ct, gx, gy)
                else:
                    self._attacker_move_toward(ct, ecx, ecy)
                return

        # --- REACHING CONVEYOR phase ---
        if self._atk_phase == "attack":
            self._oatk_reach_conveyor(ct, px, py, ecx, ecy)
            if self._atk_target is None:
                self._attacker_circle_enemy_core(ct, px, py)
            else:
                self._atk_circle_idx = None
            return

        # --- ATTACKING phase: destroy the enemy conveyor/bridge ---
        if self._atk_phase == "attacking":
            tx, ty = self._atk_target
            enemy_supply_codes = frozenset((
                E_CONVEYOR + ENEMY_OFFSET,
                E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
                E_SPLITTER + ENEMY_OFFSET,
                E_BRIDGE + ENEMY_OFFSET,
            ))
            on_target = (px == tx and py == ty)
            conveyor_here = self.entity_map.get((tx, ty), E_NONE) in enemy_supply_codes

            if not on_target and self._atk_destroyed:
                self._atk_phase = "placing_sentinel"
                print(f"[OA r{rnd} ({px},{py})] phase=placing_sentinel, from=attacking, stepoff=({tx},{ty})")
                return

            if not on_target and not self._atk_destroyed:
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_destroyed = False
                print(f"[OA r{rnd} ({px},{py})] phase=attack, reason=displaced")
                return

            if not conveyor_here and not self._atk_destroyed:
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                print(f"[OA r{rnd} ({px},{py})] phase=attack, reason=conveyor_vanished, target=({tx},{ty})")
                return

            if not conveyor_here and self._atk_destroyed:
                sentinel_ti, _ = ct.get_sentinel_cost()
                ti, _ = ct.get_global_resources()
                if ct.get_action_cooldown() != 0 or ti < sentinel_ti:
                    return  # wait until ready
                self._atk_stepoff_pos = (px, py)
                sentinel_dir = self._oatk_pick_sentinel_dir(ct, px, py, ecx, ecy)
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        sentinel_pos = Position(px, py)
                        if ct.can_build_sentinel(sentinel_pos, sentinel_dir):
                            ct.build_sentinel(sentinel_pos, sentinel_dir)
                            print(f"[OA r{rnd} ({px},{py})] build sentinel=True, at=({sentinel_pos.x},{sentinel_pos.y}), dir={sentinel_dir}")
                            self._trace_upstream_chain(ct, px, py)
                            self._trace_downstream_chain(ct, px, py)
                            self._atk_phase = "attack"
                            self._atk_target = None
                            self._astar_saved = None
                            self._visited_tiles.clear()
                            self._atk_destroyed = False
                            self._atk_stepoff_pos = None
                            self._oatk_upstream_dirs = set()
                            print(f"[OA r{rnd} ({px},{py})] phase=attack, from=attacking, reason=sentinel_placed")
                        else:
                            self._atk_phase = "placing_sentinel"
                            print(f"[OA r{rnd} ({px},{py})] phase=placing_sentinel, reason=cannot_build_same_turn")
                        return
                return

            # Conveyor still here — destroy it
            print(f"[OA r{rnd} ({px},{py})] fire, target=({tx},{ty})")
            self._attacker_destroy_conveyor(ct)
            self._atk_destroyed = True
            return

        # --- PLACING SENTINEL phase ---
        if self._atk_phase == "placing_sentinel":
            sx, sy = self._atk_stepoff_pos
            sentinel_dir = self._oatk_pick_sentinel_dir(ct, sx, sy, ecx, ecy)
            result = self._execute_build(ct, "sentinel", sx, sy, build_dir=sentinel_dir)
            if result is True:
                print(f"[OA r{rnd} ({px},{py})] build sentinel=True, at=({sx},{sy}), dir={sentinel_dir}")
                self._trace_upstream_chain(ct, sx, sy)
                self._trace_downstream_chain(ct, sx, sy)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
                self._oatk_upstream_dirs = set()
                print(f"[OA r{rnd} ({px},{py})] phase=attack, from=placing_sentinel, reason=build_ok")
            elif result is None:
                print(f"[OA r{rnd} ({px},{py})] build sentinel=None, at=({sx},{sy}), dir={sentinel_dir}")
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
                self._oatk_upstream_dirs = set()
                print(f"[OA r{rnd} ({px},{py})] phase=attack, from=placing_sentinel, reason=build_failed")
            return
