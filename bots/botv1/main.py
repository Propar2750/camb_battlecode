"""Bot v1 — role-based bot with fixed bulletin-board marker.

The core reserves one tile ("bulletin board") to the WEST (left) of its
footprint.  Every spawn turn the core writes the new bot's ROLE to that
marker.  Bots read it on their first run() and store their role.

Marker encoding (2 bits of the u32 value):
  1 = harvester builder
  2 = attacker
  3 = defender
  0 = idle (no spawn this turn)
"""

import heapq
import random

from cambc import Controller, Direction, EntityType, Environment, Position

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DIRECTIONS = [d for d in Direction if d != Direction.CENTRE]
CARDINALS = [Direction.NORTH, Direction.EAST, Direction.SOUTH, Direction.WEST]
DIAGONALS = [
    Direction.NORTHEAST,
    Direction.SOUTHEAST,
    Direction.SOUTHWEST,
    Direction.NORTHWEST,
]

ROLE_HARVESTER = 1
ROLE_ATTACKER = 2
ROLE_DEFENDER = 3
VALID_ROLES = (ROLE_HARVESTER, ROLE_ATTACKER, ROLE_DEFENDER)

# ---------------------------------------------------------------------------
# Entity codes (for local map entity layer)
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
# Terrain codes (for local map terrain layer)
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
# A* pathfinding (next-step only)
# ---------------------------------------------------------------------------

_DELTAS = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))

_IMPASSABLE_TERRAIN = frozenset((T_WALL,))

_IMPASSABLE_ENTITIES = frozenset((
    E_BARRIER, E_HARVESTER, E_FOUNDRY, E_MARKER,
    E_BUILDER_BOT, E_BUILDER_BOT + ENEMY_OFFSET,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    E_BARRIER + ENEMY_OFFSET, E_HARVESTER + ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET, E_CORE + ENEMY_OFFSET,
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET, E_LAUNCHER + ENEMY_OFFSET,
))

# ---------------------------------------------------------------------------
# Conveyor pathfinding constants
# ---------------------------------------------------------------------------

_CARDINAL_DELTAS = ((1, 0), (-1, 0), (0, 1), (0, -1))

_DELTA_TO_DIRECTION = {
    (0, -1): Direction.NORTH,
    (0, 1): Direction.SOUTH,
    (1, 0): Direction.EAST,
    (-1, 0): Direction.WEST,
}

EDGE_CONVEYOR = 0
EDGE_BRIDGE = 1

CONV_COST_EMPTY = 1
CONV_COST_UNKNOWN = 2
CONV_COST_ROAD = 1
CONV_COST_FRIENDLY_CONV = 15
CONV_COST_BRIDGE = 7

_CONV_IMPASSABLE = frozenset((
    E_CORE, E_HARVESTER, E_FOUNDRY, E_BARRIER, E_MARKER,
    E_CORE + ENEMY_OFFSET, E_HARVESTER + ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET, E_BARRIER + ENEMY_OFFSET,
    E_BRIDGE, E_BRIDGE + ENEMY_OFFSET,
    E_CONVEYOR + ENEMY_OFFSET, E_SPLITTER + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET, E_LAUNCHER + ENEMY_OFFSET,
))


