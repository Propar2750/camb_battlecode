# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v6 — Local map caching mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import EntityType

from constants import (
    _ENV_TO_TERRAIN, _ETYPE_TO_CODE,
    T_ORE_TI, E_NONE, E_CORE, ENEMY_OFFSET,
)

if TYPE_CHECKING:
    from typing import Optional


class LocalMapMixin:
    """Mixin for updating the local terrain/entity map from vision data."""

    my_team: int
    terrain_map: dict
    entity_map: dict
    temp_entity_map: dict
    _visited_tiles: set
    _goal_is_ore: bool
    _recalc_goal: bool
    goal: Optional[tuple]
    unreachable_tiles: set
    entity_type: object

    def _update_local_map(self, ct):
        """Refresh local map from vision data. Terrain is write-once (only updates
        unknown tiles). Entities are rebuilt each turn from nearby buildings/units.
        Triggers goal recalculation if new titanium ore is discovered."""
        my_team = self.my_team
        terrain_map = self.terrain_map
        entity_map = self.entity_map
        env_to_terrain = _ENV_TO_TERRAIN
        etype_to_code = _ETYPE_TO_CODE

        # Track current position for intermediate oscillation prevention
        pos = ct.get_position()
        bot_x, bot_y = pos.x, pos.y
        self._visited_tiles.add((bot_x, bot_y))

        # Cache API methods as locals (avoids repeated attribute lookup on ct)
        get_tile_env = ct.get_tile_env
        get_entity_type = ct.get_entity_type
        get_team = ct.get_team
        get_position = ct.get_position

        # Single pass: update terrain (only unknown tiles) + clear entities
        for pos in ct.get_nearby_tiles():
            key = (pos.x, pos.y)
            if key not in terrain_map:
                t_code = env_to_terrain[get_tile_env(pos)]
                terrain_map[key] = t_code
                if t_code == T_ORE_TI and self.entity_type == EntityType.BUILDER_BOT:
                    if not self._goal_is_ore:
                        self._recalc_goal = True
                    elif self.goal is not None:
                        # Recalc if new ore is closer than current ore goal
                        cur_dist = (self.goal[0] - bot_x) ** 2 + (self.goal[1] - bot_y) ** 2
                        new_dist = (key[0] - bot_x) ** 2 + (key[1] - bot_y) ** 2
                        if new_dist < cur_dist:
                            self._recalc_goal = True
            entity_map.pop(key, None)

        # Populate entities from buildings
        unreachable = self.unreachable_tiles
        for bid in ct.get_nearby_buildings():
            code = etype_to_code.get(get_entity_type(bid), 0)
            if code == 0:
                continue
            if get_team(bid) != my_team:
                code += ENEMY_OFFSET
            epos = get_position(bid)
            old_code = entity_map.get((epos.x, epos.y), E_NONE)
            entity_map[(epos.x, epos.y)] = code
            # If entity changed, tile may now be reachable — clear stale entry
            if old_code != code:
                unreachable.discard((epos.x, epos.y))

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
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        entity_map[(epos.x + dx, epos.y + dy)] = code
            else:
                temp_entity_map[(epos.x, epos.y)] = code
