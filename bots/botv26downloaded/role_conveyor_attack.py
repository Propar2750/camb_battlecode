# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Conveyor Attack mixin: extend a conveyor chain into enemy territory,
then turret up. Shared driver for the Ti-chain attacker (ROLE_CONVEYOR_ATTACK)
and the ax-chain attacker (role_ax_attack.py delegates here).

Flow each tick (driven by _ca_turret_target / _ca_placed_turret state, no enum):
    1. Pending turret build — if _ca_turret_target set, step toward target
       tile and place the BREACH/SENTINEL. On success, call _ca_on_turret_placed
       (default: flip role back to ROLE_HARVESTER + reset; ax override keeps
       bot in its own role so the FSM can continue maintaining the turret).
    2. Feed-target pre-breach — if no turret yet and the bot is standing on a
       friendly conveyor/splitter/bridge whose output tile is within breach
       range of the enemy core, schedule a BREACH at the feed tile. (Ax-side
       bonus: the foundry-to-core conveyor often already sits within range.)
    3. Turret maintenance — if a turret has been placed, ping its status. On
       "inactive"/"reorient" tear it down (destroys free, walks onto tile) so
       a fresh placement can be scheduled next tick.
    4. Guardian heal (Ti-side legacy) — _ca_guardian flag; unchanged.
    5. Vision-triggered placement — if enemy bots/turrets visible, immediately
       schedule a turret at the bot's current tile (BREACH vs SENTINEL picker).
    6. Conveyor extension — extend conveyor_astar path toward enemy core; stop
       within CONV_ATTACK_STOP_DIST_SQ and schedule a SENTINEL at the stop tile
       (preserves Ti-side semantics). Bridge step-off check likewise schedules
       at the bridge target if it landed in the stop zone.

Public API (ConveyorAttackMixin):
    _run_conveyor_attack(ct) — main dispatch for ROLE_CONVEYOR_ATTACK and
                                for role_ax_attack._run_ax_attack (delegates).

Hook:
    _ca_on_turret_placed(ct)  — default implementation flips role to
                                ROLE_HARVESTER and calls _reset_conveyor_state.
                                AxConveyorMixin overrides it to stay in
                                ROLE_AX_CONVEYOR / _axc_phase == "ax_attack".

State on self:
    _ca_turret_target  — (tx, ty, btype, bdir) | None pending turret placement.
    _ca_placed_turret  — (tx, ty, btype, bdir) | None durable record.
    _ca_idle_turns     — consecutive rounds the placed turret saw no targets.
    _ca_guardian       — True to enter heal patrol (Ti-side legacy).
    _ca_heal_target    — (x, y) current heal target in guardian mode.
    _ca_heal_phase     — None | "heal_walk" | "heal".
    (inherits HarvesterMixin conveyor state: _conveyor_path, _my_chain_tiles,
     _walk_waypoint, _walk_phase, _conv_astar_saved, etc.)

Interactions:
    - Reuses HarvesterMixin._conv_walk_to_waypoint, _compute_intermediate_goals,
      _reset_conveyor_state, _invalidate_path_cache.
    - Reuses DefenderMixin._defender_walk_toward, _find_damaged_friendly.
    - Calls _execute_build (shared.py) for turret placement.
    - Ti-side entry: HarvesterMixin._run_conveyor_build flips role mid-chain
      when the next tile is 4× closer to enemy core than to ours.
    - Ax-side entry: role_ax_conveyor foundry-build completion sets
      _axc_phase = "ax_attack", which routes through _run_ax_attack -> here.