def astar_next_step(sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h, temp_entity_map=None):
    """A* from (sx,sy) to (gx,gy). Returns (x,y) of the next step, or None."""
    if sx == gx and sy == gy:
        return None

    t_get = terrain_map.get
    e_get = entity_map.get
    te_get = temp_entity_map.get if temp_entity_map else None
    impass_t = _IMPASSABLE_TERRAIN
    impass_e = _IMPASSABLE_ENTITIES
    deltas = _DELTAS

    # --- Early check: if goal is impassable, retarget to nearest passable neighbor ---
    goal_key = (gx, gy)
    goal_blocked = (t_get(goal_key, 0) in impass_t
                    or e_get(goal_key, 0) in impass_e
                    or (te_get is not None and te_get(goal_key, 0) in impass_e))
    if goal_blocked:
        best_nb = None
        best_dist = float('inf')
        for dx, dy in deltas:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            nk = (nx, ny)
            if t_get(nk, 0) in impass_t:
                continue
            if e_get(nk, 0) in impass_e:
                continue
            if te_get is not None and te_get(nk, 0) in impass_e:
                continue
            dist = (nx - sx) ** 2 + (ny - sy) ** 2
            if dist < best_dist:
                best_dist = dist
                best_nb = (nx, ny)
        if best_nb is None:
            return None  # TODO: all neighbors of goal are also impassable — recalculate goal?
        gx, gy = best_nb
        if sx == gx and sy == gy:
            return None

    heap = []
    push = heapq.heappush
    pop = heapq.heappop

    h = max(abs(gx - sx), abs(gy - sy))
    push(heap, (h, 0, sx, sy))
    g_score = {(sx, sy): 0}
    came_from = {}
    counter = 1
    expansions = 0

    while heap:
        expansions += 1
        if expansions > 500:
            return None  # TODO: expansion cap hit — goal may be unreachable, trigger goal recalc?
        f, _, cx, cy = pop(heap)

        if cx == gx and cy == gy:
            # Walk came_from back to find the first step from start
            nx, ny = gx, gy
            while True:
                px, py = came_from[(nx, ny)]
                if px == sx and py == sy:
                    return (nx, ny)
                nx, ny = px, py

        cg = g_score.get((cx, cy))
        if cg is None or f > cg + max(abs(gx - cx), abs(gy - cy)):
            continue  # stale heap entry

        ng = cg + 1
        for dx, dy in deltas:
            nx, ny = cx + dx, cy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            key = (nx, ny)
            if t_get(key, 0) in impass_t:
                continue
            if e_get(key, 0) in impass_e:
                continue
            if te_get is not None and te_get(key, 0) in impass_e:
                continue
            old = g_score.get(key)
            if old is not None and ng >= old:
                continue
            g_score[key] = ng
            came_from[key] = (cx, cy)
            h = max(abs(gx - nx), abs(gy - ny))
            push(heap, (ng + h, counter, nx, ny))
            counter += 1

    return None  # TODO: no path found — goal is walled off, trigger goal recalc?


# ---------------------------------------------------------------------------
# Conveyor A* pathfinding (cardinal + bridge edges, full path)
# ---------------------------------------------------------------------------

def _get_core_adjacent_goals(cx, cy, terrain_map, entity_map, map_w, map_h, forbidden):
    """Return set of (x, y) tiles cardinally adjacent to the core 3x3 that can receive conveyors."""
    core_tiles = set()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            core_tiles.add((cx + dx, cy + dy))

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
            if t in (T_WALL, T_ORE_TI, T_ORE_AX):
                continue
            e = entity_map.get((nx, ny), E_NONE)
            if e in _CONV_IMPASSABLE:
                continue
            goals.add((nx, ny))
    return goals


def _has_wall_between(x1, y1, x2, y2, terrain_map):
    """Return True if at least one tile on the line between endpoints is a wall."""
    dx = x2 - x1
    dy = y2 - y1
    steps = max(abs(dx), abs(dy))
    if steps <= 1:
        return False
    for i in range(1, steps):
        t = i / steps
        ix = round(x1 + dx * t)
        iy = round(y1 + dy * t)
        if terrain_map.get((ix, iy), T_UNKNOWN) == T_WALL:
            return True
    return False


