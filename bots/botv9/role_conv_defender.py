# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v9 — Conveyor Defender mixin: patrol and defend own conveyor chains."""
from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional
from cambc import Controller, Position

from constants import (
    E_NONE, E_CONVEYOR, E_BRIDGE,
    E_GUNNER, E_SENTINEL, E_BREACH,
    ENEMY_OFFSET,
    _DELTAS,
)
from pathfinding import dbg

# Turret firing ranges (dist²) from spec
_TURRET_RANGE = {
    E_GUNNER + ENEMY_OFFSET: 13,
    E_SENTINEL + ENEMY_OFFSET: 32,
    E_BREACH + ENEMY_OFFSET: 13,
}

# Radius (dist²) to consider a committed threat "still in the area"
_COMMIT_AREA_RADIUS_SQ = 8

# The bot always goes near the harvestor, will reach the harvestor and then scan the surronding
# but for conveyer/bridges goes only until they are in vision, note this
class ConvDefenderMixin:
    """Mixin for conveyor defender role: patrols conveyor lines this bot built.

    Cycles through each line in _cd_lines, walking to every chain/bridge/harvester
    tile before advancing to the next line. Loops forever.
    Scans for threats each round.

    All threat positions are stored as the CONVEYER TILE under threat,
    not the enemy/turret position. This ensures the bot approaches its own
    infrastructure rather than chasing moving enemies.

    State:
        _cd_chain_tiles      — union set of all conveyor tiles across all chains
        _cd_bridge_tiles     — union set of all bridge tiles across all chains
        _cd_lines            — per-chain records: [{"chain_tiles": set, "bridge_tiles": set, "harvester_pos": (x,y)}, ...]
        _cd_patrol_line_idx  — index into _cd_lines for current patrol target
        _cd_patrol_target    — (x, y) tile we're walking toward
        _cd_patrol_visited   — tiles already checked in this line pass
        _cd_threats          — [(x, y, threat_type, priority), ...] rebuilt each round
        _cd_committed_threat — (x, y, threat_type, priority) currently committed to
        _cd_committed_pos    — (x, y) position we're walking toward for the threat
    """

    _cd_chain_tiles: set
    _cd_bridge_tiles: set
    _cd_lines: list
    _cd_patrol_line_idx: int
    _cd_patrol_target: Optional[tuple]
    _cd_patrol_visited: set
    _cd_threats: list
    _cd_committed_threat: Optional[tuple]
    _cd_committed_pos: Optional[tuple]
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    my_team: object

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> object: ...

    # ------------------------------------------------------------------
    # Threat detection
    # ------------------------------------------------------------------

    def _cd_scan_threats(self, ct: Controller):
        """Scan visible chain/bridge tiles for threats. Rebuilds _cd_threats each round.

        All threat positions are the CONVEYER TILE, not the attacker position.

        Threat types (by priority):
          3 "destroyed"          — tile gone from entity_map
          2 "under_attack_bot"   — HP < max, enemy builder bot within dist² ≤ 2
          2 "under_attack_turret"— HP < max, enemy turret in firing range
          1 "enemy_nearby"       — enemy unit within dist² ≤ 2 of chain tile, no damage yet
        """
        self._cd_threats = []
        pos = ct.get_position()
        px, py = pos.x, pos.y

        all_my_tiles = self._cd_chain_tiles | self._cd_bridge_tiles
        damaged_tiles = set()  # tiles already flagged as priority 2/3

        # Pre-compute enemy turrets from nearby buildings (cached, not per-tile)
        enemy_turrets = []
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == self.my_team:
                continue
            bpos = ct.get_position(bid)
            bcode = self.entity_map.get((bpos.x, bpos.y), E_NONE)
            if bcode in _TURRET_RANGE:
                enemy_turrets.append((bpos.x, bpos.y, _TURRET_RANGE[bcode]))

        # --- Pass 1: check each chain/bridge tile in vision ---
        for tx, ty in all_my_tiles:
            if (px - tx) ** 2 + (py - ty) ** 2 > 20:
                continue  # not in vision

            ent = self.entity_map.get((tx, ty), E_NONE)

            # Priority 3: destroyed
            if ent not in (E_CONVEYOR, E_BRIDGE):
                self._cd_threats.append((tx, ty, "destroyed", 3))
                damaged_tiles.add((tx, ty))
                continue

            # Check HP for priority 2
            tile_pos = Position(tx, ty)
            bid = ct.get_tile_building_id(tile_pos)
            if bid is None:
                continue
            hp = ct.get_hp(bid)
            max_hp = ct.get_max_hp(bid)
            if hp >= max_hp:
                continue  # healthy, skip

            # Tile is taking damage — determine source
            damaged_tiles.add((tx, ty))

            # 2a: enemy unit within dist² ≤ 2 of the damaged tile
            found_bot = False
            for dx, dy in _DELTAS:
                nx, ny = tx + dx, ty + dy
                tent = self.temp_entity_map.get((nx, ny), E_NONE)
                if tent >= ENEMY_OFFSET:
                    self._cd_threats.append((tx, ty, "under_attack_bot", 2))
                    found_bot = True
                    break
            if not found_bot:
                tent = self.temp_entity_map.get((tx, ty), E_NONE)
                if tent >= ENEMY_OFFSET:
                    self._cd_threats.append((tx, ty, "under_attack_bot", 2))
                    found_bot = True

            # 2b: enemy turret in firing range (uses cached list)
            if not found_bot:
                found_turret = False
                for etx, ety, fire_range in enemy_turrets:
                    if (etx - tx) ** 2 + (ety - ty) ** 2 <= fire_range:
                        self._cd_threats.append((tx, ty, "under_attack_turret", 2))
                        found_turret = True
                        break
                # Unknown source — still under attack
                if not found_turret:
                    self._cd_threats.append((tx, ty, "under_attack_bot", 2))

        # --- Pass 2: enemy units near chain tiles (priority 1) ---
        # Only flags tiles not already caught as damaged in pass 1.
        # Position stored is the CONVEYER TILE, deduped by tile.
        threatened_tiles = set()
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == self.my_team:
                continue
            epos = ct.get_position(uid)
            ex, ey = epos.x, epos.y
            for tx, ty in all_my_tiles:
                if (tx, ty) in damaged_tiles:
                    continue  # already caught as priority 2/3
                if (tx, ty) in threatened_tiles:
                    continue  # already flagged this tile
                if (ex - tx) ** 2 + (ey - ty) ** 2 <= 2:
                    self._cd_threats.append((tx, ty, "enemy_nearby", 1))
                    threatened_tiles.add((tx, ty))
                    break

        # Sort by priority (highest first)
        self._cd_threats.sort(key=lambda t: -t[3])

        if self._cd_threats:
            dbg(f"[CONV_DEF] round {ct.get_current_round()} threats: {[(t[2], t[0], t[1]) for t in self._cd_threats]}")

    # ------------------------------------------------------------------
    # Threat response
    # ------------------------------------------------------------------

    def _cd_handle_threats(self, ct: Controller, pos: Position, px: int, py: int, map_w: int, map_h: int):
        """Decide which threat to respond to and walk toward it.

        Commit logic:
        - If committed, check if any threat still exists near (dist² ≤ 8) the
          committed position. If so, update to the best threat in that area.
          This handles enemy bots shifting between adjacent conveyer tiles
          without spamming resolved/recommit.
        - If committed threat area is clear, resolve it.
        - Only switch commitment for a strictly higher priority threat elsewhere.
        - If no commitment, pick highest priority (nearest tiebreak).
        """
        # --- Step 1: Check if committed threat is still active in the area ---
        if self._cd_committed_threat is not None:
            ct_x, ct_y = self._cd_committed_threat[0], self._cd_committed_threat[1]
            best_nearby = None
            best_nearby_prio = -1
            best_nearby_dist = float('inf')
            for t in self._cd_threats:
                d = (ct_x - t[0]) ** 2 + (ct_y - t[1]) ** 2
                if d <= _COMMIT_AREA_RADIUS_SQ:
                    if t[3] > best_nearby_prio or (t[3] == best_nearby_prio and d < best_nearby_dist):
                        best_nearby_prio = t[3]
                        best_nearby_dist = d
                        best_nearby = t
            if best_nearby is not None:
                # Threat still in the area — update to best nearby threat
                self._cd_committed_threat = best_nearby
                self._cd_committed_pos = (best_nearby[0], best_nearby[1])
            else:
                # No threat near committed position anymore — resolved
                dbg(f"[CONV_DEF] committed threat area clear, resolved at round {ct.get_current_round()}")
                self._cd_committed_threat = None
                self._cd_committed_pos = None

        # --- Step 2: Pick best overall threat (highest priority, nearest tiebreak) ---
        best = None
        best_prio = -1
        best_dist = float('inf')
        for t in self._cd_threats:
            tx, ty, ttype, tprio = t
            d = (px - tx) ** 2 + (py - ty) ** 2
            if tprio > best_prio or (tprio == best_prio and d < best_dist):
                best_prio = tprio
                best_dist = d
                best = t

        # --- Step 3: Commit or interrupt ---
        if self._cd_committed_threat is not None:
            # Only switch for a strictly higher priority threat
            if best[3] > self._cd_committed_threat[3]:
                dbg(f"[CONV_DEF] switching from {self._cd_committed_threat[2]}(P{self._cd_committed_threat[3]}) to {best[2]}(P{best[3]}) at round {ct.get_current_round()}")
                self._cd_committed_threat = best
                self._cd_committed_pos = (best[0], best[1])
        else:
            self._cd_committed_threat = best
            self._cd_committed_pos = (best[0], best[1])
            dbg(f"[CONV_DEF] committing to {best[2]}(P{best[3]}) at ({best[0]},{best[1]}) round {ct.get_current_round()}")

        # --- Step 4: Walk toward committed threat position ---
        # TODO: actual defense actions (attack enemy, heal conveyor, rebuild) will go here
        tx, ty = self._cd_committed_pos
        if px == tx and py == ty:
            return  # at threat location, defense action will be added later

        nxt = self._astar_harness(px, py, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return
        if nxt is None:
            # Can't reach threat — drop commitment, next round will re-evaluate
            self._cd_committed_threat = None
            self._cd_committed_pos = None
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Patrol target selection
    # ------------------------------------------------------------------

    def _pick_patrol_target(self, px: int, py: int, line: dict) -> Optional[tuple]:
        """Pick the nearest unvisited tile in the current line."""
        all_tiles = line["chain_tiles"] | line["bridge_tiles"]
        if line["harvester_pos"] is not None:
            all_tiles.add(line["harvester_pos"])
        remaining = all_tiles - self._cd_patrol_visited
        if not remaining:
            return None
        best = None
        best_dist = float('inf')
        for tx, ty in remaining:
            d = (px - tx) ** 2 + (py - ty) ** 2
            if d < best_dist:
                best_dist = d
                best = (tx, ty)
        return best

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    def _run_conv_defender(self, ct: Controller):
        if not self._cd_lines:
            return

        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Threat detection (every round, all lines) ---
        self._cd_scan_threats(ct)

        # --- Threat response (interrupts patrol) ---
        if self._cd_threats:
            self._cd_handle_threats(ct, pos, px, py, map_w, map_h)
            return

        # No threats — clear committed state and resume patrol
        if self._cd_committed_threat is not None:
            dbg(f"[CONV_DEF] threat resolved, resuming patrol at round {ct.get_current_round()}")
            self._cd_committed_threat = None
            self._cd_committed_pos = None

        # --- Patrol logic ---

        # Clamp index in case lines changed
        if self._cd_patrol_line_idx >= len(self._cd_lines):
            self._cd_patrol_line_idx = 0

        line = self._cd_lines[self._cd_patrol_line_idx]

        # --- Mark line tiles as visited based on proximity ---
        # Chain/bridge tiles: vision range (dist² ≤ 20)
        # Harvester: walk up close (dist² ≤ 2)
        harvester_pos = line["harvester_pos"]
        for tx, ty in line["chain_tiles"] | line["bridge_tiles"]:
            if (tx, ty) not in self._cd_patrol_visited:
                if (px - tx) ** 2 + (py - ty) ** 2 <= 20:
                    self._cd_patrol_visited.add((tx, ty))
        if harvester_pos is not None and harvester_pos not in self._cd_patrol_visited:
            hx, hy = harvester_pos
            if (px - hx) ** 2 + (py - hy) ** 2 <= 2:
                self._cd_patrol_visited.add(harvester_pos)

        # --- Clear target if already visible ---
        if self._cd_patrol_target is not None:
            tx, ty = self._cd_patrol_target
            if (tx, ty) in self._cd_patrol_visited:
                self._cd_patrol_target = None

        # --- Pick next target if needed ---
        if self._cd_patrol_target is None:
            nxt_target = self._pick_patrol_target(px, py, line)
            if nxt_target is None:
                # All tiles in this line visited — advance to next line
                self._cd_patrol_line_idx = (self._cd_patrol_line_idx + 1) % len(self._cd_lines)
                self._cd_patrol_visited = set()
                dbg(f"[CONV_DEF] switching to line {self._cd_patrol_line_idx} at round {ct.get_current_round()}")
                line = self._cd_lines[self._cd_patrol_line_idx]
                nxt_target = self._pick_patrol_target(px, py, line)
                if nxt_target is None:
                    return
            self._cd_patrol_target = nxt_target

        # --- Walk toward target ---
        tx, ty = self._cd_patrol_target

        nxt = self._astar_harness(px, py, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing across rounds
        if nxt is None:
            # Can't reach this tile — skip it
            self._cd_patrol_visited.add((tx, ty))
            self._cd_patrol_target = None
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
