# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Attack follower mixin: follows the attacker (leader) to enemy base.

Phases:
    1. Detect leader — idle near core, poll bulletin, lock onto leader's unit ID.
    2. Follow leader — aggressively follow leader, fallback to enemy core if lost.
"""

from __future__ import annotations

import sys

from cambc import Controller, EntityType, Position

from constants import (
    ROLE_ATTACKER,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
    _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
)

_DELTAS_8 = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


class AttackFollowerMixin:
    """Mixin for attack follower bots that travel with the leader attacker."""

    def _run_attack_follower(self, ct: Controller):
        """Main entry point for attack follower each round."""
        if self._afol_phase == 1:
            self._afol_phase1_detect_leader(ct)
        elif self._afol_phase == 2:
            self._afol_phase2_follow_leader(ct)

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
                print(f"FOLLOWER: locked leader ID={best_id}", file=sys.stderr)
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

    def _afol_compute_enemy_core(self, ct: Controller):
        """Derive enemy core position from known symmetry (fallback destination)."""
        if self._afol_enemy_core is not None:
            return
        cx, cy = self.core_pos.x, self.core_pos.y
        w, h = ct.get_map_width(), ct.get_map_height()
        sym = self.known_symmetry if self.known_symmetry != 0 else SYM_ROTATION
        if sym == SYM_ROTATION:
            self._afol_enemy_core = (w - 1 - cx, h - 1 - cy)
        elif sym == SYM_VERTICAL:
            self._afol_enemy_core = (cx, h - 1 - cy)
        elif sym == SYM_HORIZONTAL:
            self._afol_enemy_core = (w - 1 - cx, cy)
        else:
            self._afol_enemy_core = (w - 1 - cx, h - 1 - cy)

    def _afol_phase2_follow_leader(self, ct: Controller):
        """Phase 2: aggressively follow the leader. Fallback to enemy core if lost."""
        pos = ct.get_position()
        px, py = pos.x, pos.y

        # Check if leader is visible
        visible_ids = set(ct.get_nearby_units())
        leader_visible = self._afol_leader_id in visible_ids

        if leader_visible:
            leader_pos = ct.get_position(self._afol_leader_id)
            lx, ly = leader_pos.x, leader_pos.y
            self._afol_last_leader_pos = (lx, ly)

            # Debug: green line to leader
            ct.draw_indicator_line(pos, leader_pos, 0, 255, 0)

            dist_sq = (px - lx) ** 2 + (py - ly) ** 2
            if dist_sq <= 2:
                # Adjacent or on top of leader — wait, don't overtake
                return

            # Pick a tile adjacent to leader, prioritizing tiles between follower and leader
            tx, ty = self._afol_pick_behind_leader(ct, px, py, lx, ly)
            self._afol_move_toward(ct, tx, ty)
        else:
            # Leader lost — try last known position, then enemy core
            if self._afol_last_leader_pos is not None:
                lkx, lky = self._afol_last_leader_pos
                dist_sq = (px - lkx) ** 2 + (py - lky) ** 2
                if dist_sq <= 2:
                    # Reached last known pos, leader still not here — clear it, go to enemy core
                    self._afol_last_leader_pos = None
                else:
                    self._afol_move_toward(ct, lkx, lky)
                    return

            # Fallback: head to enemy core
            self._afol_compute_enemy_core(ct)
            if self._afol_enemy_core is not None:
                ex, ey = self._afol_enemy_core
                self._afol_move_toward(ct, ex, ey)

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
        nxt = self._handle_astar_result(nxt, px, py, gx, gy)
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