"""

from __future__ import annotations

from collections import namedtuple

from cambc import Controller, Direction, EntityType, Position

from constants import (
    _CARDINAL_DELTAS, _DELTA_TO_DIRECTION, _CONV_IMPASSABLE,
    DIRECTIONS,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    T_UNKNOWN, T_WALL,
    E_NONE, E_CORE, E_CONVEYOR, E_BRIDGE, E_MARKER, E_BARRIER,
    E_HARVESTER, E_FOUNDRY,
    ENEMY_OFFSET,
    CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES,
    CONV_ATTACK_STOP_DIST_SQ,
    ROLE_HARVESTER, ROLE_AX_CONVEYOR,
)
from pathfinding import conveyor_astar


CAVision = namedtuple("CAVision", ["convs", "bots", "turrets"])

_CONVEYOR_TYPES = (
    EntityType.CONVEYOR,
    EntityType.SPLITTER,
    EntityType.BRIDGE,
    EntityType.ARMOURED_CONVEYOR,
)
_TURRET_TYPES = (
    EntityType.GUNNER,
    EntityType.SENTINEL,
    EntityType.BREACH,
    EntityType.LAUNCHER,
)

_SENTINEL_RANGE_SQ = 32
_BREACH_RANGE_SQ = 24
_CA_IDLE_THRESHOLD = 2  # rounds with no reachable target before turret treated as idle


def _get_enemy_core_adjacent_goals(ex, ey, terrain_map, entity_map, map_w, map_h, forbidden):
    """Return set of (x, y) tiles cardinally adjacent to the enemy core 3x3 that can receive conveyors."""
    core_tiles = set()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            core_tiles.add((ex + dx, ey + dy))

    goals = set()
    for (tx, ty) in core_tiles:
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = tx + ddx, ty + ddy
            if (nx, ny) in core_tiles:
                continue
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in forbidden:
                continue
            t = terrain_map.get((nx, ny), T_UNKNOWN)
            if t == T_WALL:
                continue
            e = entity_map.get((nx, ny), E_NONE)
            if e in _CONV_IMPASSABLE:
                continue
            goals.add((nx, ny))
    return goals


class ConveyorAttackMixin:
    """Mixin for conveyor-attack role + shared driver for ax-attack delegation.

    See module docstring for flow.
    """

    def _ca_reset(self):
        """Reset conveyor chain-building state. Preserves turret/guardian state."""
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        self._my_chain_tiles = set()
        self._my_bridge_tiles = set()
        self._walk_waypoint = None
        self._conv_astar_saved = None

    # ------------------------------------------------------------------
    # Turret-placement hook — default is Ti-side behavior.
    # ------------------------------------------------------------------

    def _ca_on_turret_placed(self, ct: Controller):
        """Called once a pending _ca_turret_target has been successfully placed.

        Default: Ti-chain attacker returns to harvester role.
        AxConveyorMixin overrides this to stay in ROLE_AX_CONVEYOR so the
        FSM can continue maintaining the turret (teardown/reorient).
        """
        self._reset_conveyor_state()
        self.role = ROLE_HARVESTER

    # ------------------------------------------------------------------
    # Vision / turret-picking helpers (migrated from AxAttackMixin).
    # ------------------------------------------------------------------

    def _ca_scan_vision(self, ct: Controller) -> CAVision:
        """Count enemy convs / bots / turrets in vision."""
        my_team = ct.get_team()
        convs = 0
        turrets = 0
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in _CONVEYOR_TYPES:
                convs += 1
            elif etype in _TURRET_TYPES:
                turrets += 1

        bots = 0
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) == my_team:
                continue
            if ct.get_entity_type(uid) == EntityType.BUILDER_BOT:
                bots += 1

        return CAVision(convs=convs, bots=bots, turrets=turrets)

    def _ca_pick_turret_type(self, ct: Controller, vision: CAVision) -> EntityType:
        """Decide BREACH vs SENTINEL for vision-triggered placement.

        BREACH is only used on the ax-conveyor path; Ti-side conveyor attackers
        always place SENTINEL to avoid friendly-fire splash on our own chain."""
        if self.role != ROLE_AX_CONVEYOR:
            return EntityType.SENTINEL
        if vision.turrets > 0:
            return EntityType.BREACH
        ec = getattr(self, "enemy_core_pos", None)
        if ec is not None:
            px, py = ct.get_position()
            dx, dy = px - ec[0], py - ec[1]
            if dx * dx + dy * dy <= 64:
                return EntityType.BREACH
        if vision.bots <= 2:
            return EntityType.SENTINEL
        return EntityType.BREACH

    def _ca_feed_directions(self, tx: int, ty: int) -> set:
        """Cardinal Directions from (tx,ty) toward any tile that would feed
        ammo into a turret placed here — friendly/enemy conveyor, splitter,
        armoured conveyor, bridge pointed at (tx,ty), or an adjacent
        harvester/foundry. Used to avoid aiming a sentinel back along its
        own ammo feed."""
        feeds: set = set()
        sources = self.conv_reverse.get((tx, ty), ())
        for (sx, sy) in sources:
            dx, dy = sx - tx, sy - ty
            if (dx, dy) in _DELTA_TO_DIRECTION:
                feeds.add(_DELTA_TO_DIRECTION[(dx, dy)])
        for (dx, dy) in _CARDINAL_DELTAS:
            nx, ny = tx + dx, ty + dy
            ent = self.entity_map.get((nx, ny), E_NONE)
            base = ent - ENEMY_OFFSET if ent >= ENEMY_OFFSET else ent
            if base == E_HARVESTER or base == E_FOUNDRY:
                d = _DELTA_TO_DIRECTION.get((dx, dy))
                if d is not None:
                    feeds.add(d)
        return feeds

    def _ca_pick_sentinel_dir(self, ct: Controller,
                              tx: int | None = None,
                              ty: int | None = None) -> Direction:
        """Pick a sentinel direction for a placement at (tx, ty) (default:
        bot's current position).

        Priority groups (highest first): enemy core, enemy builder bots,
        enemy turrets, enemy conveyors/splitters/armoured/bridges. Within
        each group the nearest candidate is tried first. Enemy harvesters,
        barriers, and foundries are ignored. The picked direction is never
        the feed direction of (tx,ty). If no group yields a valid direction,
        falls back to the enemy-core bearing, then any non-feed direction,
        then NORTH.
        """
        pos = ct.get_position()
        if tx is None:
            tx = pos.x
        if ty is None:
            ty = pos.y
        src = Position(tx, ty)
        feed_dirs = self._ca_feed_directions(tx, ty)

        bots, turrets, convs, _barriers = self._ca_scan_visible_enemies(ct)
        core_group: list[tuple[int, int]] = []
        if self.enemy_core_pos is not None:
            core_group.append(self.enemy_core_pos)
        groups = (core_group, bots, turrets, convs)

        for group in groups:
            ranked = sorted(
                (((ex - tx) ** 2 + (ey - ty) ** 2, ex, ey) for (ex, ey) in group),
                key=lambda c: c[0],
            )
            for _d2, ex, ey in ranked:
                d = src.direction_to(Position(ex, ey))
                if d == Direction.CENTRE or d in feed_dirs:
                    continue
                return d

        if self.enemy_core_pos is not None:
            ex, ey = self.enemy_core_pos
            d = src.direction_to(Position(ex, ey))
            if d != Direction.CENTRE and d not in feed_dirs:
                return d

        for d in DIRECTIONS:
            if d == Direction.CENTRE or d in feed_dirs:
                continue
            return d
        return Direction.NORTH

    def _ca_pick_breach_dir(self, ct: Controller) -> Direction:
        """Breach auto-fires — just face the enemy core."""
        pos = ct.get_position()
        ec = getattr(self, "enemy_core_pos", None)
        if ec is None:
            return Direction.NORTH
        d = pos.direction_to(Position(ec[0], ec[1]))
        return Direction.NORTH if d == Direction.CENTRE else d

    def _ca_pick_breach_dir_from(self, ct: Controller, tx: int, ty: int,
                                 ex: int, ey: int) -> Direction | None:
        """Breach auto-fires — just face the enemy core from (tx, ty)."""
        d = Position(tx, ty).direction_to(Position(ex, ey))
        return None if d == Direction.CENTRE else d

    def _ca_get_feed_target(self, ct: Controller):
        """If bot stands on friendly CONVEYOR/SPLITTER/ARMOURED_CONVEYOR/BRIDGE,
        return the (x, y) tile it feeds into. Else None."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        bid = ct.get_tile_building_id(pos)
        if bid is None:
            return None
        etype = ct.get_entity_type(bid)
        if etype == EntityType.BRIDGE:
            target = ct.get_bridge_target(bid)
            if target is None:
                return None
            return (target.x, target.y)
        if etype in (EntityType.CONVEYOR, EntityType.SPLITTER, EntityType.ARMOURED_CONVEYOR):
            d = ct.get_direction(bid)
            if d is None or d == Direction.CENTRE:
                return None
            dx, dy = d.delta()
            return (px + dx, py + dy)
        return None

    def _ca_scan_visible_enemies(self, ct: Controller):
        """Return (bots, turrets, convs, barriers) lists of (x, y), in priority order."""
        my_team = ct.get_team()

        enemy_bots = []
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                epos = ct.get_position(uid)
                enemy_bots.append((epos.x, epos.y))

        enemy_turrets = []
        enemy_conveyors = []
        enemy_barriers = []
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype in _TURRET_TYPES:
                bp = ct.get_position(bid)
                enemy_turrets.append((bp.x, bp.y))
            elif etype in _CONVEYOR_TYPES:
                bp = ct.get_position(bid)
                enemy_conveyors.append((bp.x, bp.y))
            elif etype == EntityType.BARRIER:
                bp = ct.get_position(bid)
                enemy_barriers.append((bp.x, bp.y))

        return enemy_bots, enemy_turrets, enemy_conveyors, enemy_barriers

    def _ca_find_reachable_enemy_for_turret(self, ct: Controller, tx: int, ty: int,
                                             turret_type, range_sq: int,
                                             current_dir=None):
        """Return (ex, ey, fire_dir) for best-priority reachable enemy, or None."""
        groups = self._ca_scan_visible_enemies(ct)
        tile_pos = Position(tx, ty)

        for group in groups:
            candidates = []
            for ex, ey in group:
                d2 = (tx - ex) ** 2 + (ty - ey) ** 2
                if d2 <= range_sq:
                    candidates.append((d2, ex, ey))
            candidates.sort()

            for _d2, ex, ey in candidates:
                epos = Position(ex, ey)
                if current_dir is not None:
                    if ct.can_fire_from(tile_pos, current_dir, turret_type, epos):
                        return (ex, ey, current_dir)
                for d in DIRECTIONS:
                    if d == current_dir:
                        continue
                    if ct.can_fire_from(tile_pos, d, turret_type, epos):
                        return (ex, ey, d)

        return None

    def _ca_handle_turret_status(self, ct: Controller) -> str:
        """Report status of the turret this bot placed, or 'none'.

        States: none | out_of_vision | inactive | idle | reorient | active.
        """
        placed = self._ca_placed_turret
        if placed is None:
            return "none"
        tx, ty, btype, _bdir = placed
        tpos = Position(tx, ty)

        if not ct.is_in_vision(tpos):
            return "out_of_vision"

        bid = ct.get_tile_building_id(tpos)
        if bid is None:
            self._ca_placed_turret = None
            self._ca_idle_turns = 0
            return "inactive"
        etype = ct.get_entity_type(bid)
        if etype not in (EntityType.SENTINEL, EntityType.BREACH):
            self._ca_placed_turret = None
            self._ca_idle_turns = 0
            return "inactive"
        if ct.get_team(bid) != ct.get_team():
            self._ca_placed_turret = None
            self._ca_idle_turns = 0
            return "inactive"

        range_sq = _SENTINEL_RANGE_SQ if btype == "sentinel" else _BREACH_RANGE_SQ
        turret_dir = ct.get_direction(bid)

        result = self._ca_find_reachable_enemy_for_turret(
            ct, tx, ty, etype, range_sq, current_dir=turret_dir)

        if result is not None:
            self._ca_idle_turns = 0
            _ex, _ey, best_dir = result
            return "active" if best_dir == turret_dir else "reorient"

        self._ca_idle_turns += 1
        if self._ca_idle_turns >= _CA_IDLE_THRESHOLD:
            return "inactive"
        return "idle"

    def _ca_teardown_turret(self, ct: Controller) -> bool:
        """Destroy the placed turret and step onto its tile. Returns True if
        the tick was spent on teardown (caller must return)."""
        placed = self._ca_placed_turret
        if placed is None:
            return False
        tx, ty, _btype, _bdir = placed
        tpos = Position(tx, ty)

        pos = ct.get_position()
        px, py = pos.x, pos.y
        d2 = (px - tx) ** 2 + (py - ty) ** 2

        bid = ct.get_tile_building_id(tpos)
        turret_still_there = False
        if bid is not None and ct.get_team(bid) == ct.get_team():
            etype = ct.get_entity_type(bid)
            if etype in (EntityType.SENTINEL, EntityType.BREACH):
                turret_still_there = True

        if not turret_still_there and d2 == 0:
            self._ca_placed_turret = None
            self._ca_idle_turns = 0
            self._ca_turret_target = None
            self._astar_saved = None
            self._visited_tiles.clear()
            return False

        if not turret_still_there:
            if d2 <= 2:
                move_dir = pos.direction_to(tpos)
                if ct.can_build_road(tpos):
                    ct.build_road(tpos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
                return True
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()
            nxt = self._astar_harness(px, py, tx, ty,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt is False:
                return True
            if nxt is None:
                print(f"[CA r{ct.get_current_round()} ({px},{py})] astar=None in teardown, target=({tx},{ty})")
                self._ca_placed_turret = None
                self._ca_idle_turns = 0
                self._ca_turret_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                return False
            # Friendly barrier on next step → break it before proceeding.
            if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
                bpos = Position(nxt[0], nxt[1])
                if ct.can_destroy(bpos):
                    ct.destroy(bpos)
                return True
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return True

        if d2 > 2:
            map_w = ct.get_map_width()
            map_h = ct.get_map_height()
            nxt = self._astar_harness(px, py, tx, ty,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt is False:
                return True
            if nxt is None:
                print(f"[CA r{ct.get_current_round()} ({px},{py})] astar=None in teardown, target=({tx},{ty})")
                self._ca_placed_turret = None
                self._ca_idle_turns = 0
                self._ca_turret_target = None
                self._astar_saved = None
                self._visited_tiles.clear()
                return False
            # Friendly barrier on next step → break it before proceeding.
            if self.entity_map.get((nxt[0], nxt[1]), E_NONE) == E_BARRIER:
                bpos = Position(nxt[0], nxt[1])
                if ct.can_destroy(bpos):
                    ct.destroy(bpos)
                return True
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return True

        if ct.can_destroy(tpos):
            ct.destroy(tpos)
        if ct.can_build_road(tpos):
            ct.build_road(tpos)
        move_dir = pos.direction_to(tpos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
        return True

    def _ca_try_schedule_feed_breach(self, ct: Controller, ex: int, ey: int):
        """If the bot stands on a friendly conveyor whose feed tile is within
        breach range of the enemy core, schedule a BREACH at the feed tile."""
        feed = self._ca_get_feed_target(ct)
        if feed is None:
            return
        fx, fy = feed
        if (fx - ex) ** 2 + (fy - ey) ** 2 > _BREACH_RANGE_SQ:
            return
        feed_pos = Position(fx, fy)
        bdir = None
        for d in DIRECTIONS:
            if d == Direction.CENTRE:
                continue
            tiles = ct.get_attackable_tiles_from(feed_pos, d, EntityType.BREACH)
            for t in tiles:
                if t.x == ex and t.y == ey:
                    bdir = d
                    break
            if bdir is not None:
                break
        if bdir is not None:
            self._ca_turret_target = (fx, fy, "breach", bdir)

    # ------------------------------------------------------------------
    # Guardian heal (Ti-side legacy).
    # ------------------------------------------------------------------

    def _run_ca_guardian(self, ct: Controller):
        """Guardian mode: scan for damaged friendly buildings, walk to them, heal."""
        pos = ct.get_position()

        if self._ca_heal_phase == "heal":
            tx, ty = self._ca_heal_target
            target_pos = Position(tx, ty)
            if ct.can_heal(target_pos):
                ct.heal(target_pos)
                return
            self._ca_heal_phase = None
            self._ca_heal_target = None

        if self._ca_heal_phase == "heal_walk":
            tx, ty = self._ca_heal_target
            target_pos = Position(tx, ty)
            hdist = (pos.x - tx) ** 2 + (pos.y - ty) ** 2
            if ct.is_in_vision(target_pos):
                bid = ct.get_tile_building_id(target_pos)
                uid = ct.get_tile_builder_bot_id(target_pos)
                target_id = bid or uid
                if target_id is None or ct.get_hp(target_id) >= ct.get_max_hp(target_id):
                    self._ca_heal_phase = None
                    self._ca_heal_target = None
                elif hdist <= 2:
                    self._ca_heal_phase = "heal"
                    if ct.can_heal(target_pos):
                        ct.heal(target_pos)
                    return
                else:
                    self._defender_walk_toward(ct, tx, ty)
                    return
            else:
                self._defender_walk_toward(ct, tx, ty)
                return

        target = self._find_damaged_friendly(ct)
        if target:
            dx, dy = target
            hdist = (pos.x - dx) ** 2 + (pos.y - dy) ** 2
            self._ca_heal_target = target
            if hdist <= 2:
                self._ca_heal_phase = "heal"
                target_pos = Position(dx, dy)
                if ct.can_heal(target_pos):
                    ct.heal(target_pos)
            else:
                self._ca_heal_phase = "heal_walk"
                self._defender_walk_toward(ct, dx, dy)

    # ------------------------------------------------------------------
    # Main driver.
    # ------------------------------------------------------------------

    def _run_conveyor_attack(self, ct: Controller):
        self._ensure_enemy_core(ct)
        if self.enemy_core_pos is None:
            print(f"[CA] round={ct.get_current_round()} role={self.role} no enemy_core_pos; abort")
            return
        ex, ey = self.enemy_core_pos

        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        rnd = ct.get_current_round()
        if not getattr(self, "_ca_logged_init", False):
            print(f"[CA r{rnd} ({px},{py})] init, role={self.role}, enemy_core=({ex},{ey})")
            self._ca_logged_init = True
        print(f"[CA] r={rnd} role={self.role} pos=({px},{py}) enemy_core=({ex},{ey}) "
              f"turret_target={self._ca_turret_target} placed={self._ca_placed_turret} "
              f"idle={self._ca_idle_turns} guardian={self._ca_guardian}")

        self._debug_goal = (ex, ey)

        # 1. Pending turret build.
        if self._ca_turret_target is not None:
            tx, ty, btype, bdir = self._ca_turret_target
            print(f"[CA] r={rnd} step1 pending turret build {btype}@({tx},{ty}) dir={bdir}")
            result = self._execute_build(ct, btype, tx, ty, build_dir=bdir)
            print(f"[CA] r={rnd} step1 build result={result}")
            if result is True:
                print(f"[CA r{rnd} ({px},{py})] build {btype}=True, at=({tx},{ty}), dir={bdir}")
                self._ca_placed_turret = (tx, ty, btype, bdir)
                self._ca_idle_turns = 0
                self._ca_turret_target = None
                if btype == "breach":
                    self._breach_attack = False
                self._ca_on_turret_placed(ct)
                print(f"[CA] r={rnd} step1 turret placed; on_turret_placed ran")
            elif result is None:
                print(f"[CA r{rnd} ({px},{py})] build {btype}=None, at=({tx},{ty}), dir={bdir}")
                self._ca_turret_target = None
                print(f"[CA] r={rnd} step1 turret target cleared (build failed permanently)")
            return

        # 2. Feed-target pre-breach (ax-conveyor only; Ti-side avoids breach).
        if self._ca_placed_turret is None and self.role == ROLE_AX_CONVEYOR:
            self._ca_try_schedule_feed_breach(ct, ex, ey)
            if self._ca_turret_target is not None:
                print(f"[CA] r={rnd} step2 scheduled feed breach target={self._ca_turret_target}")
                return

        # 3. Turret maintenance.
        if self._ca_placed_turret is not None:
            status = self._ca_handle_turret_status(ct)
            print(f"[CA] r={rnd} step3 turret status={status}")
            if status in ("inactive", "reorient"):
                if self._ca_teardown_turret(ct):
                    print(f"[CA] r={rnd} step3 teardown in progress")
                    return

        # 4. Guardian heal (legacy Ti-side; _ca_guardian never set in current code).
        if self._ca_guardian:
            print(f"[CA] r={rnd} step4 guardian heal")
            self._run_ca_guardian(ct)
            return

        # 5. Vision-triggered placement.
        vision = self._ca_scan_vision(ct)
        print(f"[CA] r={rnd} step5 vision bots={vision.bots} turrets={vision.turrets} convs={vision.convs}")
        if vision.bots > 0 or vision.turrets > 0:
            etype = self._ca_pick_turret_type(ct, vision)
            if etype == EntityType.SENTINEL:
                bdir = self._ca_pick_sentinel_dir(ct)
                btype = "sentinel"
            else:
                bdir = self._ca_pick_breach_dir(ct)
                btype = "breach"
            print(f"[CA] r={rnd} step5 vision-triggered build {btype}@({px},{py}) dir={bdir}")
            print(f"[CA r{rnd} ({px},{py})] new turret target (vision), tx={px}, ty={py}, btype={btype}, dir={bdir}")
            self._ca_turret_target = (px, py, btype, bdir)
            result = self._execute_build(ct, btype, px, py, build_dir=bdir)
            print(f"[CA] r={rnd} step5 build result={result}")
            if result is True:
                print(f"[CA r{rnd} ({px},{py})] build {btype}=True, at=({px},{py}), dir={bdir}")
                self._ca_placed_turret = (px, py, btype, bdir)
                self._ca_idle_turns = 0
                self._ca_turret_target = None
                if btype == "breach":
                    self._breach_attack = False
                self._ca_on_turret_placed(ct)
            elif result is None:
                print(f"[CA r{rnd} ({px},{py})] build {btype}=None, at=({px},{py}), dir={bdir}")
                self._ca_turret_target = None
            return

        # 6. Conveyor extension.
        # Preamble: if a handoff (e.g. ax-attack after foundry build) seeded
        # _harvester_pos, pick an optimal empty start tile cardinal to that
        # anchor and walk there before starting the chain. Mirrors the
        # preamble in role_harvester._run_conveyor_build.
        goals = _get_enemy_core_adjacent_goals(ex, ey, self.terrain_map,
                                                self.entity_map, map_w, map_h,
                                                self.forbidden_tiles)
        print(f"[CA] r={rnd} step6 conveyor-extend enemy_core_adj_goals={len(goals)}")
        if self._conv_navigate_to_start(ct, pos, px, py, map_w, map_h):
            print(f"[CA] r={rnd} step6 navigate_to_start consumed tick")
            return
        if self._conv_plan_from_harvester(ct, px, py, map_w, map_h, ex, ey,
                                          dest_cx=ex, dest_cy=ey,
                                          dest_goals=goals,
                                          disable_merge=True):
            print(f"[CA] r={rnd} step6 plan_from_harvester consumed tick")
            return

        if self._conv_walk_to_waypoint(ct, pos, px, py, map_w, map_h):
            print(f"[CA] r={rnd} step6 walk_to_waypoint consumed tick wp={self._walk_waypoint}")
            return

        int_goals, using_intermediate = self._compute_intermediate_goals(
            px, py, ex, ey, map_w, map_h, CONV_INTERMEDIATE_MANHATTAN, INTERMEDIATE_STEP_TILES)
        if int_goals:
            use_goals = int_goals
        else:
            use_goals = goals
            using_intermediate = False
        self._using_intermediate = using_intermediate

        if not use_goals:
            return

        if (self._conveyor_path is not None
                and self._conveyor_cache_pos == (px, py)):
            path = self._conveyor_path
        else:
            conv_saved = None
            if self._conv_astar_saved is not None:
                if self._conv_astar_saved[0] == (px, py):
                    conv_saved = self._conv_astar_saved[1]
                else:
                    self._conv_astar_saved = None

            path, _is_merge = conveyor_astar(px, py, use_goals, self.terrain_map,
                                             self.entity_map, map_w, map_h,
                                             self.forbidden_tiles, ex, ey,
                                             saved_state=conv_saved,
                                             ct=self._current_ct)

            if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                self._conv_astar_saved = ((px, py), path)
                print(f"[CA] r={rnd} step6 conveyor_astar resume saved")
                return
            self._conv_astar_saved = None

            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)
            print(f"[CA] r={rnd} step6 conveyor_astar path_len={len(path) if path else None} "
                  f"using_intermediate={using_intermediate} goals={len(use_goals)}")
        if path is None:
            self._conv_stuck_count += 1
            print(f"[CA] r={rnd} step6 conveyor_astar FAILED stuck={self._conv_stuck_count}")
            if self._conv_stuck_count >= 5:
                self._ca_reset()
                self._conv_stuck_count = 0
                print(f"[CA] r={rnd} step6 stuck-limit hit; reset")
            return
        self._conv_stuck_count = 0

        if len(path) > 0:
            next_x, next_y = path[0][0], path[0][1]
        else:
            if using_intermediate:
                self._invalidate_path_cache()
                return
            next_x, next_y = px, py
            for ddx, ddy in _CARDINAL_DELTAS:
                ct_x, ct_y = px + ddx, py + ddy
                if ex - 1 <= ct_x <= ex + 1 and ey - 1 <= ct_y <= ey + 1:
                    next_x, next_y = ct_x, ct_y
                    break

        ddx = next_x - px
        ddy = next_y - py
        conv_dir = _DELTA_TO_DIRECTION.get((ddx, ddy))

        # Stop condition: next conveyor tile close enough to enemy core → schedule turret.
        # Breach-attack mode stops at breach range and places a BREACH; otherwise sentinel.
        next_dist_sq = (next_x - ex) ** 2 + (next_y - ey) ** 2
        print(f"[CA] r={rnd} step6 next=({next_x},{next_y}) dir={conv_dir} next_d2={next_dist_sq}")
        if self._breach_attack:
            if next_dist_sq <= _BREACH_RANGE_SQ:
                bdir = self._ca_pick_breach_dir_from(ct, next_x, next_y, ex, ey)
                if bdir is None:
                    bdir = Position(next_x, next_y).direction_to(Position(ex, ey))
                self._ca_turret_target = (next_x, next_y, "breach", bdir)
                print(f"[CA] r={rnd} step6 STOP-ZONE schedule breach@({next_x},{next_y}) dir={bdir}")
                print(f"[CA r{rnd} ({px},{py})] new turret target (stop-zone), tx={next_x}, ty={next_y}, btype=breach, dir={bdir}")
        elif next_dist_sq < CONV_ATTACK_STOP_DIST_SQ:
            sentinel_dir = self._ca_pick_sentinel_dir(ct, next_x, next_y)
            self._ca_turret_target = (next_x, next_y, "sentinel", sentinel_dir)
            print(f"[CA] r={rnd} step6 STOP-ZONE schedule sentinel@({next_x},{next_y}) dir={sentinel_dir}")
            print(f"[CA r{rnd} ({px},{py})] new turret target (stop-zone), tx={next_x}, ty={next_y}, btype=sentinel, dir={sentinel_dir}")

        cur_ent = self.entity_map.get((px, py), E_NONE)
        needs_build = cur_ent not in (E_CONVEYOR, E_BRIDGE)
        print(f"[CA] r={rnd} step6 cur_ent={cur_ent} needs_build={needs_build}")
        if needs_build and conv_dir is not None:
            my_pos = Position(px, py)
            if cur_ent != E_NONE:
                if cur_ent == E_MARKER + ENEMY_OFFSET:
                    pass
                elif cur_ent >= ENEMY_OFFSET:
                    self._ca_turret_target = None  # stay in build mode until tile is clear
                    if ct.can_fire(my_pos):
                        ct.fire(my_pos)
                        print(f"[CA r{rnd} ({px},{py})] fire, target=({my_pos.x},{my_pos.y})")
                    return
                else:
                    if ct.can_destroy(my_pos):
                        ct.destroy(my_pos)
                    else:
                        return
            conv_ti, _ = ct.get_conveyor_cost()
            if self._check_ti_reserve(ct, conv_ti, discount=0.5) and ct.can_build_conveyor(my_pos, conv_dir):
                ct.build_conveyor(my_pos, conv_dir)
                self._my_chain_tiles.add((px, py))
                self._invalidate_path_cache()
                if len(path) == 0 and not using_intermediate:
                    self._ca_reset()
                    return
                if len(path) > 0 and path[0][2] == EDGE_CONVEYOR and self._ca_turret_target is None:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            else:
                conv_ti, conv_ax = ct.get_conveyor_cost()
                ti, ax = ct.get_global_resources()
                if ti < conv_ti or ax < conv_ax:
                    return
            return

        if len(path) == 0:
            if using_intermediate:
                self._invalidate_path_cache()
                return
            self._ca_reset()
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]

        print(f"[CA] r={rnd} step6 walk-step edge={edge_type} step={step}")
        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            # Pass goals so _execute_bridge_step can exact-match the bridge target
            # against a goal tile and terminate the chain (bridges land stacks on
            # their target; adjacency to goal is NOT sufficient for bridges).
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h,
                                      disable_merge=True, goals=goals)
            # Bridge landed in stop zone → schedule turret at bridge target.
            if self._walk_waypoint is not None:
                wx, wy = self._walk_waypoint
                wd = (wx - ex) ** 2 + (wy - ey) ** 2
                if self._breach_attack:
                    if wd <= _BREACH_RANGE_SQ:
                        bdir = self._ca_pick_breach_dir_from(ct, wx, wy, ex, ey)
                        if bdir is None:
                            bdir = Position(wx, wy).direction_to(Position(ex, ey))
                        self._ca_turret_target = (wx, wy, "breach", bdir)
                        self._walk_waypoint = None
                elif wd <= CONV_ATTACK_STOP_DIST_SQ:
                    sentinel_dir = self._ca_pick_sentinel_dir(ct, wx, wy)
                    self._ca_turret_target = (wx, wy, "sentinel", sentinel_dir)
                    self._walk_waypoint = None
