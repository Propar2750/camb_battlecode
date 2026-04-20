# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Defender mixin: healer role spawned on-demand when core sees enemies.

The defender is a builder bot whose job is to keep friendly entities alive near
the core. It's spawned by CoreMixin._refresh_spawn_queue when the core detects
enemy units; MAX_DEFENDERS=3, scaled to threat count.

Also used OPPORTUNISTICALLY by harvester roles: harvester / harvester_ax see a
damaged friendly within dist²<=13 → set self._def_phase and delegate to
DefenderMixin._run_defender for that round. So this mixin's API is NOT
role_defender-exclusive.

Phases (self._def_phase):
    None        — idle; scan for damaged or attacked friendly, transition to
                  "heal" or "heal_walk".
    "heal"      — in range (dist²<=2); heal + step adjacent so we don't sit still.
    "heal_walk" — walking toward target; re-plan via A*. If target out of vision,
                  keep walking toward last known position.
    "chase"     — (reserved; unused in current code).

Public API (DefenderMixin):
    _run_defender(ct)                        — role dispatch entry.
    _find_damaged_friendly(ct)               — closest building/unit with HP<max.
    _find_attacked_friendly(ct)              — friendly building near any enemy.
    _defender_walk_toward(ct, tx, ty)        — A* walk with road-building;
                                               fallback to direction_to on None.
                                               Clears _visited_tiles so goals
                                               near visited tiles are reachable.
    _defender_shuffle_step(ct, tx, ty)       — random adjacent step within
                                               heal range, used while healing.

State on self:
    self._def_phase, self._def_heal_target.

Interactions:
    - Calls _astar_harness (navigation.py) for pathfinding.
    - Called from main.run() when role==ROLE_DEFENDER, and inlined from
      _run_harvester/_run_harvester_ax for opportunistic heals.