def conveyor_astar(sx, sy, goals, terrain_map, entity_map, map_w, map_h, forbidden):
    """Cardinal + bridge A* from (sx, sy) to any tile in goals.

    Returns full path as list of tuples:
      (x, y, EDGE_CONVEYOR) for conveyor steps
      (x, y, EDGE_BRIDGE, target_x, target_y) for bridge steps
    Returns None if no path found.  Path[0] is the first tile after start.
    """
    if not goals:
        return None
    if (sx, sy) in goals:
        return []

    # Pre-compute heuristic targets for speed
    goal_list = list(goals)

    def h(x, y):
        return min(abs(x - gx) + abs(y - gy) for gx, gy in goal_list)

    t_get = terrain_map.get
    e_get = entity_map.get
    impass = _CONV_IMPASSABLE

    def tile_cost(nx, ny):
        if (nx, ny) in forbidden:
            return -1
        t = t_get((nx, ny), T_UNKNOWN)
        if t in (T_WALL, T_ORE_TI, T_ORE_AX):
            return -1
        e = e_get((nx, ny), E_NONE)
        if e in impass:
            return -1
        if e == E_CONVEYOR:
            return CONV_COST_FRIENDLY_CONV
        if t == T_UNKNOWN:
            return CONV_COST_UNKNOWN
        if e == E_ROAD:
            return CONV_COST_ROAD
        return CONV_COST_EMPTY

    push = heapq.heappush
    pop = heapq.heappop
    heap = [(h(sx, sy), 0, sx, sy)]
    g_score = {(sx, sy): 0}
    # came_from: (nx, ny) -> (px, py, edge_type, extra...)
    # extra is (target_x, target_y) for bridge edges
    came_from = {}
    counter = 1
    expansions = 0

    while heap:
        expansions += 1
        if expansions > 800:
            return None
        f, _, cx, cy = pop(heap)

        if (cx, cy) in goals:
            # Reconstruct full path
            path = []
            nx, ny = cx, cy
            while (nx, ny) != (sx, sy):
                info = came_from[(nx, ny)]
                px, py = info[0], info[1]
                edge = info[2]
                if edge == EDGE_CONVEYOR:
                    path.append((nx, ny, EDGE_CONVEYOR))
                    nx, ny = px, py
                else:
                    # Bridge at (px, py) targeting (nx, ny)
                    path.append((px, py, EDGE_BRIDGE, nx, ny))
                    # Skip the bridge source — it's part of this step
                    if (px, py) == (sx, sy):
                        break
                    grandparent = came_from[(px, py)]
                    nx, ny = grandparent[0], grandparent[1]
            path.reverse()
            return path

        cg = g_score.get((cx, cy))
        if cg is None or f > cg + h(cx, cy):
            continue

        # --- Cardinal conveyor edges ---
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = cx + ddx, cy + ddy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            tc = tile_cost(nx, ny)
            if tc < 0:
                continue
            ng = cg + tc
            if ng < g_score.get((nx, ny), 999999):
                g_score[(nx, ny)] = ng
                came_from[(nx, ny)] = (cx, cy, EDGE_CONVEYOR)
                push(heap, (ng + h(nx, ny), counter, nx, ny))
                counter += 1

        # --- Bridge edges ---
        for ddx in range(-3, 4):
            for ddy in range(-3, 4):
                if ddx == 0 and ddy == 0:
                    continue
                if ddx * ddx + ddy * ddy > 9:
                    continue
                # Skip pure cardinal adjacents (already handled above, cheaper)
                if (ddx == 0 or ddy == 0) and abs(ddx) + abs(ddy) == 1:
                    continue
                nx, ny = cx + ddx, cy + ddy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                tc = tile_cost(nx, ny)
                if tc < 0:
                    continue
                if not _has_wall_between(cx, cy, nx, ny, terrain_map):
                    continue
                ng = cg + CONV_COST_BRIDGE
                if ng < g_score.get((nx, ny), 999999):
                    g_score[(nx, ny)] = ng
                    came_from[(nx, ny)] = (cx, cy, EDGE_BRIDGE, nx, ny)
                    push(heap, (ng + h(nx, ny), counter, nx, ny))
                    counter += 1

    return None


# ---------------------------------------------------------------------------
# Bulletin-board tile selection
# ---------------------------------------------------------------------------

def _pick_bulletin_tile(core_pos: Position, ct: Controller) -> Position:
    """Pick the bulletin tile — west of core, with fallbacks.

    Both core and bots call this with the same core_pos so they always agree.
    Prefers west; falls back east / north / south if tile is wall or ore.
    """
    map_w = ct.get_map_width()
    map_h = ct.get_map_height()
    candidates = [
        Position(core_pos.x - 2, core_pos.y),   # west  (primary — "left")
        Position(core_pos.x + 2, core_pos.y),   # east
        Position(core_pos.x, core_pos.y - 2),   # north
        Position(core_pos.x, core_pos.y + 2),   # south
    ]
    for pos in candidates:
        if pos.x < 0 or pos.x >= map_w or pos.y < 0 or pos.y >= map_h:
            continue
        env = ct.get_tile_env(pos)
        if env == Environment.EMPTY:
            return pos
    # fallback: first in-bounds candidate
    for pos in candidates:
        if 0 <= pos.x < map_w and 0 <= pos.y < map_h:
            return pos
    return candidates[0]
