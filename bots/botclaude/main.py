"""BotClaude — economy-first bot with role-based builders, marker communication,
and phased strategy (economy → defense → aggression → tiebreaker).
"""

import random
from collections import deque

from cambc import (
    Controller, Direction, EntityType, Environment,
    GameConstants, Position, Team,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CARDINAL_DIRS = [Direction.NORTH, Direction.SOUTH, Direction.EAST, Direction.WEST]
ALL_DIRS = [d for d in Direction if d != Direction.CENTRE]

# Marker type codes (top 4 bits of u32)
M_EMPTY = 0
M_ORE = 1            # sub=0 titanium, sub=1 axionite | x,y of ore
M_ENEMY_BLDG = 2     # sub=entity_type_index | x,y
M_ENEMY_CORE = 3     # x,y of enemy core
M_TERRITORY = 4      # sub=role | x,y of builder
M_HARVESTER_BUILT = 7  # x,y of harvester

# Phase round thresholds
OPENING_END = 50
MID_END = 400
DEFENSE_START = 200
LATE_START = 1200
CLEANUP_START = 1800

# Roles
ROLE_ECONOMIST = 0
ROLE_SCOUT = 1
ROLE_ASSAULT = 2

# ---------------------------------------------------------------------------
# Terrain codes (for bytearray local map)
# ---------------------------------------------------------------------------

T_UNKNOWN = 0
T_EMPTY = 1
T_WALL = 2
T_ORE_TI = 3
T_ORE_AX = 4

_ENV_TO_TERRAIN = {
    Environment.EMPTY: T_EMPTY,
    Environment.WALL: T_WALL,
    Environment.ORE_TITANIUM: T_ORE_TI,
    Environment.ORE_AXIONITE: T_ORE_AX,
}

# ---------------------------------------------------------------------------
# Entity codes (for bytearray entity layer)
# ---------------------------------------------------------------------------

E_NONE = 0
E_CORE = 1
E_BUILDER_BOT = 2
E_CONVEYOR = 3
E_SPLITTER = 4
E_ARMOURED_CONVEYOR = 5
E_BRIDGE = 6
E_HARVESTER = 7
E_FOUNDRY = 8
E_ROAD = 9
E_BARRIER = 10
E_GUNNER = 11
E_SENTINEL = 12
E_BREACH = 13
E_LAUNCHER = 14
E_MARKER = 15

ENEMY_OFFSET = 16  # add to base code for enemy entities

_ETYPE_TO_CODE = {
    EntityType.CORE: E_CORE,
    EntityType.BUILDER_BOT: E_BUILDER_BOT,
    EntityType.CONVEYOR: E_CONVEYOR,
    EntityType.SPLITTER: E_SPLITTER,
    EntityType.ARMOURED_CONVEYOR: E_ARMOURED_CONVEYOR,
    EntityType.BRIDGE: E_BRIDGE,
    EntityType.HARVESTER: E_HARVESTER,
    EntityType.FOUNDRY: E_FOUNDRY,
    EntityType.ROAD: E_ROAD,
    EntityType.BARRIER: E_BARRIER,
    EntityType.GUNNER: E_GUNNER,
    EntityType.SENTINEL: E_SENTINEL,
    EntityType.BREACH: E_BREACH,
    EntityType.LAUNCHER: E_LAUNCHER,
    EntityType.MARKER: E_MARKER,
}

# ---------------------------------------------------------------------------
# Marker helpers
# ---------------------------------------------------------------------------

def encode_marker(msg_type, x=0, y=0, sub=0):
    """Pack a marker: [type:4][sub:2][x:13][y:13] = 32 bits."""
    return ((msg_type & 0xF) << 28) | ((sub & 0x3) << 26) | ((x & 0x1FFF) << 13) | (y & 0x1FFF)

def decode_marker(value):
    """Unpack a marker → (msg_type, sub, x, y)."""
    msg_type = (value >> 28) & 0xF
    sub = (value >> 26) & 0x3
    x = (value >> 13) & 0x1FFF
    y = value & 0x1FFF
    return msg_type, sub, x, y

# ---------------------------------------------------------------------------
# Pathfinding & geometry helpers
# ---------------------------------------------------------------------------

_CARDINAL_DELTAS = ((0, -1), (0, 1), (1, 0), (-1, 0))  # N, S, E, W

def bfs_cardinal_path(start, goal_set, terrain, entities, map_w, map_h):
    """BFS from *start* using cardinal moves. *goal_set* is a set of (x,y).
    *terrain* and *entities* are bytearrays indexed by y*map_w+x.
    Avoids walls and tiles with entities (unless the tile is a goal).
    Returns list[Position] from start (exclusive) to goal (inclusive), or None."""
    sx, sy = start.x, start.y
    if (sx, sy) in goal_set:
        return []
    queue = deque()
    queue.append((sx, sy))
    parent = {(sx, sy): None}
    while queue:
        cx, cy = queue.popleft()
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = cx + dx, cy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in parent:
                continue
            idx = ny * map_w + nx
            if terrain[idx] == T_WALL:
                continue
            if entities[idx] != E_NONE and (nx, ny) not in goal_set:
                continue
            parent[(nx, ny)] = (cx, cy)
            if (nx, ny) in goal_set:
                # reconstruct
                path = []
                pos = (nx, ny)
                while pos != (sx, sy):
                    path.append(Position(pos[0], pos[1]))
                    pos = parent[pos]
                path.reverse()
                return path
            queue.append((nx, ny))
    return None

def direction_between(a, b):
    """Cardinal Direction from position *a* to adjacent position *b*."""
    dx = b.x - a.x
    dy = b.y - a.y
    if dx == 1:  return Direction.EAST
    if dx == -1: return Direction.WEST
    if dy == 1:  return Direction.SOUTH
    if dy == -1: return Direction.NORTH
    return Direction.CENTRE

def infer_enemy_core(core_pos, map_w, map_h):
    """Assume 180° rotational symmetry."""
    return Position(map_w - 1 - core_pos.x, map_h - 1 - core_pos.y)

def core_adjacent_goals(core_pos):
    """Set of (x,y) tiles cardinally adjacent to the 3×3 core but not inside it."""
    cx, cy = core_pos.x, core_pos.y
    core_tiles = set()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            core_tiles.add((cx + dx, cy + dy))
    goals = set()
    for tx, ty in core_tiles:
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = tx + dx, ty + dy
            if (nx, ny) not in core_tiles:
                goals.add((nx, ny))
    return goals

# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------

class Player:
    def __init__(self):
        # common
        self.initialized = False
        self.entity_type = None
        self.core_pos = None
        self.enemy_core_pos = None
        self.map_w = 0
        self.map_h = 0
        self.my_team = None

        # builder
        self.role = None
        self.terrain = None          # bytearray(map_w*map_h), T_* codes
        self.entities = None         # bytearray(map_w*map_h), E_* codes
        self.target_ore = None
        self.task = None
        self.conv_path = None
        self.conv_idx = 0
        self.explore_dir = None
        self.claimed_ores = set()
        self.stuck_count = 0
        self.last_pos = None
        self.harvester_count = 0
        self.explore_rounds = 0      # rounds spent exploring without finding ore
        self.turrets_built = 0
        self.marker_placed_this_round = False
        self.enemy_spotted = False

        # core
        self.spawn_count = 0

    # ------------------------------------------------------------------
    # Main entry
    # ------------------------------------------------------------------

    def run(self, c: Controller):
        if not self.initialized:
            self._init(c)

        if self.entity_type == EntityType.CORE:
            self._run_core(c)
        elif self.entity_type == EntityType.BUILDER_BOT:
            self.marker_placed_this_round = False
            self._update_vision(c)
            self._check_stuck(c)
            rnd = c.get_current_round()
            # late-game self-destruct for idle builders
            if rnd >= CLEANUP_START and self.task in (None, 'explore'):
                c.self_destruct()
                return
            if self.role == ROLE_ECONOMIST:
                self._run_economist(c)
            elif self.role == ROLE_SCOUT:
                self._run_scout(c)
            elif self.role == ROLE_ASSAULT:
                self._run_assault(c)
            self._place_intel_marker(c)
        elif self.entity_type in (EntityType.GUNNER, EntityType.SENTINEL, EntityType.BREACH):
            self._run_turret(c)

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    def _init(self, c: Controller):
        self.initialized = True
        self.entity_type = c.get_entity_type()
        self.map_w = c.get_map_width()
        self.map_h = c.get_map_height()
        self.my_team = c.get_team()
        self.terrain = bytearray(self.map_w * self.map_h)
        self.entities = bytearray(self.map_w * self.map_h)

        if self.entity_type == EntityType.CORE:
            self.core_pos = c.get_position()
            self.enemy_core_pos = infer_enemy_core(self.core_pos, self.map_w, self.map_h)
        elif self.entity_type == EntityType.BUILDER_BOT:
            self._init_builder(c)

    def _init_builder(self, c: Controller):
        my_pos = c.get_position()
        # find our core
        for uid in c.get_nearby_units():
            if c.get_entity_type(uid) == EntityType.CORE and c.get_team(uid) == self.my_team:
                self.core_pos = c.get_position(uid)
                break
        if self.core_pos is None:
            # fallback: core should be very close since we spawned on it
            self.core_pos = my_pos
        self.enemy_core_pos = infer_enemy_core(self.core_pos, self.map_w, self.map_h)

        # count existing economist territory markers to pick role
        econ_count = 0
        for bid in c.get_nearby_buildings():
            if c.get_entity_type(bid) == EntityType.MARKER and c.get_team(bid) == self.my_team:
                mt, sub, mx, my = decode_marker(c.get_marker_value(bid))
                if mt == M_TERRITORY and sub == ROLE_ECONOMIST:
                    econ_count += 1

        rnd = c.get_current_round()
        if econ_count < 3:
            self.role = ROLE_ECONOMIST
            self.task = 'find_ore'
            # explore away from core center
            self.explore_dir = self.core_pos.direction_to(my_pos)
            if self.explore_dir == Direction.CENTRE:
                self.explore_dir = random.choice(ALL_DIRS)
        elif rnd < LATE_START:
            self.role = ROLE_SCOUT
            self.task = 'explore'
            self.explore_dir = self.core_pos.direction_to(self.enemy_core_pos)
        else:
            self.role = ROLE_ASSAULT
            self.task = 'attack'

        # declare our role
        if c.can_place_marker(my_pos):
            c.place_marker(my_pos, encode_marker(M_TERRITORY, my_pos.x, my_pos.y, self.role))
            self.marker_placed_this_round = True

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def _run_core(self, c: Controller):
        rnd = c.get_current_round()
        ti, _ax = c.get_global_resources()
        scale = c.get_scale_percent()
        units = c.get_unit_count()

        # late game: hoard, do nothing
        if rnd >= LATE_START:
            return

        should_spawn = False
        if rnd <= OPENING_END:
            # spawn 2 immediately, then 2 more only if we can afford it
            if self.spawn_count < 2:
                should_spawn = True
            elif self.spawn_count < 4:
                should_spawn = ti > 400
        elif rnd <= MID_END:
            bot_cost_ti = c.get_builder_bot_cost()[0]
            should_spawn = units < 6 and ti > bot_cost_ti * 2 and scale < 300.0
        else:
            bot_cost_ti = c.get_builder_bot_cost()[0]
            should_spawn = units < 8 and ti > bot_cost_ti * 2 and scale < 400.0

        if not should_spawn:
            return

        # try spawning on the 9 core tiles, prefer directions toward ore
        best_pos = None
        best_has_ore = False
        for d in Direction:
            pos = self.core_pos.add(d)
            if c.can_spawn(pos):
                # check if there's ore roughly in that direction
                has_ore = False
                if d != Direction.CENTRE:
                    probe = pos.add(d)
                    if 0 <= probe.x < self.map_w and 0 <= probe.y < self.map_h:
                        if c.is_in_vision(probe):
                            env = c.get_tile_env(probe)
                            if env in (Environment.ORE_TITANIUM, Environment.ORE_AXIONITE):
                                has_ore = True
                if has_ore and not best_has_ore:
                    best_pos = pos
                    best_has_ore = True
                elif best_pos is None:
                    best_pos = pos

        if best_pos is not None:
            c.spawn_builder(best_pos)
            self.spawn_count += 1

    # ------------------------------------------------------------------
    # Vision & stuck detection
    # ------------------------------------------------------------------

    def _update_vision(self, c: Controller):
        my_pos = c.get_position()
        self.enemy_spotted = False
        w = self.map_w

        # -- Terrain layer --
        visible_positions = c.get_nearby_tiles()
        for pos in visible_positions:
            self.terrain[pos.y * w + pos.x] = _ENV_TO_TERRAIN[c.get_tile_env(pos)]

        # -- Clear entity layer for all visible tiles --
        for pos in visible_positions:
            self.entities[pos.y * w + pos.x] = E_NONE

        # -- Populate entities from buildings --
        for bid in c.get_nearby_buildings():
            etype = c.get_entity_type(bid)
            eteam = c.get_team(bid)
            epos = c.get_position(bid)
            code = _ETYPE_TO_CODE.get(etype, 0)
            if eteam != self.my_team:
                code += ENEMY_OFFSET
                if etype != EntityType.MARKER:
                    self.enemy_spotted = True
                if etype == EntityType.CORE:
                    self.enemy_core_pos = epos
            elif etype == EntityType.MARKER:
                mt, sub, mx, my = decode_marker(c.get_marker_value(bid))
                if mt == M_HARVESTER_BUILT:
                    self.claimed_ores.add((mx, my))
                elif mt == M_ENEMY_CORE:
                    self.enemy_core_pos = Position(mx, my)
            self.entities[epos.y * w + epos.x] = code

        # -- Populate entities from units --
        for uid in c.get_nearby_units():
            etype = c.get_entity_type(uid)
            eteam = c.get_team(uid)
            epos = c.get_position(uid)
            code = _ETYPE_TO_CODE.get(etype, 0)
            if eteam != self.my_team:
                code += ENEMY_OFFSET
                self.enemy_spotted = True
            self.entities[epos.y * w + epos.x] = code

    def _check_stuck(self, c: Controller):
        my_pos = c.get_position()
        if self.last_pos is not None and my_pos == self.last_pos:
            self.stuck_count += 1
        else:
            self.stuck_count = 0
        self.last_pos = my_pos

        if self.stuck_count > 10:
            # rotate explore direction and reset task
            if self.explore_dir:
                self.explore_dir = self.explore_dir.rotate_right().rotate_right()
            self.stuck_count = 0
            if self.task in ('go_to_ore', 'build_chain'):
                self.task = 'find_ore'
                self.target_ore = None
                self.conv_path = None

    # ------------------------------------------------------------------
    # Economist
    # ------------------------------------------------------------------

    def _run_economist(self, c: Controller):
        rnd = c.get_current_round()

        # defense trigger: if enemy spotted near core and we have some economy
        if (self.enemy_spotted and self.harvester_count >= 1
                and rnd >= DEFENSE_START and self.turrets_built == 0):
            self._run_defend(c)
            return

        # after enough harvesters, proactively build defense
        if (self.harvester_count >= 2 and self.turrets_built == 0
                and rnd >= DEFENSE_START):
            self._run_defend(c)
            return

        if self.task == 'find_ore':
            self._task_find_ore(c)
        elif self.task == 'go_to_ore':
            self._task_go_to_ore(c)
        elif self.task == 'build_harvester':
            self._task_build_harvester(c)
        elif self.task == 'build_chain':
            self._task_build_chain(c)
        elif self.task == 'explore':
            self._task_explore(c)
        else:
            self.task = 'find_ore'

    def _task_find_ore(self, c: Controller):
        ore = self._find_nearest_ore()
        if ore:
            self.target_ore = ore
            self.task = 'go_to_ore'
            self._task_go_to_ore(c)  # start moving immediately
        else:
            self.task = 'explore'
            self._task_explore(c)

    def _task_go_to_ore(self, c: Controller):
        if self.target_ore is None:
            self.task = 'find_ore'
            return
        my_pos = c.get_position()
        dist = my_pos.distance_squared(self.target_ore)
        if dist <= 2:
            self.task = 'build_harvester'
            self._task_build_harvester(c)
            return
        self._move_toward(c, self.target_ore)

    def _task_build_harvester(self, c: Controller):
        if self.target_ore is None:
            self.task = 'find_ore'
            return
        if c.can_build_harvester(self.target_ore):
            c.build_harvester(self.target_ore)
            self.claimed_ores.add((self.target_ore.x, self.target_ore.y))
            # place marker
            my_pos = c.get_position()
            if not self.marker_placed_this_round and c.can_place_marker(my_pos):
                c.place_marker(my_pos, encode_marker(
                    M_HARVESTER_BUILT, self.target_ore.x, self.target_ore.y))
                self.marker_placed_this_round = True
            # plan conveyor chain — avoid existing buildings
            goals = core_adjacent_goals(self.core_pos)
            self.conv_path = bfs_cardinal_path(
                self.target_ore, goals, self.terrain, self.entities,
                self.map_w, self.map_h)
            if self.conv_path is not None and len(self.conv_path) > 0:
                self.conv_idx = 0
                self.task = 'build_chain'
            else:
                # no path needed (adjacent to core) or no path found
                self.harvester_count += 1
                self.target_ore = None
                self.conv_path = None
                self.task = 'find_ore'
        else:
            # can't build — maybe too close, move adjacent first, or ore taken
            my_pos = c.get_position()
            dist = my_pos.distance_squared(self.target_ore)
            if dist > 2:
                self._move_toward(c, self.target_ore)
            else:
                # ore might be taken or we lack resources — skip
                self.claimed_ores.add((self.target_ore.x, self.target_ore.y))
                self.target_ore = None
                self.task = 'find_ore'

    def _task_build_chain(self, c: Controller):
        if self.conv_path is None or self.conv_idx >= len(self.conv_path):
            self.harvester_count += 1
            self.target_ore = None
            self.conv_path = None
            self.task = 'find_ore'
            return

        # check resources — if we can't afford conveyors, abort chain
        ti, _ax = c.get_global_resources()
        conv_cost = c.get_conveyor_cost()[0]
        remaining = len(self.conv_path) - self.conv_idx
        if ti < conv_cost and remaining > 0:
            # wait for passive income — don't abandon yet
            return

        target_tile = self.conv_path[self.conv_idx]
        my_pos = c.get_position()
        dist = my_pos.distance_squared(target_tile)

        # determine conveyor direction
        if self.conv_idx + 1 < len(self.conv_path):
            conv_dir = direction_between(target_tile, self.conv_path[self.conv_idx + 1])
        else:
            conv_dir = self._cardinal_toward_core(target_tile)

        # if adjacent, try to build
        if dist <= 2:
            if c.get_action_cooldown() == 0:
                if c.can_build_conveyor(target_tile, conv_dir):
                    c.build_conveyor(target_tile, conv_dir)
                    self.conv_idx += 1
                    # now try to step onto the conveyor we just built to continue
                    d = my_pos.direction_to(target_tile)
                    if c.get_move_cooldown() == 0 and c.can_move(d):
                        c.move(d)
                    if self.conv_idx >= len(self.conv_path):
                        self.harvester_count += 1
                        self.target_ore = None
                        self.conv_path = None
                        self.task = 'find_ore'
                    return
                else:
                    # tile occupied or can't build — skip it
                    self.conv_idx += 1
                    return
        else:
            # move toward target along the chain path if possible
            # try stepping onto a previous chain tile (conveyor) to get closer
            self._move_toward(c, target_tile)

    def _cardinal_toward_core(self, pos):
        """Return the cardinal direction from pos toward the nearest core tile."""
        cx, cy = self.core_pos.x, self.core_pos.y
        dx = cx - pos.x
        dy = cy - pos.y
        # prefer axis with larger delta
        if abs(dx) >= abs(dy):
            return Direction.EAST if dx > 0 else Direction.WEST
        else:
            return Direction.SOUTH if dy > 0 else Direction.NORTH

    def _task_explore(self, c: Controller):
        # try to find ore while exploring
        ore = self._find_nearest_ore()
        if ore:
            self.explore_rounds = 0
            self.target_ore = ore
            self.task = 'go_to_ore'
            return

        self.explore_rounds += 1
        # if we've explored for a long time without finding ore, self-destruct
        # to save titanium and reduce scaling
        if self.explore_rounds > 100 and self.harvester_count == 0:
            c.self_destruct()
            return

        # move in explore direction
        if self.explore_dir is None:
            self.explore_dir = self.core_pos.direction_to(self.enemy_core_pos)
        my_pos = c.get_position()

        if c.get_move_cooldown() > 0:
            return

        # build roads to explore, but keep a large reserve
        ti, _ax = c.get_global_resources()
        scale = c.get_scale_percent()
        # conservative road building: keep reserve for harvesters + chain
        can_build = ti > 100 and scale < 300.0
        primary = self.explore_dir
        candidates = [primary, primary.rotate_left(), primary.rotate_right(),
                      primary.rotate_left().rotate_left(),
                      primary.rotate_right().rotate_right(),
                      primary.opposite()]
        # first pass: try existing walkable tiles
        for d in candidates:
            if d == Direction.CENTRE:
                continue
            next_pos = my_pos.add(d)
            if next_pos.x < 0 or next_pos.x >= self.map_w or next_pos.y < 0 or next_pos.y >= self.map_h:
                continue
            if self.terrain[next_pos.y * self.map_w + next_pos.x] == T_WALL:
                continue
            if c.can_move(d):
                c.move(d)
                return
        # second pass: build a road if needed
        if can_build and c.get_action_cooldown() == 0:
            for d in candidates:
                if d == Direction.CENTRE:
                    continue
                next_pos = my_pos.add(d)
                if next_pos.x < 0 or next_pos.x >= self.map_w or next_pos.y < 0 or next_pos.y >= self.map_h:
                    continue
                if self.terrain[next_pos.y * self.map_w + next_pos.x] == T_WALL:
                    continue
                if c.can_build_road(next_pos):
                    c.build_road(next_pos)
                    if c.can_move(d):
                        c.move(d)
                    return

        # completely stuck — rotate
        self.explore_dir = self.explore_dir.rotate_right()

    # ------------------------------------------------------------------
    # Scout
    # ------------------------------------------------------------------

    def _run_scout(self, c: Controller):
        my_pos = c.get_position()
        rnd = c.get_current_round()

        # place markers for discovered ore / enemies
        best_marker = None
        for pos in c.get_nearby_tiles():
            t = self.terrain[pos.y * self.map_w + pos.x]
            if t in (T_ORE_TI, T_ORE_AX):
                if (pos.x, pos.y) not in self.claimed_ores:
                    sub = 0 if t == T_ORE_TI else 1
                    best_marker = encode_marker(M_ORE, pos.x, pos.y, sub)

        # check if we see the enemy core
        for uid in c.get_nearby_units():
            if c.get_entity_type(uid) == EntityType.CORE and c.get_team(uid) != self.my_team:
                epos = c.get_position(uid)
                self.enemy_core_pos = epos
                best_marker = encode_marker(M_ENEMY_CORE, epos.x, epos.y)

        if best_marker is not None and not self.marker_placed_this_round:
            if c.can_place_marker(my_pos):
                c.place_marker(my_pos, best_marker)
                self.marker_placed_this_round = True

        # if we found unclaimed ore close enough, become economist
        if rnd > 80:
            ore = self._find_nearest_ore()
            if ore and self.core_pos.distance_squared(ore) < 225:  # ~15 tiles
                self.role = ROLE_ECONOMIST
                self.target_ore = ore
                self.task = 'go_to_ore'
                return

        # move toward enemy core — scouts build roads to enable future builders
        self._move_toward(c, self.enemy_core_pos, build_roads=True)

    # ------------------------------------------------------------------
    # Assault
    # ------------------------------------------------------------------

    def _run_assault(self, c: Controller):
        my_pos = c.get_position()

        # attack building we're standing on
        if c.get_action_cooldown() == 0:
            bld_id = c.get_tile_building_id(my_pos)
            if bld_id is not None and c.get_team(bld_id) != self.my_team:
                if c.can_fire(my_pos):
                    c.fire(my_pos)

        # move toward enemy core
        self._move_toward(c, self.enemy_core_pos)

        # mark enemy core if visible
        for uid in c.get_nearby_units():
            if c.get_entity_type(uid) == EntityType.CORE and c.get_team(uid) != self.my_team:
                epos = c.get_position(uid)
                self.enemy_core_pos = epos
                if not self.marker_placed_this_round and c.can_place_marker(my_pos):
                    c.place_marker(my_pos, encode_marker(M_ENEMY_CORE, epos.x, epos.y))
                    self.marker_placed_this_round = True

    # ------------------------------------------------------------------
    # Defense
    # ------------------------------------------------------------------

    def _run_defend(self, c: Controller):
        """Build gunner(s) facing enemy direction near core."""
        my_pos = c.get_position()
        threat_dir = self.core_pos.direction_to(self.enemy_core_pos)
        if threat_dir == Direction.CENTRE:
            threat_dir = Direction.NORTH

        # try placing a gunner 2 tiles from core in threat direction
        gunner_pos = self.core_pos.add(threat_dir).add(threat_dir)
        if my_pos.distance_squared(gunner_pos) > 2:
            self._move_toward(c, gunner_pos)
            return

        if c.get_action_cooldown() == 0:
            if c.can_build_gunner(gunner_pos, threat_dir):
                c.build_gunner(gunner_pos, threat_dir)
                self.turrets_built += 1
                self.task = 'find_ore'
                return
            # try adjacent positions
            for d in ALL_DIRS:
                alt = self.core_pos.add(threat_dir).add(d)
                if c.can_build_gunner(alt, threat_dir):
                    c.build_gunner(alt, threat_dir)
                    self.turrets_built += 1
                    self.task = 'find_ore'
                    return
        # couldn't build yet — try building road to get there
        self._move_toward(c, gunner_pos)

    # ------------------------------------------------------------------
    # Turret auto-fire
    # ------------------------------------------------------------------

    def _run_turret(self, c: Controller):
        etype = c.get_entity_type()
        if etype == EntityType.GUNNER:
            target = c.get_gunner_target()
            if target is not None and c.can_fire(target):
                c.fire(target)
        elif etype == EntityType.SENTINEL:
            for tile in c.get_attackable_tiles():
                if c.can_fire(tile):
                    # check for enemy
                    bot_id = c.get_tile_builder_bot_id(tile)
                    if bot_id is not None and c.get_team(bot_id) != self.my_team:
                        c.fire(tile)
                        return
                    bld_id = c.get_tile_building_id(tile)
                    if bld_id is not None and c.get_team(bld_id) != self.my_team:
                        c.fire(tile)
                        return
        elif etype == EntityType.BREACH:
            for tile in c.get_attackable_tiles():
                if c.can_fire(tile):
                    bot_id = c.get_tile_builder_bot_id(tile)
                    if bot_id is not None and c.get_team(bot_id) != self.my_team:
                        c.fire(tile)
                        return
                    bld_id = c.get_tile_building_id(tile)
                    if bld_id is not None and c.get_team(bld_id) != self.my_team:
                        c.fire(tile)
                        return

    # ------------------------------------------------------------------
    # Movement
    # ------------------------------------------------------------------

    def _move_toward(self, c: Controller, target, build_roads=True) -> bool:
        """Greedy move toward target. If *build_roads* is True, lay roads as
        needed (costs 1 Ti + action cooldown). Returns True if moved."""
        if c.get_move_cooldown() > 0:
            return False
        my_pos = c.get_position()
        if my_pos == target:
            return True

        # don't burn all resources on roads — keep reserve for harvesters
        ti, _ax = c.get_global_resources()
        can_afford_road = build_roads and ti > 50

        primary = my_pos.direction_to(target)
        candidates = [primary, primary.rotate_left(), primary.rotate_right(),
                      primary.rotate_left().rotate_left(),
                      primary.rotate_right().rotate_right()]

        for d in candidates:
            if d == Direction.CENTRE:
                continue
            next_pos = my_pos.add(d)
            if next_pos.x < 0 or next_pos.x >= self.map_w or next_pos.y < 0 or next_pos.y >= self.map_h:
                continue
            if self.terrain[next_pos.y * self.map_w + next_pos.x] == T_WALL:
                continue

            if c.can_move(d):
                c.move(d)
                return True

            # try building a road first
            if can_afford_road and c.get_action_cooldown() == 0 and c.can_build_road(next_pos):
                c.build_road(next_pos)
                if c.can_move(d):
                    c.move(d)
                    return True
                return False

        return False

    # ------------------------------------------------------------------
    # Find nearest ore
    # ------------------------------------------------------------------

    def _find_nearest_ore(self):
        """Find nearest unclaimed ore, preferring titanium and closeness to core."""
        best = None
        best_score = float('inf')
        w = self.map_w
        for i in range(len(self.terrain)):
            t = self.terrain[i]
            if t != T_ORE_TI and t != T_ORE_AX:
                continue
            x = i % w
            y = i // w
            if (x, y) in self.claimed_ores:
                continue
            pos = Position(x, y)
            dist_to_core = self.core_pos.distance_squared(pos)
            type_bonus = 0 if t == T_ORE_TI else 10000
            score = dist_to_core + type_bonus
            if score < best_score:
                best_score = score
                best = pos
        return best

    # ------------------------------------------------------------------
    # Intel marker
    # ------------------------------------------------------------------

    def _place_intel_marker(self, c: Controller):
        if self.marker_placed_this_round:
            return
        my_pos = c.get_position()
        if not c.can_place_marker(my_pos):
            return

        # priority: enemy core > ore > territory
        if self.enemy_core_pos and self.enemy_core_pos != infer_enemy_core(self.core_pos, self.map_w, self.map_h):
            # we have a confirmed (not just inferred) enemy core position
            c.place_marker(my_pos, encode_marker(M_ENEMY_CORE,
                           self.enemy_core_pos.x, self.enemy_core_pos.y))
            self.marker_placed_this_round = True
            return

        # broadcast nearest unclaimed ore
        w = self.map_w
        for i in range(len(self.terrain)):
            t = self.terrain[i]
            if t in (T_ORE_TI, T_ORE_AX):
                x = i % w
                y = i // w
                if (x, y) not in self.claimed_ores:
                    sub = 0 if t == T_ORE_TI else 1
                    c.place_marker(my_pos, encode_marker(M_ORE, x, y, sub))
                    self.marker_placed_this_round = True
                    return

        # default: territory claim
        c.place_marker(my_pos, encode_marker(M_TERRITORY, my_pos.x, my_pos.y, self.role or 0))
        self.marker_placed_this_round = True
