# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Local map caching mixin: persistent terrain + per-turn entity layers.

Maintains three map layers on self, updated once per round from vision data at
the top of Player.run() (before any role logic executes). No mixin touches the
cambc controller's tile queries again this round — everything reads from these
dicts instead.

Layers (dict[(x,y)] -> int):
    self.terrain_map       — write-once; stores T_UNKNOWN/T_EMPTY/T_WALL/
                             T_ORE_TI/T_ORE_AX. Never updated after first
                             observation (terrain is immutable in this game).
    self.entity_map        — rebuilt each round from get_nearby_buildings().
                             Stores E_* codes; enemy codes add ENEMY_OFFSET (16).
                             Cores are stored on all 9 of their 3x3 tiles so
                             adjacency checks work seamlessly.
    self.temp_entity_map   — fully cleared and rebuilt each round from
                             get_nearby_units() — transient units (builder bots)
                             only. Cores go in entity_map (persistent).

Conveyor flow maps (also maintained here):
    self.conv_forward      — (x,y) -> (out_x, out_y) where each friendly conveyor
                             (incl. splitter, armoured, bridge) outputs.
    self.conv_reverse      — (x,y) -> set of upstream feeder tiles.
    self.missing_entities  — (x,y) -> (x,y,EntityType,direction,bridge_target)
                             for conveyor-type tiles that were destroyed or
                             replaced while visible (used for restoration).

Side effects:
    - On discovering a new T_ORE_TI tile while BUILDER_BOT and not currently
      ore-hunting, sets self._recalc_goal=True so the harvester retargets.
      If we already have an ore goal, only retargets when the new ore is closer.
    - When entity_map[(x,y)] changes, unreachable_tiles.discard((x,y)) to let
      A* re-try goals that became passable.
    - When an enemy CORE is first seen, sets self.enemy_core_pos AND derives
      self.known_symmetry / self._known_symmetry from the core-pair geometry
      (the symmetry is whichever of rotation/vertical/horizontal matches).
    - Once symmetry is definitively known (self.known_symmetry or
      self._known_symmetry non-zero — NOT scout/ra/ob *assumed* guesses), every
      newly-discovered terrain tile is also written to its symmetric mirror,
      and a one-time bulk pass mirrors all previously-observed tiles (guarded
      by self._terrain_mirrored). Observed values always win over inferred
      ones: the mirror write is skipped if the mirror key is already present.

Public API:
    LocalMapMixin._update_local_map(ct) — the one entry point; called by
        main.Player.run() before role dispatch.

Interactions: every role reads from these maps. Navigation.py pathfinding
reads terrain_map/entity_map/temp_entity_map. flow_measure.py reads
conv_forward/conv_reverse.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Direction, EntityType

from constants import (
    _ENV_TO_TERRAIN, _ETYPE_TO_CODE, _DIRECTION_TO_DELTA, _DELTA_TO_DIRECTION,
    _CODE_TO_ETYPE_CONV,
    T_ORE_TI, T_ORE_AX, E_NONE, E_CORE, ENEMY_OFFSET,
    E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_BRIDGE,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
)

_ENEMY_TURRET_TO_ETYPE = {
    E_GUNNER + ENEMY_OFFSET:   EntityType.GUNNER,
    E_SENTINEL + ENEMY_OFFSET: EntityType.SENTINEL,
    E_BREACH + ENEMY_OFFSET:   EntityType.BREACH,
    E_LAUNCHER + ENEMY_OFFSET: EntityType.LAUNCHER,
}

_CONV_CODES = frozenset((E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR))
_CONV_CODES_ALL = frozenset((E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_BRIDGE))

if TYPE_CHECKING:
    from typing import Optional