"""
from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional
import math
import random

from cambc import Controller, Direction, EntityType, Position

from constants import (
    DIRECTIONS,
    T_WALL,
    _IMPASSABLE_ENTITIES,
    DEFENDER_MAX_CORE_DIST_SQ,
)


class DefenderMixin:
    """Mixin for defender role — spawned on-demand when core detects enemies.

    Responsibilities: walks to and heals the closest damaged friendly entity.
    Also exposes helpers (`_find_damaged_friendly`, `_defender_walk_toward`,
    `_defender_shuffle_step`) that other mixins (harvester, offensive defense,
    conveyor attack guardian, marker guard) reuse for opportunistic healing.

    State: _def_phase ("heal" | "heal_walk" | None), _def_heal_target (x,y).
    """

    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    core_pos: Optional[Position]
    _def_phase: Optional[str]
    _def_heal_target: Optional[tuple]
    _def_last_enemy_pos: Optional[tuple]
    _def_patrol_target: Optional[tuple]
    _visited_tiles: set

    def _astar_harness(self, sx: int, sy: int, gx: int, gy: int,
                       terrain_map: dict, entity_map: dict,
                       map_w: int, map_h: int,
                       temp_entity_map: Optional[dict] = None) -> Optional[Position]: ...

    def _find_damaged_friendly(self, ct: Controller) -> Optional[tuple]:
        """Scan vision for the closest damaged friendly building or unit.
        Returns (x, y) of the closest damaged entity, or None."""
        pos = ct.get_position()
        my_team = ct.get_team()
        best = None
        best_dist = float('inf')

        for eid in ct.get_nearby_buildings():
            if ct.get_team(eid) != my_team:
                continue
            if ct.get_hp(eid) >= ct.get_max_hp(eid):
                continue
            epos = ct.get_position(eid)
            d = pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best = (epos.x, epos.y)

        for eid in ct.get_nearby_units():
            if ct.get_team(eid) != my_team:
                continue
            if ct.get_hp(eid) >= ct.get_max_hp(eid):
                continue
            epos = ct.get_position(eid)
            d = pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best = (epos.x, epos.y)

        return best

    def _find_attacked_friendly(self, ct: Controller) -> Optional[tuple]:
        """Find the closest friendly building that has an enemy unit nearby (under attack).
        Returns (x, y) of the friendly building, or None."""
        pos = ct.get_position()
        my_team = ct.get_team()

        # Collect enemy unit positions
        enemy_positions = []
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                enemy_positions.append(ct.get_position(uid))

        if not enemy_positions:
            return None

        # Find friendly buildings near any enemy unit (action r²=2 for builder bots)
        best = None
        best_dist = float('inf')
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                continue
            bpos = ct.get_position(bid)
            for epos in enemy_positions:
                if bpos.distance_squared(epos) <= 8:  # within potential threat range
                    d = pos.distance_squared(bpos)
                    if d < best_dist:
                        best_dist = d
                        best = (bpos.x, bpos.y)
                    break  # no need to check more enemies for this building

        return best

    def _defender_shuffle_step(self, ct: Controller, tx: int, ty: int):
        """Step to a random passable tile adjacent to the heal target so the
        defender isn't a stationary target while healing. Stays within
        dist²≤2 of (tx, ty) so heal range is preserved for next round.
        No-op if no passable in-range tile is available."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        dirs = list(DIRECTIONS)
        random.shuffle(dirs)
        for d in dirs:
            adj = pos.add(d)
            nx, ny = adj.x, adj.y
            if not (0 <= nx < map_w and 0 <= ny < map_h):
                continue
            if (nx - tx) ** 2 + (ny - ty) ** 2 > 2:
                continue
            if ct.can_build_road(adj):
                ct.build_road(adj)
            if ct.can_move(d):
                ct.move(d)
                return

    def _defender_walk_toward(self, ct: Controller, tx: int, ty: int):
        """Walk toward (tx, ty) via shared `walk_toward`: clears visited tiles
        and falls back to a direct one-step walk when A* fails."""
        self.walk_toward(ct, tx, ty,
                         clear_visited=True,
                         direct_walk_fallback=True,
                         is_defender=True)

    def _find_closest_enemy(self, ct: Controller) -> Optional[tuple]:
        """Return (x, y) of the closest enemy unit in vision, or None."""
        pos = ct.get_position()
        my_team = ct.get_team()
        best = None
        best_dist = float('inf')
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            if ct.get_entity_type(uid) == EntityType.CORE:
                continue
            epos = ct.get_position(uid)
            d = pos.distance_squared(epos)
            if d < best_dist:
                best_dist = d
                best = (epos.x, epos.y)

        return best

    def _defender_patrol_step(self, ct: Controller, tx: int, ty: int):
        """Run one A* step toward an existing patrol target (tx, ty).
        Returns:
            True  — moved or A* still computing; caller should not pick a new target.
            False — A* returned None (target reached or unreachable); caller should
                    clear _def_patrol_target and pick a new one.
        """
        self._visited_tiles.clear()
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return True  # still computing, wait
        if nxt is None:
            return False  # reached / unreachable — need a new target
        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
        return True

    def _defender_patrol(self, ct: Controller):
        """Patrol the ring (25 ≤ dist² ≤ 36) around _def_last_enemy_pos, choosing a
        tile that subtends ~90° at the enemy between the bot and the candidate.

        Sticks with the existing _def_patrol_target until A* reports None (reached
        or unreachable); only then picks a fresh target."""
        if self._def_last_enemy_pos is None:
            return False

        # Continue toward existing patrol target if we have one.
        prev_target = None
        if self._def_patrol_target is not None:
            tx, ty = self._def_patrol_target
            pos = ct.get_position()
            pdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2
            if self._defender_patrol_step(ct, tx, ty):
                print(f"[defender] ACTION=continue_patrol | target=({tx},{ty}) "
                      f"pos=({pos.x},{pos.y}) pdist²={pdist} "
                      f"last_enemy={self._def_last_enemy_pos}")
                return True
            # A* returned None — target reached or unreachable. Clear and repick,
            # but remember the old target so we deprioritize tiles near it.
            prev_target = self._def_patrol_target
            self._def_patrol_target = None

        ex, ey = self._def_last_enemy_pos
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        v1x, v1y = px - ex, py - ey
        v1_mag_sq = v1x * v1x + v1y * v1y
        if v1_mag_sq == 0:
            # Bot sits on last-seen enemy tile; any ring tile works — prefer +x direction
            v1x, v1y = 1, 0
            v1_mag_sq = 1
        v1_mag = math.sqrt(v1_mag_sq)

        cx = cy = None
        if self.core_pos is not None:
            cx, cy = self.core_pos.x, self.core_pos.y

        candidates = []
        for dx in range(-6, 7):
            for dy in range(-6, 7):
                r2 = dx * dx + dy * dy
                if r2 < 25 or r2 > 36:
                    continue
                x, y = ex + dx, ey + dy
                if not (0 <= x < map_w and 0 <= y < map_h):
                    continue
                if self.terrain_map.get((x, y)) == T_WALL:
                    continue
                if self.entity_map.get((x, y)) in _IMPASSABLE_ENTITIES:
                    continue
                if cx is not None:
                    cdx, cdy = x - cx, y - cy
                    if cdx * cdx + cdy * cdy > DEFENDER_MAX_CORE_DIST_SQ:
                        continue
                v2x, v2y = dx, dy
                cos_a = (v1x * v2x + v1y * v2y) / (v1_mag * math.sqrt(r2))
                if cos_a > 1.0:
                    cos_a = 1.0
                elif cos_a < -1.0:
                    cos_a = -1.0
                angle_diff = abs(math.degrees(math.acos(cos_a)) - 90.0)
                depri = 0
                if prev_target is not None:
                    pdx = x - prev_target[0]
                    pdy = y - prev_target[1]
                    if pdx * pdx + pdy * pdy <= 9:
                        depri = 1
                candidates.append((depri, angle_diff, x, y))

        if not candidates:
            return False

        candidates.sort()
        tx, ty = candidates[0][2], candidates[0][3]
        self._def_patrol_target = (tx, ty)
        print(f"[defender] ACTION=new_patrol_target | target=({tx},{ty}) "
              f"last_enemy=({ex},{ey}) angle_diff={candidates[0][1]:.1f}° "
              f"depri={candidates[0][0]} candidates={len(candidates)} "
              f"prev={prev_target}")
        self._defender_patrol_step(ct, tx, ty)
        return True

    def _run_defender(self, ct: Controller):
        """Defender: heals damaged friendlies near core; patrols ring around last
        known enemy when idle."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()

        # Update last seen enemy position (persists across rounds)
        closest_enemy = self._find_closest_enemy(ct)
        if closest_enemy is not None:
            self._def_last_enemy_pos = closest_enemy

        # --- Phase: healing a damaged entity ---
        if self._def_phase == "heal":
            tx, ty = self._def_heal_target
            target_pos = Position(tx, ty)
            if ct.can_heal(target_pos):
                print(f"[defender] ACTION=heal | target=({tx},{ty}) pos=({pos.x},{pos.y})")
                ct.heal(target_pos)
                self._defender_shuffle_step(ct, tx, ty)
                return
            # Target fully healed or gone — clear and rescan
            print(f"[DEF r{r} ({px},{py})] phase=heal target_done target=({tx},{ty})")
            self._def_phase = None
            self._def_heal_target = None

        # --- Phase: walking to a damaged entity ---
        if self._def_phase == "heal_walk":
            tx, ty = self._def_heal_target
            target_pos = Position(tx, ty)
            hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2

            # If target is in vision, verify it's still damaged
            if ct.is_in_vision(target_pos):
                bid = ct.get_tile_building_id(target_pos)
                uid = ct.get_tile_builder_bot_id(target_pos)
                target_id = bid or uid
                if target_id is None or ct.get_hp(target_id) >= ct.get_max_hp(target_id):
                    # Target gone or fully healed
                    self._def_phase = None
                    self._def_heal_target = None
                elif hdist <= 2:
                    # In heal range
                    print(f"[DEF r{r} ({px},{py})] phase=heal_walk->heal target=({tx},{ty})")
                    self._def_phase = "heal"
                    print(f"[defender] ACTION=heal (arrived) | target=({tx},{ty}) pos=({pos.x},{pos.y})")
                    if ct.can_heal(target_pos):
                        ct.heal(target_pos)
                    self._defender_shuffle_step(ct, tx, ty)
                    return
                else:
                    print(f"[defender] ACTION=walk_to_heal | target=({tx},{ty}) "
                          f"pos=({pos.x},{pos.y}) hdist²={hdist}")
                    self._defender_walk_toward(ct, tx, ty)
                    return
            else:
                # Target out of vision — keep walking toward last known position
                print(f"[defender] ACTION=walk_to_heal (blind) | last_pos=({tx},{ty}) "
                      f"pos=({pos.x},{pos.y}) hdist²={hdist}")
                self._defender_walk_toward(ct, tx, ty)
                return

        # --- Phase: restoring a missing conveyor/bridge ---
        if self._def_phase == "restoring_conveyor":
            # Higher-priority preempt: abandon immediately for a heal target.
            preempt = self._find_damaged_friendly(ct)
            if preempt is None:
                preempt = self._find_attacked_friendly(ct)
            if preempt is not None:
                print(f"[DEF r{r} ({px},{py})] phase=restoring_conveyor preempt heal={preempt}")
                self._restore_target = None
                self._def_phase = None
                # Fall through to default scan below.
            else:
                result = self._step_restore_conveyor(ct, is_defender=True)
                if result is True or result is None:
                    print(f"[DEF r{r} ({px},{py})] phase=restoring_conveyor done result={result}")
                    self._def_phase = None
                return

        # --- Default: scan for damaged or attacked friendlies ---
        target = self._find_damaged_friendly(ct)
        src = "damaged"
        if target is None:
            target = self._find_attacked_friendly(ct)
            src = "attacked"

        if target:
            dx, dy = target
            hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
            self._def_heal_target = target
            if hdist <= 2:
                print(f"[DEF r{r} ({px},{py})] phase=None->heal src={src} target=({dx},{dy})")
                self._def_phase = "heal"
                target_pos = Position(dx, dy)
                print(f"[defender] ACTION=heal (found_{src}) | target=({dx},{dy}) pos=({pos.x},{pos.y})")
                if ct.can_heal(target_pos):
                    ct.heal(target_pos)
                self._defender_shuffle_step(ct, dx, dy)
            else:
                print(f"[DEF r{r} ({px},{py})] phase=None->heal_walk src={src} target=({dx},{dy}) hdist={hdist}")
                self._def_phase = "heal_walk"
                print(f"[defender] ACTION=walk_to_heal (found_{src}) | target=({dx},{dy}) "
                      f"pos=({pos.x},{pos.y}) hdist²={hdist}")
                self._defender_walk_toward(ct, dx, dy)
            return

        # No heal target — try restoring a missing conveyor before patrolling.
        if self._pick_restore_target(ct):
            tx, ty, etype, _d, _bt = self._restore_target
            print(f"[DEF r{r} ({px},{py})] phase=None->restoring_conveyor target=({tx},{ty}) etype={etype.name}")
            self._def_phase = "restoring_conveyor"
            result = self._step_restore_conveyor(ct, is_defender=True)
            if result is True or result is None:
                self._def_phase = None
            return

        # Drift back toward core if we've strayed too far (beyond patrol range).
        if self.core_pos is not None:
            cdist = pos.distance_squared(self.core_pos)
            if cdist > DEFENDER_MAX_CORE_DIST_SQ + 50:
                print(f"[defender] ACTION=return_to_core | core=({self.core_pos.x},{self.core_pos.y}) "
                      f"pos=({pos.x},{pos.y}) cdist²={cdist} max_allowed={DEFENDER_MAX_CORE_DIST_SQ + 50}")
                self._defender_walk_toward(ct, self.core_pos.x, self.core_pos.y)
                return

        # No heal target. If an enemy is currently visible, chase it directly.
        if closest_enemy is not None:
            print(f"[defender] ACTION=chase | enemy=({closest_enemy[0]},{closest_enemy[1]}) "
                  f"pos=({pos.x},{pos.y})")
            self._defender_walk_toward(ct, closest_enemy[0], closest_enemy[1])
            return

        # Enemy out of vision but last position known — patrol the ring around it.
        if self._def_last_enemy_pos is not None:
            # _defender_patrol prints its own ACTION line (continue_patrol or new_patrol_target).
            if self._defender_patrol(ct):
                return
            print(f"[defender] ACTION=patrol_no_candidates | "
                  f"last_enemy={self._def_last_enemy_pos} pos=({pos.x},{pos.y})")
            return

        # No known enemy position — random step to stay alive.
        print(f"[defender] ACTION=idle_random_step | pos=({pos.x},{pos.y})")
        dirs = list(DIRECTIONS)
        random.shuffle(dirs)
        for d in dirs:
            if ct.can_move(d):
                ct.move(d)
                return