# TODO : Fix enviornment check . 


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------

class Player:
    def __init__(self):
        self.entity_type = None
        self.core_pos = None
        self.bulletin_tile = None

        # --- Core-only ---
        self.spawn_order = []
        self.num_spawned = 0

        # --- Local map ---
        self.my_team = None
        self.entity_map = {}   # dict[(x,y)] -> entity code (E_* or E_*+ENEMY_OFFSET)
        self.temp_entity_map = {}  # transient units (builder bots etc.) — rebuilt each turn
        self.terrain_map = {}  # dict[(x,y)] -> terrain code (T_*)

        # --- Bot-only ---
        self.role = None
        self.init_dir = (0, 0)  # direction from core at spawn time
        self.forbidden_tiles = set()
        self.unreachable_tiles = set()  # tiles A* failed to reach — skipped in goal selection
        self.goal = None  # (x, y) target position
        self._recalc_goal = False
        self._goal_is_ore = False  # True once goal is set to a titanium tile
        self._conveyor_mode = False # True if we are currently building a conveyor to the goal
        self._harvester_target = None  # (x, y) of ore tile to place harvester on
        self._conveyor_path = None    # cached conveyor A* path
        self._walk_waypoint = None    # (x, y) walking to bridge target

    # ------------------------------------------------------------------
    # One-time init
    # ------------------------------------------------------------------

    def _init_core(self, ct: Controller):
        self.core_pos = ct.get_position()
        self.my_team = ct.get_team()
        self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)

        self.spawn_order = list(CARDINALS)  # N, E, S, W

    def _init_bot(self, ct: Controller):
        self.my_team = ct.get_team()
        for eid in ct.get_nearby_units():
            if (ct.get_entity_type(eid) == EntityType.CORE
                    and ct.get_team(eid) == self.my_team):
                self.core_pos = ct.get_position(eid)
                break

        if self.core_pos is not None:
            bot_pos = ct.get_position()
            dx = bot_pos.x - self.core_pos.x
            dy = bot_pos.y - self.core_pos.y
            self.init_dir = ((dx > 0) - (dx < 0), (dy > 0) - (dy < 0))
            if self.init_dir == (0, 0):
                self.init_dir = (1, 0)

            self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)
            self.forbidden_tiles.add(
                (self.bulletin_tile.x, self.bulletin_tile.y)
            )

    # ------------------------------------------------------------------
    # Local map
    # ------------------------------------------------------------------

    def _update_local_map(self, ct):
        my_team = self.my_team
        terrain_map = self.terrain_map
        entity_map = self.entity_map
        env_to_terrain = _ENV_TO_TERRAIN
        etype_to_code = _ETYPE_TO_CODE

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
                # TODO : Checkout why are we checking self.entity_type here ?
                if t_code == T_ORE_TI and self.entity_type == EntityType.BUILDER_BOT and not self._goal_is_ore:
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
            # Cores are stationary — store permanently
            if code == E_CORE or code == E_CORE + ENEMY_OFFSET:
                entity_map[(epos.x, epos.y)] = code
            else:
                temp_entity_map[(epos.x, epos.y)] = code

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def run(self, ct: Controller) -> None:
        if self.entity_type is None:
            self.entity_type = ct.get_entity_type()
            if self.entity_type == EntityType.CORE:
                self._init_core(ct)
            elif self.entity_type == EntityType.BUILDER_BOT:
                self._init_bot(ct)

        if self.my_team is not None:
            self._update_local_map(ct)

        if self.entity_type == EntityType.CORE:
            self._run_core(ct)
        elif self.entity_type == EntityType.BUILDER_BOT:
            self._run_bot(ct)

    # ==================================================================
    #  CORE
    # ==================================================================

    def _decide_role(self, ct: Controller) -> int:
        # Placeholder text
        return VALID_ROLES[0]
        # TODO : ADD real logic 

    def _pick_spawn_direction(self, ct: Controller):
        """Next available spawn direction, or None."""
        idx = self.num_spawned % len(self.spawn_order)
        preferred = self.spawn_order[idx]
        if ct.can_spawn(self.core_pos.add(preferred)):
            return preferred
        for d in self.spawn_order:
            if ct.can_spawn(self.core_pos.add(d)):
                return d
        return None

    def _run_core(self, ct: Controller):
        # Stop after trying all 8 directions
        if self.num_spawned >= len(self.spawn_order):
            return

        can_act = ct.get_action_cooldown() == 0
        if not can_act:
            return

        # Spawn in the next direction in order
        spawn_dir = self.spawn_order[self.num_spawned]
        spawn_pos = self.core_pos.add(spawn_dir)

        role = self._decide_role(ct)
        if ct.can_place_marker(self.bulletin_tile):
            ct.place_marker(self.bulletin_tile, role)

        if ct.can_spawn(spawn_pos):
            ct.spawn_builder(spawn_pos)
        self.num_spawned += 1

    # ==================================================================
    #  BOT
    # ==================================================================

    def _run_bot(self, ct: Controller):
        # Read bulletin once on first run
        if self.role is None:
            self._read_bulletin(ct)

        if self.role == ROLE_HARVESTER:
            self._run_harvester(ct)
        elif self.role == ROLE_ATTACKER:
            self._run_attacker(ct)
        elif self.role == ROLE_DEFENDER:
            self._run_defender(ct)

    # ------------------------------------------------------------------
    # Bulletin reading
    # ------------------------------------------------------------------

    def _read_bulletin(self, ct: Controller):
        """Read the bulletin-board marker to learn role."""
        if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                if (ct.get_entity_type(bid) == EntityType.MARKER
                        and ct.get_team(bid) == ct.get_team()):
                    value = ct.get_marker_value(bid)
                    if value in VALID_ROLES:
                        self.role = value
                        return

        # Fallback — no readable bulletin
        self.role = ROLE_HARVESTER

    # ------------------------------------------------------------------
    # Role behaviors (stubs)
    # ------------------------------------------------------------------

    def _calculate_goal(self, ct: Controller):
        """Calculate goal: nearest titanium tile, or extend direction from core outward."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Check terrain_map for nearest titanium tile
        best = None
        best_dist = float('inf')
        for (tx, ty), t_code in self.terrain_map.items():
            if t_code == T_ORE_TI:
                if (tx, ty) in self.unreachable_tiles:
                    continue
                ent = self.entity_map.get((tx, ty), E_NONE)
                if ent == E_HARVESTER or ent == E_HARVESTER + ENEMY_OFFSET:
                    continue
                dist = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best = (tx, ty)

        if best is not None:
            self.goal = best
            self._goal_is_ore = True
            return

        # Fallback: extend init_dir from current position outward
        dx, dy = self.init_dir
        if dx == 0 and dy == 0:
            dx, dy = 1, 0

        gx, gy = pos.x, pos.y
        n = 0
        while True:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                break
            gx, gy = nx, ny
            n += 1
            if n > 10:
                break

        self.goal = (gx, gy)


    def update_goal_check(self, ct: Controller):
        # If we are in distance^2 16 of the goal and the goal is not ore, we recalculate the goal as in our exploring algorithm.
        # TODO : Also checks if goal was ore and we are near ore. then we execute build ore and change state to 
        if self.goal is None:
            return
        pos = ct.get_position()
        goal_x, goal_y = self.goal
        dist_sq = (pos.x - goal_x) ** 2 + (pos.y - goal_y) ** 2
        if dist_sq <= 16 and not self._goal_is_ore:
            self._recalc_goal = True
            

        '''     
        if dist_sq >= 225:
            # Then store the final goal . and calculate an intermediate goal at distance square 100 from us.
            # TODO : Add logic to change goal optimally
            self._recalc_goal = True
        '''


    def _run_harvester(self, ct: Controller):
        # If we stepped off the ore tile last turn, build the harvester now
        # TODO : Build barriers around the harvester
        if self._harvester_target is not None:
            tx, ty = self._harvester_target
            # Give up if something was already built there (harvester, conveyor, etc.)
            if self.entity_map.get((tx, ty), E_NONE) in _IMPASSABLE_ENTITIES:
                self._harvester_target = None
                self._goal_is_ore = False
                return
            target_pos = Position(tx, ty)
            # TODO: Improve this logic do not break road before building harvester
            if ct.can_destroy(target_pos):
                ct.destroy(target_pos)
            if ct.can_build_harvester(target_pos):
                ct.build_harvester(target_pos)
                self._harvester_target = None
                self._conveyor_mode = True
                self._goal_is_ore = False
            # Keep retrying next turn if can't build yet
            return

        # --- Conveyor building mode ---
        if self._conveyor_mode:
            self._run_conveyor_build(ct)
            return

        #TODO : Change logic to recalculate goal when you see an ore in the way
        if self.goal is None or self._recalc_goal:
            self._calculate_goal(ct)
            self._recalc_goal = False

        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        goal_x, goal_y = self.goal

        #TODO : Add logic if the goal is unreachable(Either wall or ore). For now, we just do nothing( IF num of steps trying to get there . LEADS to oscillation is > 100 ).
        # Reached the ore tile — step off onto an adjacent road, then build harvester next turn
        if pos.x == goal_x and pos.y == goal_y:
            if self._goal_is_ore:
                dirs = list(DIRECTIONS)
                random.shuffle(dirs)
                for d in dirs:
                    adj = pos.add(d)
                    if self.entity_map.get((adj.x, adj.y)) == E_ROAD and ct.can_move(d):
                        self._harvester_target = (goal_x, goal_y)
                        ct.move(d)
                        return
                # No road-adjacent movable tile found — wait (placeholder)
            return

        nxt = astar_next_step(pos.x, pos.y, goal_x, goal_y,
                               self.terrain_map, self.entity_map,
                               map_w, map_h, self.temp_entity_map)
        if nxt is None:
            self.unreachable_tiles.add(self.goal)
            self._recalc_goal = True
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        self.update_goal_check(ct)

        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Conveyor chain building (RETURN_TO_CORE)
    # ------------------------------------------------------------------

    def _run_conveyor_build(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        cx, cy = self.core_pos.x, self.core_pos.y

        # --- Walking to bridge target ---
        if self._walk_waypoint is not None:
            wx, wy = self._walk_waypoint
            if px == wx and py == wy:
                self._walk_waypoint = None
            else:
                nxt = astar_next_step(px, py, wx, wy,
                                       self.terrain_map, self.entity_map,
                                       map_w, map_h, self.temp_entity_map)
                if nxt is not None:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    if ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                return

        # --- Compute core-adjacent goal tiles ---
        goals = _get_core_adjacent_goals(cx, cy, self.terrain_map,
                                          self.entity_map, map_w, map_h,
                                          self.forbidden_tiles)
        if not goals:
            return

        # --- Compute conveyor A* path (empty list if already at goal) ---
        path = conveyor_astar(px, py, goals, self.terrain_map,
                               self.entity_map, map_w, map_h,
                               self.forbidden_tiles)
        if path is None:
            return

        # --- Determine direction for conveyor at current tile ---
        # path[0] is the next tile toward core; if at goal, point at core
        if len(path) > 0:
            next_x, next_y = path[0][0], path[0][1]
        else:
            # At goal tile — find adjacent core tile to point at
            next_x, next_y = px, py
            for ddx, ddy in _CARDINAL_DELTAS:
                ct_x, ct_y = px + ddx, py + ddy
                if cx - 1 <= ct_x <= cx + 1 and cy - 1 <= ct_y <= cy + 1:
                    next_x, next_y = ct_x, ct_y
                    break

        ddx = next_x - px
        ddy = next_y - py
        conv_dir = _DELTA_TO_DIRECTION.get((ddx, ddy))

        # --- Build conveyor at current tile if needed ---
        cur_ent = self.entity_map.get((px, py), E_NONE)
        if cur_ent != E_CONVEYOR and conv_dir is not None:
            my_pos = Position(px, py)
            # Destroy existing road/building first (free — no action cooldown)
            if cur_ent != E_NONE:
                if ct.can_destroy(my_pos):
                    ct.destroy(my_pos)
                else:
                    return
            if ct.can_build_conveyor(my_pos, conv_dir):
                ct.build_conveyor(my_pos, conv_dir)
                # If at goal, chain is complete
                if len(path) == 0:
                    self._conveyor_mode = False
                    self._conveyor_path = None
                    self._walk_waypoint = None
            return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            # At goal and already has conveyor — done
            self._conveyor_mode = False
            self._conveyor_path = None
            self._walk_waypoint = None
            return

        self._conveyor_path = path
        step = path[0]
        edge_type = step[2]

        if edge_type == EDGE_CONVEYOR:
            self._advance_to_next(ct, pos, step, map_w, map_h)
        elif edge_type == EDGE_BRIDGE:
            self._execute_bridge_step(ct, pos, step, path, map_w, map_h)

    def _advance_to_next(self, ct, pos, step, map_w, map_h):
        """Move toward the next tile in the conveyor path. Build road if needed."""
        step_x, step_y = step[0], step[1]
        target_pos = Position(step_x, step_y)

        # Check adjacency (action radius² ≤ 2)
        dist_sq = (pos.x - step_x) ** 2 + (pos.y - step_y) ** 2
        if dist_sq > 2:
            nxt = astar_next_step(pos.x, pos.y, step_x, step_y,
                                   self.terrain_map, self.entity_map,
                                   map_w, map_h, self.temp_entity_map)
            if nxt is not None:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return

        ent = self.entity_map.get((step_x, step_y), E_NONE)

        # Need a walkable surface to move onto
        if ent == E_NONE:
            if ct.can_build_road(target_pos):
                ct.build_road(target_pos)
            # Move onto road in same turn (move uses move_cooldown, not action_cooldown)
            move_dir = pos.direction_to(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # Tile already walkable (road, conveyor, etc.) — just move
        move_dir = pos.direction_to(target_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _execute_bridge_step(self, ct, pos, step, path, map_w, map_h):
        # Bridge step: (bridge_x, bridge_y, EDGE_BRIDGE, target_x, target_y)
        bridge_x, bridge_y = step[0], step[1]
        target_x, target_y = step[3], step[4]
        bridge_pos = Position(bridge_x, bridge_y)
        target_pos = Position(target_x, target_y)

        # Check adjacency to bridge position
        dist_sq = (pos.x - bridge_x) ** 2 + (pos.y - bridge_y) ** 2
        if dist_sq > 2:
            nxt = astar_next_step(pos.x, pos.y, bridge_x, bridge_y,
                                   self.terrain_map, self.entity_map,
                                   map_w, map_h, self.temp_entity_map)
            if nxt is not None:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return

        ent = self.entity_map.get((bridge_x, bridge_y), E_NONE)

        # Destroy existing building first (free — no action cooldown)
        if ent != E_NONE:
            if ct.can_destroy(bridge_pos):
                ct.destroy(bridge_pos)

        # Build bridge
        if ct.can_build_bridge(bridge_pos, target_pos):
            ct.build_bridge(bridge_pos, target_pos)
            self._walk_waypoint = (target_x, target_y)

    def _run_attacker(self, ct: Controller):

        move_dir = Direction.SOUTH 
        move_pos = ct.get_position().add(move_dir)
        # we need to place a conveyor or road to stand on, before we can move onto a tile
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _run_defender(self, ct: Controller):
        move_dir = Direction.EAST 
        move_pos = ct.get_position().add(move_dir)
        # we need to place a conveyor or road to stand on, before we can move onto a tile
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _random_walk(self, ct: Controller):
        """Simple random walk — placeholder for real role logic."""
        move_dir = random.choice(DIRECTIONS)
        move_pos = ct.get_position().add(move_dir)
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)