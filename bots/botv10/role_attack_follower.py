# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Attack follower mixin: follows the attacker (leader) to enemy base.

Phases:
    1. Detect leader — idle near core, poll bulletin, lock onto leader's unit ID.
    2. Follow leader — follow leader, circle enemy base if lost.
       Transition to phase 3 when leader starts attacking (conveyor HP drops or leader
       stationary on conveyor for 5 turns).
    3. Attack — role-specific:
       - AMBUSH: place barriers on tiles adjacent to enemy core to block enemy inside.
       - SUPPORT: heal leader (priority) and ambush bots, stay near leader.
"""

from __future__ import annotations

import sys

from cambc import Controller, EntityType, Position

from constants import (
    ROLE_ATTACKER, ROLE_ATTACK_AMBUSH, ROLE_ATTACK_SUPPORT,
    _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    _DIRECTION_TO_DELTA, _CARDINAL_DELTAS,
    ENEMY_OFFSET, E_NONE, E_ROAD, E_BARRIER,
    E_CONVEYOR, E_ARMOURED_CONVEYOR, E_SPLITTER, E_BRIDGE,
    E_GUNNER, E_LAUNCHER,
    DIRECTIONS,
)

_ENEMY_SUPPLY_CODES = frozenset((
    E_CONVEYOR + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_SPLITTER + ENEMY_OFFSET,
    E_BRIDGE + ENEMY_OFFSET,
))

LEADER_STILL_THRESHOLD = 5  # rounds leader stationary on conveyor before assuming attack begun

# Entities we can clear to place a launcher, with priority (lower = preferred)
_LAUNCHER_CLEARABLE = {
    E_NONE: 0,
    E_ROAD: 1,
    E_ROAD + ENEMY_OFFSET: 2,
    E_CONVEYOR + ENEMY_OFFSET: 3,
    E_SPLITTER + ENEMY_OFFSET: 3,
    E_BRIDGE + ENEMY_OFFSET: 3,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET: 4,
}

_DELTAS_8 = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


class AttackFollowerMixin:
    """Mixin for attack follower bots that travel with the leader attacker."""

    def _run_attack_follower(self, ct: Controller):
        """Main entry point for attack follower each round."""
        if self._afol_phase == 1:
            self._afol_phase1_detect_leader(ct)
        elif self._afol_phase == 2:
            self._afol_phase2_follow_leader(ct)
        elif self._afol_phase == 3:
            if self.role == ROLE_ATTACK_AMBUSH:
                self._afol_phase3_ambush(ct)
            elif self.role == ROLE_ATTACK_SUPPORT:
                self._afol_phase3_support(ct)

    # ------------------------------------------------------------------
    # Phase 1: Detect leader
    # ------------------------------------------------------------------

    def _afol_scan_all_visible(self, ct: Controller):
        """Scan entire vision radius. Returns (core_bots, all_bots) where
        core_bots = friendly builder bot IDs on the 9 core tiles (dist² ≤ 2),
        all_bots = every friendly builder bot ID in vision."""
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

    def _afol_phase1_detect_leader(self, ct: Controller):
        """Phase 1: poll bulletin and scan to identify the leader.

        Every round we track ALL friendly builder bots in our full vision radius
        so we never mistake a returning harvester for the freshly spawned leader.

        Flow:
        1. Each round, scan full vision and record every friendly bot ID.
        2. When bulletin shows ROLE_ATTACKER, set _afol_leader_spawning flag.
        3. Next round, scan core tiles for new bot AND full vision for roaming bots.
           Diff core-tile bots against all known IDs — new bot is the leader.
        4. Store leader ID, advance to phase 2.
        """
        my_team = ct.get_team()
        core_bots, all_visible = self._afol_scan_all_visible(ct)

        if self._afol_leader_spawning:
            # Re-check bulletin — core may have overwritten with a different role
            # (e.g. defender spawned due to enemy detection)
            if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
                bid = ct.get_tile_building_id(self.bulletin_tile)
                if bid is not None:
                    if (ct.get_entity_type(bid) == EntityType.MARKER
                            and ct.get_team(bid) == my_team):
                        value = ct.get_marker_value(bid)
                        role = value & 0b1111
                        if role != ROLE_ATTACKER:
                            # Bulletin changed — abort leader detection
                            self._afol_leader_spawning = False
                            self._afol_known_bots |= all_visible
                            #print(f"FOLLOWER: bulletin changed to role={role}, aborting leader detect", file=sys.stderr)
                            return

            # Diff BEFORE updating known set — otherwise the leader gets added and the diff is empty
            new_bots = core_bots - self._afol_known_bots
            # Now track all visible bots (including the leader)
            self._afol_known_bots |= all_visible
            if new_bots:
                best_id = None
                best_dist = float('inf')
                for uid in new_bots:
                    d = self.core_pos.distance_squared(ct.get_position(uid))
                    if d < best_dist:
                        best_dist = d
                        best_id = uid
                self._afol_leader_id = best_id
                self._afol_leader_spawning = False
                self._afol_known_bots.add(best_id)
                self._afol_phase = 2  # advance to next phase
                #print(f"FOLLOWER: locked leader ID={best_id}", file=sys.stderr)
                ct.draw_indicator_dot(ct.get_position(), 255, 0, 0)
            return

        # Check bulletin for ROLE_ATTACKER
        if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                if (ct.get_entity_type(bid) == EntityType.MARKER
                        and ct.get_team(bid) == my_team):
                    value = ct.get_marker_value(bid)
                    role = value & 0b1111
                    if role == ROLE_ATTACKER:
                        self._afol_leader_spawning = True
                        print("FOLLOWER: bulletin shows ATTACKER, leader spawning next round", file=sys.stderr)
                        # Still track all visible bots this round
                        self._afol_known_bots |= all_visible
                        return

        # Normal round — track every friendly bot in vision
        self._afol_known_bots |= all_visible

    # ------------------------------------------------------------------
    # Phase 2: Follow leader
    # ------------------------------------------------------------------

    def _afol_check_attack_begun(self, ct: Controller):
        """Check if leader has started attacking an enemy conveyor.
        Returns True if attack detected (HP decreased or leader stationary on conveyor for 5 turns)."""
        if self._afol_leader_id is None:
            return False

        visible_ids = set(ct.get_nearby_units())
        if self._afol_leader_id not in visible_ids:
            return False

        leader_pos = ct.get_position(self._afol_leader_id)
        lx, ly = leader_pos.x, leader_pos.y

        # Check if leader is standing on an enemy conveyor/supply building
        leader_on_conv = self.entity_map.get((lx, ly), 0) in _ENEMY_SUPPLY_CODES

        if not leader_on_conv:
            # Leader not on a conveyor — reset tracking
            self._afol_leader_still_count = 0
            self._afol_tracked_conv_id = None
            self._afol_tracked_conv_hp = None
            return False

        # Leader IS on an enemy conveyor — get the building ID and HP
        conv_pos = Position(lx, ly)
        bid = ct.get_tile_building_id(conv_pos)
        if bid is None:
            # Conveyor might already be destroyed
            self._afol_leader_still_count = 0
            self._afol_tracked_conv_id = None
            self._afol_tracked_conv_hp = None
            return False

        current_hp = ct.get_hp(bid)

        # Check 1: HP decreased since last check — leader is attacking
        if self._afol_tracked_conv_id == bid and self._afol_tracked_conv_hp is not None:
            if current_hp < self._afol_tracked_conv_hp:
                return True

        # Check 2: leader stationary on same conveyor — count still turns
        if self._afol_last_leader_pos == (lx, ly) and self._afol_tracked_conv_id == bid:
            self._afol_leader_still_count += 1
        else:
            self._afol_leader_still_count = 1  # first turn on this tile/conveyor

        # Update tracking
        self._afol_tracked_conv_id = bid
        self._afol_tracked_conv_hp = current_hp

        if self._afol_leader_still_count >= LEADER_STILL_THRESHOLD:
            return True

        return False

    def _afol_phase2_follow_leader(self, ct: Controller):
        """Phase 2: follow the leader. Circle enemy base if leader lost.
        Transition to phase 3 when leader starts attacking an enemy conveyor."""
        pos = ct.get_position()
        px, py = pos.x, pos.y

        # --- Check if attack has begun ---
        if self._afol_check_attack_begun(ct):
            self._afol_phase = 3
            self._astar_saved = None
            self._ensure_enemy_core(ct)
            role_name = "AMBUSH" if self.role == ROLE_ATTACK_AMBUSH else "SUPPORT"
            #print(f"FOLLOWER ({role_name}): attack begun detected!", file=sys.stderr)
            ct.draw_indicator_dot(pos, 255, 0, 255)  # magenta dot = attack detected
            return

        # --- Follow or find leader ---
        visible_ids = set(ct.get_nearby_units())
        leader_visible = self._afol_leader_id in visible_ids

        if leader_visible:
            leader_pos = ct.get_position(self._afol_leader_id)
            lx, ly = leader_pos.x, leader_pos.y
            self._afol_last_leader_pos = (lx, ly)
            self._afol_circle_idx = None  # reset circling since we found leader

            ct.draw_indicator_line(pos, leader_pos, 0, 255, 0)

            # Support: heal damaged allies while following
            if self.role == ROLE_ATTACK_SUPPORT:
                heal_id, heal_pos = self._afol_find_heal_target(ct)
                if heal_id is not None:
                    if ct.can_heal(heal_pos):
                        ct.heal(heal_pos)
                        # Still move toward leader after healing
                    else:
                        # Out of range — move toward heal target
                        self._afol_move_toward(ct, heal_pos.x, heal_pos.y)
                        return

            dist_sq = (px - lx) ** 2 + (py - ly) ** 2
            if dist_sq <= 2:
                return

            tx, ty = self._afol_pick_behind_leader(ct, px, py, lx, ly)
            self._afol_move_toward(ct, tx, ty)
        else:
            # Leader lost — go to last known pos, then circle enemy base to find him
            if self._afol_last_leader_pos is not None:
                lkx, lky = self._afol_last_leader_pos
                dist_sq = (px - lkx) ** 2 + (py - lky) ** 2
                if dist_sq <= 2:
                    self._afol_last_leader_pos = None
                else:
                    self._afol_move_toward(ct, lkx, lky)
                    return

            # Circle around enemy base to search for leader
            self._ensure_enemy_core(ct)
            if self.enemy_core_pos is not None:
                self._afol_circle_enemy_base(ct, px, py)

    def _afol_pick_behind_leader(self, ct: Controller, px, py, lx, ly):
        """Pick the best tile adjacent to leader (dist² ≤ 2) for the follower to stand on.
        Prioritizes tiles between the follower and the leader (behind the leader
        from the follower's perspective), sorted by distance to follower."""
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        candidates = []
        for dx, dy in _DELTAS_8:
            nx, ny = lx + dx, ly + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            # Skip impassable tiles
            if self.terrain_map.get((nx, ny), 0) in _IMPASSABLE_TERRAIN:
                continue
            if self.entity_map.get((nx, ny), 0) in _IMPASSABLE_ENTITIES:
                continue
            # Skip tiles occupied by other bots (followers, etc.)
            if self.temp_entity_map.get((nx, ny), 0) != 0:
                continue
            dist_to_follower = (px - nx) ** 2 + (py - ny) ** 2
            candidates.append((dist_to_follower, nx, ny))

        if not candidates:
            # No passable adjacent tile — just target leader directly (A* will handle it)
            return (lx, ly)

        # Sort by distance to follower — closest first (naturally behind the leader)
        candidates.sort()
        return (candidates[0][1], candidates[0][2])

    def _afol_circle_enemy_base(self, ct: Controller, px, py):
        """Circle around the enemy core to search for the leader.
        Uses waypoints at roughly dist²=9-25 from the enemy core, rotating clockwise."""
        ecx, ecy = self.enemy_core_pos
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        offsets = [
            (4, 0), (3, 3), (0, 4), (-3, 3),
            (-4, 0), (-3, -3), (0, -4), (3, -3),
        ]

        waypoints = []
        for dx, dy in offsets:
            wx, wy = ecx + dx, ecy + dy
            if 0 <= wx < map_w and 0 <= wy < map_h:
                if self.terrain_map.get((wx, wy), 0) not in _IMPASSABLE_TERRAIN:
                    if self.entity_map.get((wx, wy), 0) not in _IMPASSABLE_ENTITIES:
                        waypoints.append((wx, wy))

        if not waypoints:
            self._afol_move_toward(ct, ecx, ecy)
            return

        if self._afol_circle_idx is None:
            best_idx = 0
            best_dist = float('inf')
            for i, (wx, wy) in enumerate(waypoints):
                d = (px - wx) ** 2 + (py - wy) ** 2
                if d < best_dist:
                    best_dist = d
                    best_idx = i
            self._afol_circle_idx = best_idx

        if self._afol_circle_idx >= len(waypoints):
            self._afol_circle_idx = 0

        wx, wy = waypoints[self._afol_circle_idx]

        ct.draw_indicator_line(ct.get_position(), Position(wx, wy), 255, 128, 0)

        dist_sq = (px - wx) ** 2 + (py - wy) ** 2
        if dist_sq <= 4:
            self._afol_circle_idx = (self._afol_circle_idx + 1) % len(waypoints)
            self._astar_saved = None
            wx, wy = waypoints[self._afol_circle_idx]

        self._afol_move_toward(ct, wx, wy)

    def _afol_move_toward(self, ct: Controller, gx, gy):
        """Move toward (gx, gy) using A* with intermediate waypoints. Build roads to keep pace."""
        self._debug_goal = (gx, gy)
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is None or nxt is False:
            return
        nx, ny = nxt
        move_pos = Position(nx, ny)
        move_dir = pos.direction_to(move_pos)
        # Build road so we can move immediately
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Phase 3: Ambush — pick best barrier target and navigate to it
    # ------------------------------------------------------------------

    def _afol_pick_ambush_target(self, ct: Controller, px, py, ecx, ecy):
        """Pick the best barrier target from the ring around the 3x3 enemy core.
        Returns (tx, ty) or None."""
        core_tiles = set()
        for cdx in range(-1, 2):
            for cdy in range(-1, 2):
                core_tiles.add((ecx + cdx, ecy + cdy))

        ring_tiles = set()
        for (cx, cy) in core_tiles:
            for dx, dy in _DELTAS_8:
                nx, ny = cx + dx, cy + dy
                if (nx, ny) not in core_tiles:
                    ring_tiles.add((nx, ny))

        candidates = []
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        e_get = self.entity_map.get
        t_get = self.terrain_map.get
        te_get = self.temp_entity_map.get

        for tx, ty in ring_tiles:
            if tx < 0 or tx >= map_w or ty < 0 or ty >= map_h:
                continue
            if t_get((tx, ty), 0) in _IMPASSABLE_TERRAIN:
                continue
            ecode = e_get((tx, ty), E_NONE)
            if ecode == E_BARRIER or ecode == E_BARRIER + ENEMY_OFFSET:
                continue
            if ecode in _IMPASSABLE_ENTITIES:
                continue
            if te_get((tx, ty), 0) != 0:
                continue

            if ecode == E_NONE:
                prio = 0
            elif ecode == E_ROAD or ecode == E_ROAD + ENEMY_OFFSET:
                prio = 1
            elif ecode in _ENEMY_SUPPLY_CODES:
                prio = 3
            else:
                prio = 2

            dist_sq = (px - tx) ** 2 + (py - ty) ** 2
            candidates.append((prio, dist_sq, tx, ty))

        if not candidates:
            return None

        candidates.sort()
        _, _, tx, ty = candidates[0]
        return (tx, ty)

    def _afol_phase3_ambush(self, ct: Controller):
        """Phase 3 (ambush): lock onto a target, go to it, destroy if needed,
        step off, place barrier, then pick next target.

        _afol_ambush_destroying acts as a lock — while True, the bot stays
        committed to its current target and will not re-pick."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        ecx, ecy = self.enemy_core_pos

        # --- Validate current target if locked ---
        if self._afol_ambush_destroying and self._afol_ambush_target is not None:
            atx, aty = self._afol_ambush_target
            ecode = self.entity_map.get((atx, aty), E_NONE)
            if ecode == E_BARRIER or ecode == E_BARRIER + ENEMY_OFFSET:
                # Already barriered
                self._afol_ambush_destroying = False
                self._afol_ambush_target = None
                self._astar_saved = None
            elif ecode in _IMPASSABLE_ENTITIES:
                # Became impassable (turret, etc.)
                self._afol_ambush_destroying = False
                self._afol_ambush_target = None
                self._astar_saved = None
            elif self.temp_entity_map.get((atx, aty), 0) != 0:
                # Bot (friendly or enemy) is occupying the tile — release and re-pick
                if not (px == atx and py == aty):  # unless WE are the one on it
                    self._afol_ambush_destroying = False
                    self._afol_ambush_target = None
                    self._astar_saved = None

        # --- Pick a new target only when not locked ---
        if not self._afol_ambush_destroying:
            result = self._afol_pick_ambush_target(ct, px, py, ecx, ecy)
            if result is None:
                #print(f"AMBUSH: no targets left around ({ecx},{ecy})", file=sys.stderr)
                return
            self._afol_ambush_target = result
            self._afol_ambush_destroying = True
            self._astar_saved = None
            #print(f"AMBUSH: locked target ({result[0]},{result[1]})", file=sys.stderr)

        atx, aty = self._afol_ambush_target
        target_pos = Position(atx, aty)

        ct.draw_indicator_line(pos, target_pos, 255, 0, 0)
        ct.draw_indicator_dot(target_pos, 255, 0, 0)

        on_target = (px == atx and py == aty)

        # --- ON the target tile ---
        if on_target:
            bid = ct.get_tile_building_id(pos)
            if bid is not None:
                # Building still here — destroy it
                if ct.can_fire(pos):
                    ct.fire(pos)
                    #print(f"AMBUSH: destroying at ({atx},{aty})", file=sys.stderr)
                return
            # Tile is clear — wait until we can afford barrier before stepping off
            barrier_ti, _ = ct.get_barrier_cost()
            ti, _ = ct.get_global_resources()
            if ct.get_action_cooldown() != 0 or ti < barrier_ti:
                return  # wait until ready
            for d in DIRECTIONS:
                if ct.can_move(d):
                    ct.move(d)
                    return
            return  # can't move, retry next round

        # --- Adjacent or nearby: try to build barrier ---
        if ct.can_build_barrier(target_pos):
            ct.build_barrier(target_pos)
            #print(f"AMBUSH: placed barrier at ({atx},{aty})", file=sys.stderr)
            self._afol_ambush_destroying = False  # unlock, pick next
            self._afol_ambush_target = None
            self._astar_saved = None
            return

        # --- Navigate onto the target tile ---
        # When adjacent, build road + direct move to avoid A* edge cases
        dist_sq = (px - atx) ** 2 + (py - aty) ** 2
        if dist_sq <= 2:
            move_dir = pos.direction_to(target_pos)
            if ct.can_build_road(target_pos):
                ct.build_road(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        self._afol_move_toward(ct, atx, aty)

    # ------------------------------------------------------------------
    # Phase 3: Support — heal leader and ambush bots
    # ------------------------------------------------------------------

    def _afol_find_heal_target(self, ct: Controller):
        """Find the best heal target among leader and friendly attack bots.
        Returns (unit_id, position) of the most damaged ally, leader prioritized.
        Returns (None, None) if nobody needs healing."""
        my_team = ct.get_team()
        candidates = []  # (priority, missing_hp, unit_id, pos)

        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                continue
            if ct.get_entity_type(uid) != EntityType.BUILDER_BOT:
                continue
            hp = ct.get_hp(uid)
            max_hp = ct.get_max_hp(uid)
            if hp >= max_hp:
                continue
            missing = max_hp - hp
            # Leader gets priority 0, everyone else gets priority 1
            prio = 0 if uid == self._afol_leader_id else 1
            candidates.append((prio, -missing, uid, ct.get_position(uid)))

        if not candidates:
            return None, None
        candidates.sort()
        return candidates[0][2], candidates[0][3]

    def _afol_find_worst_ambush(self, ct: Controller, px, py):
        """Find the most damaged friendly builder bot in vision that is not the leader
        and not ourselves. Returns (uid, pos, hp) or (None, None, None)."""
        my_team = ct.get_team()
        worst_id = None
        worst_hp = 999
        worst_pos = None
        for uid in ct.get_nearby_units():
            if uid == self._afol_leader_id:
                continue
            if ct.get_team(uid) != my_team:
                continue
            if ct.get_entity_type(uid) != EntityType.BUILDER_BOT:
                continue
            upos = ct.get_position(uid)
            if upos.x == px and upos.y == py:
                continue  # skip self
            uhp = ct.get_hp(uid)
            if uhp < worst_hp:
                worst_hp = uhp
                worst_id = uid
                worst_pos = upos
        if worst_id is None:
            return None, None, None
        return worst_id, worst_pos, worst_hp

    def _afol_trace_gunner_upstream(self, ct: Controller, lx, ly):
        """Find enemy conveyor tiles feeding our gunners or the leader's position.
        Returns set of (x, y) tiles that must NOT have launchers built on them."""
        no_build = set()
        my_team = ct.get_team()
        enemy_conv_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
        ))

        # Collect BFS seed tiles: friendly gunner positions + leader position
        seeds = [(lx, ly)]
        for bid in ct.get_nearby_buildings():
            if ct.get_entity_type(bid) != EntityType.GUNNER:
                continue
            if ct.get_team(bid) != my_team:
                continue
            gpos = ct.get_position(bid)
            seeds.append((gpos.x, gpos.y))

        # BFS upstream from each seed
        for sx, sy in seeds:
            queue = [(sx, sy)]
            visited = {(sx, sy)}
            count = 0
            while queue and count < 20:
                cx, cy = queue.pop(0)
                for dx, dy in ((0, -1), (0, 1), (1, 0), (-1, 0)):
                    nx, ny = cx + dx, cy + dy
                    if (nx, ny) in visited:
                        continue
                    if self.entity_map.get((nx, ny), E_NONE) not in enemy_conv_codes:
                        continue
                    npos = Position(nx, ny)
                    if not ct.is_in_vision(npos):
                        continue
                    nbid = ct.get_tile_building_id(npos)
                    if nbid is None:
                        continue
                    # Verify it's actually a conveyor-type before getting direction
                    nbtype = ct.get_entity_type(nbid)
                    if nbtype not in (EntityType.CONVEYOR, EntityType.ARMOURED_CONVEYOR, EntityType.SPLITTER):
                        continue
                    direction = ct.get_direction(nbid)
                    delta = _DIRECTION_TO_DELTA.get(direction)
                    if delta is None:
                        continue
                    # This conveyor outputs to (cx, cy) — it feeds our infrastructure
                    out_x, out_y = nx + delta[0], ny + delta[1]
                    if out_x == cx and out_y == cy:
                        visited.add((nx, ny))
                        no_build.add((nx, ny))
                        queue.append((nx, ny))
                        count += 1
        return no_build

    def _afol_pick_launcher_tile(self, ct: Controller, px, py, lx, ly):
        """Pick best tile for launcher placement near leader.
        Ring 1: adjacent to leader (dist²≤2). Ring 2: second ring (2 < dist² ≤ 8).
        Prefers empty tiles, then friendly roads, then enemy buildings.
        Skips: walls, impassable entities, upstream chain tiles, tiles with bots.
        Returns (x, y) or None."""
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        no_build = self._afol_no_launcher_tiles or set()

        ring1 = []
        ring2 = []

        for dx in range(-3, 4):
            for dy in range(-3, 4):
                if dx == 0 and dy == 0:
                    continue
                dist_leader = dx * dx + dy * dy
                if dist_leader > 8:
                    continue
                nx, ny = lx + dx, ly + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                if self.terrain_map.get((nx, ny), 0) in _IMPASSABLE_TERRAIN:
                    continue
                if (nx, ny) in no_build:
                    continue
                # Skip tiles occupied by other bots (but allow our own position)
                if self.temp_entity_map.get((nx, ny), 0) != 0:
                    if not (nx == px and ny == py):
                        continue
                ecode = self.entity_map.get((nx, ny), E_NONE)
                # Only consider tiles we can clear
                if ecode not in _LAUNCHER_CLEARABLE:
                    continue
                # Skip tiles cardinally adjacent to an existing launcher
                adj_launcher = False
                for cdx, cdy in _CARDINAL_DELTAS:
                    adj_ecode = self.entity_map.get((nx + cdx, ny + cdy), E_NONE)
                    if adj_ecode == E_LAUNCHER or adj_ecode == E_LAUNCHER + ENEMY_OFFSET:
                        adj_launcher = True
                        break
                if adj_launcher:
                    continue

                prio = _LAUNCHER_CLEARABLE[ecode]
                dist_me = (px - nx) ** 2 + (py - ny) ** 2
                # Don't pick tiles too far from us — max dist² = 8
                if dist_me > 8:
                    continue

                if dist_leader <= 2:
                    ring1.append((prio, dist_me, nx, ny))
                else:
                    ring2.append((prio, dist_me, nx, ny))

        for ring in (ring1, ring2):
            if ring:
                ring.sort()
                return (ring[0][2], ring[0][3])
        return None

    def _afol_phase3_support(self, ct: Controller):
        """Phase 3 (support): decision tree based on leader and ambush HP.
        Leader HP < 32  → heal leader (top priority, drop everything)
        Leader HP >= 32 → check ambush bots:
            ambush visible, HP >= 36 → build launcher (TODO)
            ambush visible, HP < 36  → heal ambush bot
            no ambush visible        → stay near leader
        Leader dead → heal anyone nearby, circle enemy base."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        visible_ids = set(ct.get_nearby_units())

        # --- Detect leader death ---
        if not self._afol_leader_dead:
            if self._afol_leader_id in visible_ids:
                self._afol_leader_unseen = 0
            else:
                self._afol_leader_unseen += 1
                if self._afol_leader_unseen >= 10:
                    self._afol_leader_dead = True
                    self._afol_leader_id = None
                    print(f"SUPPORT: leader presumed dead (unseen {self._afol_leader_unseen} rounds)", file=sys.stderr)

        # --- Leader dead: heal any friendlies, circle enemy base ---
        if self._afol_leader_dead:
            heal_id, heal_pos = self._afol_find_heal_target(ct)
            if heal_id is not None:
                if ct.can_heal(heal_pos):
                    ct.heal(heal_pos)
                    return
                self._afol_move_toward(ct, heal_pos.x, heal_pos.y)
                return
            self._ensure_enemy_core(ct)
            if self.enemy_core_pos is not None:
                self._afol_circle_enemy_base(ct, px, py)
            return

        # --- Leader alive: check visibility ---
        leader_visible = self._afol_leader_id in visible_ids

        if leader_visible:
            leader_hp = ct.get_hp(self._afol_leader_id)
            leader_pos = ct.get_position(self._afol_leader_id)
            lx, ly = leader_pos.x, leader_pos.y
            self._afol_last_leader_pos = (lx, ly)

            # --- Branch A: Leader HP < 32 → HEAL LEADER ---
            if leader_hp < 32:
                ct.draw_indicator_line(pos, leader_pos, 0, 255, 0)
                if ct.can_heal(leader_pos):
                    ct.heal(leader_pos)
                    return
                # Not in range — beeline to leader
                self._afol_move_toward(ct, lx, ly)
                return

            # --- Branch B: Leader HP >= 32 → check ambush bots ---
            amb_id, amb_pos, amb_hp = self._afol_find_worst_ambush(ct, px, py)

            if amb_id is not None and amb_hp >= 36:
                # --- Branch B1: Ambush healthy → LAUNCHER MODE ---
                print(f"SUPPORT: launcher mode — leader HP={leader_hp}, ambush HP={amb_hp}, pos=({px},{py})", file=sys.stderr)

                # Only validate when locked — don't re-pick for a "better" tile
                if self._afol_launcher_locked and self._afol_launcher_target is not None:
                    atx, aty = self._afol_launcher_target
                    ecode = self.entity_map.get((atx, aty), E_NONE)
                    te = self.temp_entity_map.get((atx, aty), 0)
                    # Invalidate ONLY if tile became truly unusable:
                    # - impassable entity built there (turret, harvester, etc.)
                    # - another bot sitting on it (not us)
                    # - leader moved onto it (reserved for gunner)
                    if (ecode in _IMPASSABLE_ENTITIES
                            or (te != 0 and not (atx == px and aty == py))
                            or (atx == lx and aty == ly)):
                        print(f"SUPPORT: launcher target ({atx},{aty}) invalidated (ecode={ecode}, te={te})", file=sys.stderr)
                        self._afol_launcher_target = None
                        self._afol_launcher_locked = False

                # Pick a new target only when not locked
                if not self._afol_launcher_locked:
                    self._afol_no_launcher_tiles = self._afol_trace_gunner_upstream(ct, lx, ly)
                    # Leader's tile is reserved for gunner placement — never build launcher there
                    self._afol_no_launcher_tiles.add((lx, ly))
                    self._afol_launcher_target = self._afol_pick_launcher_tile(ct, px, py, lx, ly)
                    if self._afol_launcher_target is None:
                        print(f"SUPPORT: no valid launcher tile near leader ({lx},{ly})", file=sys.stderr)
                        dist_sq = (px - lx) ** 2 + (py - ly) ** 2
                        if dist_sq <= 2:
                            return
                        tx, ty = self._afol_pick_behind_leader(ct, px, py, lx, ly)
                        self._afol_move_toward(ct, tx, ty)
                        return
                    self._afol_launcher_locked = True
                    print(f"SUPPORT: LOCKED launcher tile ({self._afol_launcher_target[0]},{self._afol_launcher_target[1]})", file=sys.stderr)

                atx, aty = self._afol_launcher_target
                target_pos = Position(atx, aty)
                dist_sq = (px - atx) ** 2 + (py - aty) ** 2
                on_target = (px == atx and py == aty)

                ct.draw_indicator_dot(target_pos, 255, 165, 0)  # orange

                # --- Step 1: ON the target tile ---
                if on_target:
                    bid = ct.get_tile_building_id(pos)
                    if bid is not None:
                        if ct.get_team(bid) == ct.get_team():
                            # Friendly building — step off first, destroy from adjacent next turn
                            for d in DIRECTIONS:
                                if ct.can_move(d):
                                    ct.move(d)
                                    return
                            return
                        # Enemy building — fire to destroy
                        print(f"SUPPORT: on target ({atx},{aty}), firing at enemy building", file=sys.stderr)
                        if ct.can_fire(pos):
                            ct.fire(pos)
                        return
                    # Tile is clear — wait until we can afford launcher before stepping off
                    launcher_ti, _ = ct.get_launcher_cost()
                    ti, _ = ct.get_global_resources()
                    if ct.get_action_cooldown() != 0 or ti < launcher_ti:
                        return  # wait until ready
                    for d in DIRECTIONS:
                        step_pos = pos.add(d)
                        if ct.can_build_road(step_pos):
                            ct.build_road(step_pos)
                        if ct.can_move(d):
                            ct.move(d)
                            return
                    return  # stuck, retry

                # --- Step 2: Try to build launcher from current position ---
                if ct.can_build_launcher(target_pos):
                    ct.build_launcher(target_pos)
                    print(f"SUPPORT: placed launcher at ({atx},{aty})", file=sys.stderr)
                    self._afol_launcher_target = None
                    self._afol_launcher_locked = False
                    return

                # --- Step 3: Try to destroy friendly building from adjacent ---
                if dist_sq <= 2:
                    if ct.can_destroy(target_pos):
                        ct.destroy(target_pos)
                        return

                # --- Step 4: Navigate onto target (to fire at enemy building) ---
                if dist_sq <= 2:
                    move_dir = pos.direction_to(target_pos)
                    if ct.can_build_road(target_pos):
                        ct.build_road(target_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                    return

                # --- Step 5: Far — A* navigate closer ---
                print(f"SUPPORT: navigating to launcher target ({atx},{aty}), dist²={dist_sq}", file=sys.stderr)
                self._afol_move_toward(ct, atx, aty)
                return

            if amb_id is not None and amb_hp < 36:
                # --- Branch B2: Ambush hurt → HEAL AMBUSH ---
                ct.draw_indicator_line(pos, amb_pos, 0, 200, 0)
                if ct.can_heal(amb_pos):
                    ct.heal(amb_pos)
                    return
                self._afol_move_toward(ct, amb_pos.x, amb_pos.y)
                return

            # --- Branch B3: No ambush visible → stay near leader ---
            dist_sq = (px - lx) ** 2 + (py - ly) ** 2
            if dist_sq <= 2:
                return
            tx, ty = self._afol_pick_behind_leader(ct, px, py, lx, ly)
            self._afol_move_toward(ct, tx, ty)
            return

        # --- Leader not visible — go to last known pos or circle ---
        if self._afol_last_leader_pos is not None:
            lkx, lky = self._afol_last_leader_pos
            dist_sq = (px - lkx) ** 2 + (py - lky) ** 2
            if dist_sq <= 2:
                self._afol_last_leader_pos = None
            else:
                self._afol_move_toward(ct, lkx, lky)
                return
        self._ensure_enemy_core(ct)
        if self.enemy_core_pos is not None:
            self._afol_circle_enemy_base(ct, px, py)