class LocalMapMixin:
    """Mixin that rebuilds the local terrain/entity map from vision each round.

    State written:
        terrain_map, entity_map, temp_entity_map,
        conv_forward, conv_reverse, missing_entities, _visited_tiles,
        enemy_core_pos, known_symmetry, _known_symmetry, _recalc_goal.

    Single public method: `_update_local_map(ct)`.
    """

    my_team: int
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    conv_forward: dict
    conv_reverse: dict
    missing_entities: dict
    _visited_tiles: set
    _goal_is_ore: bool
    _recalc_goal: bool
    goal: Optional[tuple]
    unreachable_tiles: set
    entity_type: object
    enemy_core_pos: Optional[tuple]
    known_symmetry: int
    _known_symmetry: int
    _terrain_mirrored: bool

    def _bulk_mirror_terrain(self, sym, mw, mh):
        """One-shot pass: mirror every known tile onto its symmetric position.
        Observed values win — skipped where the mirror key is already present."""
        terrain_map = self.terrain_map
        ore_ti = self._ore_ti_tiles
        ore_ax = self._ore_ax_tiles
        # snapshot keys/values so we don't mutate during iteration
        items = list(terrain_map.items())
        if sym == SYM_ROTATION:
            for (x, y), t_code in items:
                mkey = (mw - 1 - x, mh - 1 - y)
                if mkey not in terrain_map:
                    terrain_map[mkey] = t_code
                    if t_code == T_ORE_TI:
                        ore_ti.add(mkey)
                    elif t_code == T_ORE_AX:
                        ore_ax.add(mkey)
        elif sym == SYM_VERTICAL:
            for (x, y), t_code in items:
                mkey = (x, mh - 1 - y)
                if mkey not in terrain_map:
                    terrain_map[mkey] = t_code
                    if t_code == T_ORE_TI:
                        ore_ti.add(mkey)
                    elif t_code == T_ORE_AX:
                        ore_ax.add(mkey)
        elif sym == SYM_HORIZONTAL:
            for (x, y), t_code in items:
                mkey = (mw - 1 - x, y)
                if mkey not in terrain_map:
                    terrain_map[mkey] = t_code
                    if t_code == T_ORE_TI:
                        ore_ti.add(mkey)
                    elif t_code == T_ORE_AX:
                        ore_ax.add(mkey)
        self._terrain_mirrored = True

    def _update_local_map(self, ct):
        """Refresh local map from vision data. Terrain is write-once (only updates
        unknown tiles). Entities are rebuilt each turn from nearby buildings/units.
        Triggers goal recalculation if new titanium ore is discovered.
        When self.known_symmetry (or self._known_symmetry) is non-zero, mirrors
        each newly-observed terrain tile onto its symmetric counterpart, and on
        the first such call does a one-time bulk-mirror of the existing
        terrain_map (guarded by self._terrain_mirrored)."""
        my_team = self.my_team
        terrain_map = self.terrain_map
        entity_map = self.entity_map
        env_to_terrain = _ENV_TO_TERRAIN
        etype_to_code = _ETYPE_TO_CODE

        # Snapshot definitive symmetry at the top (either bot-side known_symmetry
        # or core-side _known_symmetry; guesses never get written to either).
        # If it becomes known later this round (enemy core vision below), we
        # re-check at the end to catch it.
        active_sym = self.known_symmetry or self._known_symmetry
        if active_sym != 0:
            mw = ct.get_map_width()
            mh = ct.get_map_height()
            if not self._terrain_mirrored:
                self._bulk_mirror_terrain(active_sym, mw, mh)
        else:
            mw = 0
            mh = 0

        # Track current position for intermediate oscillation prevention
        pos = ct.get_position()
        bot_x, bot_y = pos.x, pos.y
        self._visited_tiles.add((bot_x, bot_y))

        # Cache API methods as locals (avoids repeated attribute lookup on ct)
        get_tile_env = ct.get_tile_env
        get_entity_type = ct.get_entity_type
        get_team = ct.get_team
        get_position = ct.get_position

        conv_forward = self.conv_forward
        conv_reverse = self.conv_reverse
        old_conv_snapshot = {}  # key -> (old_code, old_out) for destruction detection

        # Single pass: update terrain (only unknown tiles) + clear entities + clear conv maps
        is_builder = self.entity_type == EntityType.BUILDER_BOT
        ore_ti_tiles = self._ore_ti_tiles
        ore_ax_tiles = self._ore_ax_tiles
        for pos in ct.get_nearby_tiles():
            key = (pos.x, pos.y)
            if key not in terrain_map:
                t_code = env_to_terrain[get_tile_env(pos)]
                terrain_map[key] = t_code
                if t_code == T_ORE_TI:
                    ore_ti_tiles.add(key)
                elif t_code == T_ORE_AX:
                    ore_ax_tiles.add(key)
                if t_code == T_ORE_TI and is_builder:
                    if not self._goal_is_ore:
                        self._recalc_goal = True
                    elif self.goal is not None:
                        # Recalc if new ore is closer than current ore goal
                        cur_dist = (self.goal[0] - bot_x) ** 2 + (self.goal[1] - bot_y) ** 2
                        new_dist = (key[0] - bot_x) ** 2 + (key[1] - bot_y) ** 2
                        if new_dist < cur_dist:
                            self._recalc_goal = True
                # Mirror to the symmetric tile when symmetry is definitively known.
                if active_sym != 0:
                    if active_sym == SYM_ROTATION:
                        mkey = (mw - 1 - pos.x, mh - 1 - pos.y)
                    elif active_sym == SYM_VERTICAL:
                        mkey = (pos.x, mh - 1 - pos.y)
                    else:
                        mkey = (mw - 1 - pos.x, pos.y)
                    if mkey not in terrain_map:
                        terrain_map[mkey] = t_code
                        if t_code == T_ORE_TI:
                            ore_ti_tiles.add(mkey)
                        elif t_code == T_ORE_AX:
                            ore_ax_tiles.add(mkey)
                        if t_code == T_ORE_TI and is_builder:
                            if not self._goal_is_ore:
                                self._recalc_goal = True
                            elif self.goal is not None:
                                cur_dist = (self.goal[0] - bot_x) ** 2 + (self.goal[1] - bot_y) ** 2
                                new_dist = (mkey[0] - bot_x) ** 2 + (mkey[1] - bot_y) ** 2
                                if new_dist < cur_dist:
                                    self._recalc_goal = True
            old_code = entity_map.pop(key, E_NONE)
            # Clear stale conveyor map entry
            old_out = conv_forward.pop(key, None)
            if old_out is not None:
                rev = conv_reverse.get(old_out)
                if rev is not None:
                    rev.discard(key)
                    if not rev:
                        del conv_reverse[old_out]
                old_conv_snapshot[key] = (old_code, old_out)

        # Populate entities from buildings
        unreachable = self.unreachable_tiles
        get_direction = ct.get_direction
        get_bridge_target = ct.get_bridge_target
        dir_to_delta = _DIRECTION_TO_DELTA
        for bid in ct.get_nearby_buildings():
            code = etype_to_code.get(get_entity_type(bid), 0)
            if code == 0:
                continue
            is_friendly = get_team(bid) == my_team
            if not is_friendly:
                code += ENEMY_OFFSET
            epos = get_position(bid)
            bkey = (epos.x, epos.y)
            old_code = entity_map.get(bkey, E_NONE)
            entity_map[bkey] = code
            # If entity changed, tile may now be reachable — clear stale entry
            if old_code != code:
                unreachable.discard(bkey)
            # Update conveyor maps for conveyor-type buildings (friendly + enemy)
            base_code = code - ENEMY_OFFSET if not is_friendly else code
            if base_code in _CONV_CODES:
                delta = dir_to_delta.get(get_direction(bid))
                if delta is not None:
                    out = (epos.x + delta[0], epos.y + delta[1])
                    conv_forward[bkey] = out
                    conv_reverse.setdefault(out, set()).add(bkey)
            elif base_code == E_BRIDGE:
                target = get_bridge_target(bid)
                if target is not None:
                    out = (target.x, target.y)
                    conv_forward[bkey] = out
                    conv_reverse.setdefault(out, set()).add(bkey)
            if not is_friendly and code in _ENEMY_TURRET_TO_ETYPE:
                ttype = _ENEMY_TURRET_TO_ETYPE[code]
                if ttype is EntityType.LAUNCHER:
                    tdir = Direction.NORTH  # ignored by engine for launchers
                else:
                    tdir = get_direction(bid)
                self._cover_tiles(ct, bid, ttype, tdir)

        # Detect missing conveyor-type entities (destroyed or replaced while in vision)
        missing = self.missing_entities
        for key, (old_code, old_out) in old_conv_snapshot.items():
            if key in conv_forward:
                missing.pop(key, None)
                continue
            etype = _CODE_TO_ETYPE_CONV.get(old_code)
            if etype is None:
                continue
            if old_code == E_BRIDGE:
                missing[key] = (key[0], key[1], etype, None, old_out)
            else:
                dx = old_out[0] - key[0]
                dy = old_out[1] - key[1]
                direction = _DELTA_TO_DIRECTION.get((dx, dy))
                missing[key] = (key[0], key[1], etype, direction, None)

        # Populate temporary entities from units (transient — rebuilt each turn)
        temp_entity_map = self.temp_entity_map
        temp_entity_map.clear()
        for uid in ct.get_nearby_units():
            code = etype_to_code.get(get_entity_type(uid), 0)
            if code == 0:
                continue
            if get_team(uid) != my_team:
                code += ENEMY_OFFSET
            epos = get_position(uid)
            # Cores are stationary and span 3x3 — store all 9 tiles permanently
            if code == E_CORE or code == E_CORE + ENEMY_OFFSET:
                # Detect enemy core position and derive symmetry
                if code == E_CORE + ENEMY_OFFSET and self.enemy_core_pos is None:
                    self.enemy_core_pos = (epos.x, epos.y)
                    # Derive symmetry from positions (core uses _known_symmetry, bots use known_symmetry)
                    if self.core_pos is not None:
                        cx, cy = self.core_pos.x, self.core_pos.y
                        ex, ey = epos.x, epos.y
                        mw, mh = ct.get_map_width(), ct.get_map_height()
                        sym = 0
                        if ex == mw - 1 - cx and ey == mh - 1 - cy:
                            sym = SYM_ROTATION
                        elif ex == cx and ey == mh - 1 - cy:
                            sym = SYM_VERTICAL
                        elif ex == mw - 1 - cx and ey == cy:
                            sym = SYM_HORIZONTAL
                        if sym != 0:
                            if self.known_symmetry == 0:
                                self.known_symmetry = sym
                            if self._known_symmetry == 0:
                                self._known_symmetry = sym
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        entity_map[(epos.x + dx, epos.y + dy)] = code
            else:
                temp_entity_map[(epos.x, epos.y)] = code

        # If symmetry was learned this round (enemy-core vision above, or set
        # externally between calls), bulk-mirror all known terrain now — the
        # tile loop earlier in this call couldn't have done it because
        # active_sym was still 0 at the top.
        if not self._terrain_mirrored:
            new_sym = self.known_symmetry or self._known_symmetry
            if new_sym != 0:
                self._bulk_mirror_terrain(new_sym, ct.get_map_width(), ct.get_map_height())

