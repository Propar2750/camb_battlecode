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
# DONE : Handle if another bot came and built a harvester while you were reaching there.
# TODO : Checking if they conveyor line is full 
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

MAX_DEFENDER_QUEUE = 5  # cap to avoid over-spawning (each builder bot = +20% scaling)
DEFENDER_IDLE_LIMIT = 5  # self-destruct after this many idle turns
MAX_ATTACKERS = 5
ATTACKER_TI_THRESHOLD = 1500


def encode_bulletin(role, target_x=0, target_y=0):
    """Encode role + optional target position into a u32 marker value."""
    return role | (target_x << 18) | (target_y << 12)


def decode_bulletin(value):
    """Decode a u32 marker value into (role, target_x, target_y)."""
    role = value & 0x3
    target_x = (value >> 18) & 0x3F
    target_y = (value >> 12) & 0x3F
    return role, target_x, target_y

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

_BRIDGE_DELTAS = [(ddx, ddy) for ddx in range(-3, 4) for ddy in range(-3, 4)
                  if ddx*ddx + ddy*ddy <= 9 and not (ddx == 0 and ddy == 0)
                  and not ((ddx == 0 or ddy == 0) and abs(ddx) + abs(ddy) == 1)]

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
CONV_COST_MERGE_PENALTY = 5   # extra cost when merging into existing chain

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

# TODO: problem making A* complex , time limit exceeding , to shorten the path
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


def conveyor_astar(sx, sy, goals, terrain_map, entity_map, map_w, map_h, forbidden, cx=0, cy=0, merge_tiles=None):
    """Cardinal + bridge A* from (sx, sy) to any tile in goals or merge_tiles.

    Returns (path, is_merge) tuple:
      path: list of tuples — (x, y, EDGE_CONVEYOR) or (x, y, EDGE_BRIDGE, tx, ty)
      is_merge: True if path terminates at a merge tile (existing conveyor)
    When is_merge=True, the merge tile is NOT included in the path — the last
    path tile should build a conveyor pointing at the merge tile.
    Returns (None, False) if no path found.  Path[0] is the first tile after start.
    cx, cy = core center for O(1) heuristic (manhattan to core underestimates by ≤2).
    Uses flat arrays for g_score/came_from/goals/forbidden instead of dicts/sets for speed.
    """
    if merge_tiles is None:
        merge_tiles = set()
    if not goals and not merge_tiles:
        return None, False
    if (sx, sy) in goals:
        return [], False

    t_get = terrain_map.get
    e_get = entity_map.get
    impass = _CONV_IMPASSABLE

    # --- Flat arrays for goals/merge and forbidden ---
    size = map_w * map_h
    # goal_map: 0=nothing, 1=goal, 2=merge-only
    goal_map = bytearray(size)
    for (gx, gy) in goals:
        goal_map[gy * map_w + gx] = 1
    for (mx, my) in merge_tiles:
        mi = my * map_w + mx
        if goal_map[mi] == 0:
            goal_map[mi] = 2

    forbidden_map = bytearray(size)
    for (fx, fy) in forbidden:
        if 0 <= fx < map_w and 0 <= fy < map_h:
            forbidden_map[fy * map_w + fx] = 1

    def tile_cost(ni, nx, ny):
        if forbidden_map[ni]:
            return -1
        t = t_get((nx, ny), T_UNKNOWN)
        if t >= T_WALL:  # T_WALL=2, T_ORE_TI=3, T_ORE_AX=4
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

    # --- Flat arrays for g_score and came_from ---
    g_score = [999999] * size
    cf_parent = [-1] * size       # parent as flat index
    cf_is_bridge = bytearray(size)  # 0=conveyor, 1=bridge

    si = sy * map_w + sx
    g_score[si] = 0

    push = heapq.heappush
    pop = heapq.heappop
    h_cx, h_cy = cx, cy  # heuristic target (core center)
    heap = [(abs(sx - h_cx) + abs(sy - h_cy), 0, sx, sy)]
    counter = 1
    expansions = 0

    while heap:
        expansions += 1
        if expansions > 500:
            return None, False
        f, _, cur_x, cur_y = pop(heap)
        ci = cur_y * map_w + cur_x

        if goal_map[ci]:
            is_merge = goal_map[ci] == 2
            # --- Reconstruct path from flat arrays ---
            path = []
            ni = ci
            while ni != si:
                pi = cf_parent[ni]
                if cf_is_bridge[ni]:
                    # Bridge: source is parent (pi), target is this node (ni)
                    bx, by = pi % map_w, pi // map_w
                    tx, ty = ni % map_w, ni // map_w
                    path.append((bx, by, EDGE_BRIDGE, tx, ty))
                    if pi == si:
                        break
                    # Jump to grandparent — node before bridge source
                    gp = cf_parent[pi]
                    if cf_is_bridge[pi]:
                        # Consecutive bridge — let next iteration handle it
                        ni = pi
                    else:
                        ni = gp
                else:
                    nx, ny = ni % map_w, ni // map_w
                    path.append((nx, ny, EDGE_CONVEYOR))
                    ni = pi
            path.reverse()
            # For merge: remove the merge tile from path — bot should NOT build on it
            if is_merge and path and path[-1][0] == cur_x and path[-1][1] == cur_y:
                path.pop()
            return path, is_merge

        cg = g_score[ci]
        if f > cg + abs(cur_x - h_cx) + abs(cur_y - h_cy):
            continue  # stale heap entry

        # --- Cardinal conveyor edges ---
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = cur_x + ddx, cur_y + ddy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            ni = ny * map_w + nx
            tc = tile_cost(ni, nx, ny)
            if tc < 0:
                continue
            if goal_map[ni] == 2:
                tc = CONV_COST_MERGE_PENALTY
            ng = cg + tc
            if ng < g_score[ni]:
                g_score[ni] = ng
                cf_parent[ni] = ci
                cf_is_bridge[ni] = 0
                push(heap, (ng + abs(nx - h_cx) + abs(ny - h_cy), counter, nx, ny))
                counter += 1

        # --- Bridge edges (skip if no adjacent wall) ---
        has_adj_wall = False
        for ddx, ddy in _CARDINAL_DELTAS:
            if t_get((cur_x + ddx, cur_y + ddy), T_UNKNOWN) == T_WALL:
                has_adj_wall = True
                break
        if has_adj_wall:
            for ddx, ddy in _BRIDGE_DELTAS:
                nx, ny = cur_x + ddx, cur_y + ddy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                ni = ny * map_w + nx
                tc = tile_cost(ni, nx, ny)
                if tc < 0:
                    continue
                if not _has_wall_between(cur_x, cur_y, nx, ny, terrain_map):
                    continue
                ng = cg + CONV_COST_BRIDGE
                if ng < g_score[ni]:
                        g_score[ni] = ng
                        cf_parent[ni] = ci
                        cf_is_bridge[ni] = 1
                        push(heap, (ng + abs(nx - h_cx) + abs(ny - h_cy), counter, nx, ny))
                        counter += 1

    return None, False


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
        self._prev_core_hp = None
        self._building_hp_cache = {}
        self._defender_spawn_queue = 0
        self._defender_target = None
        self._attacker_count = 0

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
        self._conveyor_path = None    # cached conveyor A* path
        self._conveyor_cache_pos = None  # (x, y) when path was computed
        self._using_intermediate = False  # True if current path targets an intermediate point
        self._is_merge_chain = False  # True if current path merges into existing conveyor
        self._my_chain_tiles = set()  # tiles where THIS bot built conveyors in current chain
        self._walk_waypoint = None    # (x, y) walking to bridge target
        self._stall_count = 0         # consecutive A* failures (stall detector)
        self._harvester_pos = None    # (x, y) of harvester we just built
        self._barrier_queue = []      # positions needing barriers around harvester
        self._barrier_return_pos = None  # (x, y) to walk back to after placing barriers
        self._first_chain_piece_built = False  # True once first conveyor/bridge in chain is built

        # --- Defender bot ---
        self._defender_target_pos = None  # (x, y) assigned target from bulletin
        self._idle_turns = 0              # consecutive turns with nothing to heal

        # --- Attacker bot ---
        self._attacker_target = None      # (x, y) of enemy conveyor being targeted
        self._attacker_exploring = True   # True when in explore mode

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

    def _detect_damage(self, ct: Controller):
        """Track HP of core and nearby infrastructure; queue defenders on damage."""
        # --- Core HP tracking ---
        core_hp = ct.get_hp()
        if self._prev_core_hp is not None:
            hp_lost = self._prev_core_hp - core_hp
            if hp_lost > 0:
                num_needed = (hp_lost + 3) // 4
                self._defender_spawn_queue = min(
                    self._defender_spawn_queue + num_needed, MAX_DEFENDER_QUEUE
                )
                self._defender_target = (self.core_pos.x, self.core_pos.y)
        self._prev_core_hp = core_hp

        # --- Infrastructure HP tracking ---
        current_buildings = {}
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != self.my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.BRIDGE, EntityType.ROAD,
                             EntityType.ARMOURED_CONVEYOR, EntityType.HARVESTER):
                continue
            hp = ct.get_hp(bid)
            current_buildings[bid] = hp
            if bid in self._building_hp_cache and hp < self._building_hp_cache[bid]:
                if self._defender_spawn_queue == 0:
                    pos = ct.get_position(bid)
                    self._defender_target = (pos.x, pos.y)
                    self._defender_spawn_queue = min(
                        self._defender_spawn_queue + 1, MAX_DEFENDER_QUEUE
                    )
        self._building_hp_cache = current_buildings

    def _run_core(self, ct: Controller):
        self._detect_damage(ct)

        if ct.get_action_cooldown() != 0:
            return

        # Determine what to spawn
        if self._defender_spawn_queue > 0:
            role = ROLE_DEFENDER
            tx, ty = self._defender_target or (self.core_pos.x, self.core_pos.y)
            marker_val = encode_bulletin(role, tx, ty)
            self._defender_spawn_queue -= 1
        elif self.num_spawned < len(self.spawn_order):
            role = self._decide_role(ct)
            marker_val = encode_bulletin(role)
        elif self._attacker_count < MAX_ATTACKERS:
            ti, ax = ct.get_global_resources()
            if ti > ATTACKER_TI_THRESHOLD:
                role = ROLE_ATTACKER
                marker_val = encode_bulletin(role)
                self._attacker_count += 1
            else:
                return
        else:
            return

        spawn_dir = self._pick_spawn_direction(ct)
        if spawn_dir is None:
            return

        if ct.can_place_marker(self.bulletin_tile):
            ct.place_marker(self.bulletin_tile, marker_val)
        spawn_pos = self.core_pos.add(spawn_dir)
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
        """Read the bulletin-board marker to learn role (and target for defenders)."""
        if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                if (ct.get_entity_type(bid) == EntityType.MARKER
                        and ct.get_team(bid) == ct.get_team()):
                    value = ct.get_marker_value(bid)
                    role, target_x, target_y = decode_bulletin(value)
                    if role in VALID_ROLES:
                        self.role = role
                        if role == ROLE_DEFENDER and (target_x or target_y):
                            self._defender_target_pos = (target_x, target_y)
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
        last_good = None
        n = 0
        while n < 10:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                break
            gx, gy = nx, ny
            n += 1
            if self.terrain_map.get((nx, ny), T_UNKNOWN) == T_WALL:
                break
            if (gx, gy) not in self.unreachable_tiles:
                last_good = (gx, gy)

        if last_good is not None:
            self.goal = last_good
        else:
            # Every tile in this direction is bad — rotate
            self.init_dir = self._least_explored_dir(ct)
            dx2, dy2 = self.init_dir
            gx2 = max(0, min(pos.x + dx2 * 5, map_w - 1))
            gy2 = max(0, min(pos.y + dy2 * 5, map_h - 1))
            self.goal = (gx2, gy2)


    def _at_map_edge(self, ct: Controller):
        """Return True if current position is at the map edge in init_dir direction."""
        pos = ct.get_position()
        dx, dy = self.init_dir
        nx, ny = pos.x + dx, pos.y + dy
        return nx < 0 or nx >= ct.get_map_width() or ny < 0 or ny >= ct.get_map_height()

    def _least_explored_dir(self, ct: Controller):
        """Return the direction delta with the most unexplored tiles along a 15-tile ray."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        terrain_map = self.terrain_map
        best_count = -1
        best_dirs = []
        for d in DIRECTIONS:
            dx, dy = d.delta()
            count = 0
            x, y = pos.x, pos.y
            for _ in range(15):
                x += dx
                y += dy
                if x < 0 or x >= map_w or y < 0 or y >= map_h:
                    break
                if (x, y) not in terrain_map:
                    count += 1
            if count > best_count:
                best_count = count
                best_dirs = [d]
            elif count == best_count:
                best_dirs.append(d)
        return random.choice(best_dirs).delta()

    def update_goal_check(self, ct: Controller):
        # If we are in distance^2 16 of the goal and the goal is not ore, we recalculate the goal as in our exploring algorithm.
        # TODO : Also checks if goal was ore and we are near ore. then we execute build ore and change state to
        if self.goal is None:
            return
        pos = ct.get_position()
        goal_x, goal_y = self.goal
        dist_sq = (pos.x - goal_x) ** 2 + (pos.y - goal_y) ** 2
        if not self._goal_is_ore and not self._conveyor_mode:
            self.init_dir = self._least_explored_dir(ct)
        if dist_sq <= 16 and not self._goal_is_ore:
            if self._at_map_edge(ct):
                # Hit the edge — pick least-explored direction
                self.init_dir = self._least_explored_dir(ct)
            # Otherwise keep init_dir, just recalculate next intermediate goal
            self._recalc_goal = True


        '''
        if dist_sq >= 225:
            # Then store the final goal . and calculate an intermediate goal at distance square 100 from us.
            # TODO : Add logic to change goal optimally
            self._recalc_goal = True
        '''


    def _run_harvester(self, ct: Controller):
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

        # --- If goal is ore and we're cardinally adjacent, build harvester ---
        if self._goal_is_ore:
            ore_x, ore_y = goal_x, goal_y
            # If a friendly harvester already exists on the target ore, abandon and recalculate
            ent = self.entity_map.get((ore_x, ore_y), E_NONE)
            if ent == E_HARVESTER or ent == E_HARVESTER + ENEMY_OFFSET:
                self._goal_is_ore = False
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            # Enemy barrier on ore — can't destroy it, skip this tile
            if ent == E_BARRIER + ENEMY_OFFSET:
                self._goal_is_ore = False
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            dx, dy = ore_x - pos.x, ore_y - pos.y
            is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
            if is_cardinal_adj:
                ore_pos = Position(ore_x, ore_y)
                # Destroy road on ore if one was built accidentally
                if ct.can_destroy(ore_pos):
                    ct.destroy(ore_pos)
                if ct.can_build_harvester(ore_pos):
                    ct.build_harvester(ore_pos)
                    self._harvester_pos = (ore_x, ore_y)
                    self._conveyor_mode = True
                    self._my_chain_tiles = set()
                    self._goal_is_ore = False
                return

            # Retarget A* to nearest cardinal neighbor of the ore
            best_adj = None
            best_dist = float('inf')
            for ddx, ddy in _CARDINAL_DELTAS:
                ax, ay = ore_x + ddx, ore_y + ddy
                if ax < 0 or ax >= map_w or ay < 0 or ay >= map_h:
                    continue
                t = self.terrain_map.get((ax, ay), T_UNKNOWN)
                if t in (T_WALL, T_ORE_TI, T_ORE_AX):
                    continue
                dist = (ax - pos.x) ** 2 + (ay - pos.y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best_adj = (ax, ay)
            if best_adj is None:
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            goal_x, goal_y = best_adj

        # --- Reached non-ore goal ---
        if pos.x == goal_x and pos.y == goal_y:
            self.update_goal_check(ct)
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

        # Destroy enemy road if it's blocking our path
        move_ent = self.entity_map.get((nxt[0], nxt[1]), E_NONE)
        if move_ent == E_ROAD + ENEMY_OFFSET:
            if ct.can_destroy(move_pos):
                ct.destroy(move_pos)
            return

        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Conveyor chain helpers
    # ------------------------------------------------------------------

    def _abandon_conveyor_chain(self):
        """Reset all conveyor-building state (used on completion and stall recovery)."""
        self._stall_count = 0
        self._conveyor_mode = False
        self._conveyor_path = None
        self._conveyor_cache_pos = None
        self._is_merge_chain = False
        self._my_chain_tiles = set()
        self._walk_waypoint = None
        self._recalc_goal = True
        self._goal_is_ore = False
        self._harvester_pos = None
        self._barrier_queue = []
        self._barrier_return_pos = None
        self._first_chain_piece_built = False

    # ------------------------------------------------------------------
    # Conveyor chain building (RETURN_TO_CORE)
    # ------------------------------------------------------------------

    def _queue_harvester_barriers(self, px, py, map_w, map_h):
        """Compute barrier positions around the harvester and set return point."""
        self._barrier_return_pos = (px, py)
        hx, hy = self._harvester_pos
        for ddx, ddy in _CARDINAL_DELTAS:
            bx, by = hx + ddx, hy + ddy
            if (bx, by) == (px, py):
                continue  # skip tile with the conveyor/bridge we just built
            if bx < 0 or bx >= map_w or by < 0 or by >= map_h:
                continue
            t = self.terrain_map.get((bx, by), T_UNKNOWN)
            if t in (T_WALL, T_ORE_TI, T_ORE_AX):
                continue
            ent = self.entity_map.get((bx, by), E_NONE)
            if ent in (E_HARVESTER, E_CONVEYOR, E_BRIDGE, E_ARMOURED_CONVEYOR, E_SPLITTER):
                continue
            self._barrier_queue.append((bx, by))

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
                    self._stall_count = 0
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    # Destroy enemy road if blocking
                    move_ent = self.entity_map.get((nxt[0], nxt[1]), E_NONE)
                    if move_ent == E_ROAD + ENEMY_OFFSET:
                        if ct.can_destroy(move_pos):
                            ct.destroy(move_pos)
                        return
                    if ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                else:
                    self._stall_count += 1
                    if self._stall_count >= 3:
                        self._abandon_conveyor_chain()
                return

        # --- Place pending barriers around harvester ---
        if self._barrier_queue:
            bx, by = self._barrier_queue[0]
            dist_sq = (bx - px) ** 2 + (by - py) ** 2
            if dist_sq == 0:
                # Standing ON the barrier target — move off to an adjacent tile first
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        break
                return
            if dist_sq <= 2:
                # In range — build barrier
                barrier_pos = Position(bx, by)
                ent = self.entity_map.get((bx, by), E_NONE)
                # Don't destroy conveyors/bridges/harvesters that appeared since queue was built
                if ent in (E_HARVESTER, E_CONVEYOR, E_BRIDGE, E_ARMOURED_CONVEYOR, E_SPLITTER):
                    self._barrier_queue.pop(0)
                    return
                # Check cost first — if we can't afford it, wait without destroying anything
                ti, ax = ct.get_global_resources()
                barrier_cost = ct.get_barrier_cost()
                if ti < barrier_cost[0] or ax < barrier_cost[1]:
                    return  # can't afford yet, wait
                # We can afford — destroy existing entity if needed, then build
                if ent != E_NONE:
                    if ct.can_destroy(barrier_pos):
                        ct.destroy(barrier_pos)
                if ct.can_build_barrier(barrier_pos):
                    ct.build_barrier(barrier_pos)
                    self._barrier_queue.pop(0)
                return
            else:
                # Out of range — move toward barrier position
                nxt = astar_next_step(px, py, bx, by,
                                       self.terrain_map, self.entity_map,
                                       map_w, map_h, self.temp_entity_map)
                if nxt is not None:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    # Don't step onto or build a road on the barrier target itself
                    if (nxt[0], nxt[1]) == (bx, by):
                        return  # adjacent now (dist_sq ≤ 2), will build next turn
                    if ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                else:
                    self._barrier_queue.pop(0)  # unreachable, skip
                return

        # --- Walk back to conveyor chain position after placing barriers ---
        if self._barrier_return_pos is not None:
            rx, ry = self._barrier_return_pos
            if px == rx and py == ry:
                # Back at the conveyor tile — clear and resume
                self._barrier_return_pos = None
            else:
                nxt = astar_next_step(px, py, rx, ry,
                                       self.terrain_map, self.entity_map,
                                       map_w, map_h, self.temp_entity_map)
                if nxt is not None:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    if ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                else:
                    # Can't path back, just resume from here
                    self._barrier_return_pos = None
                return

        # --- Compute core-adjacent goal tiles ---
        goals = _get_core_adjacent_goals(cx, cy, self.terrain_map,
                                          self.entity_map, map_w, map_h,
                                          self.forbidden_tiles)

        # --- Fix 4: Intermediate targets for long distances ---
        manhattan = abs(px - cx) + abs(py - cy)
        using_intermediate = False
        if manhattan > 7:
            dx = cx - px
            dy = cy - py
            mag = max(abs(dx), abs(dy), 1)
            int_x = px + round(dx * 7 / mag)
            int_y = py + round(dy * 7 / mag)
            temp_goals = set()
            for ddx in range(-2, 3):
                for ddy in range(-2, 3):
                    tx, ty = int_x + ddx, int_y + ddy
                    if 0 <= tx < map_w and 0 <= ty < map_h:
                        t = self.terrain_map.get((tx, ty), T_UNKNOWN)
                        if t not in (T_WALL, T_ORE_TI, T_ORE_AX):
                            temp_goals.add((tx, ty))
            if temp_goals:
                use_goals = temp_goals
                using_intermediate = True
            else:
                use_goals = goals
        else:
            use_goals = goals
        self._using_intermediate = using_intermediate

        # --- Build merge_tiles: known friendly conveyors (not on intermediate paths) ---
        merge_tiles = set()
        if not using_intermediate:
            for tile_pos, ent in self.entity_map.items():
                if ent == E_CONVEYOR:
                    merge_tiles.add(tile_pos)
            # Don't merge into a tile we're standing on
            merge_tiles.discard((px, py))
            # Don't merge into conveyors this bot built in the current chain
            merge_tiles -= self._my_chain_tiles

        if not use_goals and not merge_tiles:
            return

        # --- Fix 3b: Cache path, only recompute when position changes ---
        if (self._conveyor_path is not None
                and self._conveyor_cache_pos == (px, py)):
            path = self._conveyor_path
        else:
            path, is_merge = conveyor_astar(px, py, use_goals, self.terrain_map,
                                   self.entity_map, map_w, map_h,
                                   self.forbidden_tiles, cx, cy,
                                   merge_tiles=merge_tiles)
            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)
            self._is_merge_chain = is_merge
        if path is None:
            return

        # --- Determine direction for conveyor at current tile ---
        # path[0] is the next tile toward core; if at goal, point at core/merge tile
        if len(path) > 0:
            next_x, next_y = path[0][0], path[0][1]
        else:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                return
            if self._is_merge_chain:
                # At last tile before merge — find the adjacent merge conveyor
                # (must NOT be one we built ourselves in this chain)
                next_x, next_y = px, py
                for ddx_m, ddy_m in _CARDINAL_DELTAS:
                    mx, my = px + ddx_m, py + ddy_m
                    if (self.entity_map.get((mx, my), E_NONE) == E_CONVEYOR
                            and (mx, my) not in self._my_chain_tiles):
                        next_x, next_y = mx, my
                        break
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
                self._my_chain_tiles.add((px, py))
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                # After first chain piece: queue barriers around the harvester
                if not self._first_chain_piece_built and self._harvester_pos is not None:
                    self._first_chain_piece_built = True
                    self._queue_harvester_barriers(px, py, map_w, map_h)
                # If at real goal (core-adjacent or merge endpoint), chain is complete
                if len(path) == 0 and not using_intermediate:
                    self._abandon_conveyor_chain()
                    return
                # Fix 3a: After building conveyor, also try to move forward
                # Don't move if we have barriers to place first
                if not self._barrier_queue and len(path) > 0 and path[0][2] == EDGE_CONVEYOR:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                return
            # At goal and already has conveyor — done
            self._abandon_conveyor_chain()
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
                self._stall_count = 0
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                # Destroy enemy road if blocking
                move_ent = self.entity_map.get((nxt[0], nxt[1]), E_NONE)
                if move_ent == E_ROAD + ENEMY_OFFSET:
                    if ct.can_destroy(move_pos):
                        ct.destroy(move_pos)
                    return
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            else:
                self._stall_count += 1
                if self._stall_count >= 3:
                    self._abandon_conveyor_chain()
            return

        ent = self.entity_map.get((step_x, step_y), E_NONE)

        # Destroy enemy road blocking our path
        if ent == E_ROAD + ENEMY_OFFSET:
            if ct.can_destroy(target_pos):
                ct.destroy(target_pos)
            return  # next turn we'll build our own road/conveyor here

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
                self._stall_count = 0
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                # Destroy enemy road if blocking
                move_ent = self.entity_map.get((nxt[0], nxt[1]), E_NONE)
                if move_ent == E_ROAD + ENEMY_OFFSET:
                    if ct.can_destroy(move_pos):
                        ct.destroy(move_pos)
                    return
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            else:
                self._stall_count += 1
                if self._stall_count >= 3:
                    self._abandon_conveyor_chain()
            return

        ent = self.entity_map.get((bridge_x, bridge_y), E_NONE)

        # Destroy existing building first (free — no action cooldown)
        if ent != E_NONE:
            if ct.can_destroy(bridge_pos):
                ct.destroy(bridge_pos)

        # Build bridge
        if ct.can_build_bridge(bridge_pos, target_pos):
            ct.build_bridge(bridge_pos, target_pos)
            self._stall_count = 0
            self._walk_waypoint = (target_x, target_y)
            # After first chain piece: queue barriers around the harvester
            if not self._first_chain_piece_built and self._harvester_pos is not None:
                self._first_chain_piece_built = True
                self._queue_harvester_barriers(pos.x, pos.y, map_w, map_h)

    def _calculate_explore_goal(self, ct: Controller):
        """Calculate exploration goal: extend init_dir outward (no ore search)."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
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
        self._goal_is_ore = False

    def _run_attacker(self, ct: Controller):
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Always scan for enemy conveyors ---
        best_target = None
        best_dist = float('inf')
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) == self.my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR):
                continue
            bpos = ct.get_position(bid)
            dist = (bpos.x - pos.x) ** 2 + (bpos.y - pos.y) ** 2
            if dist < best_dist:
                best_dist = dist
                best_target = (bpos.x, bpos.y)

        if best_target is not None:
            self._attacker_target = best_target
            self._attacker_exploring = False

        # --- Attack mode ---
        if self._attacker_target is not None:
            tx, ty = self._attacker_target
            # Standing on target — fire
            if pos.x == tx and pos.y == ty:
                if ct.can_fire(pos):
                    ct.fire(pos)
                return
            # Check if target still exists (if in vision)
            target_pos = Position(tx, ty)
            if ct.is_in_vision(target_pos):
                ent = self.entity_map.get((tx, ty), E_NONE)
                enemy_conveyors = (E_CONVEYOR + ENEMY_OFFSET,
                                   E_SPLITTER + ENEMY_OFFSET,
                                   E_ARMOURED_CONVEYOR + ENEMY_OFFSET)
                if ent not in enemy_conveyors:
                    self._attacker_target = None
                    self._attacker_exploring = True
                    return
            # Pathfind toward target
            nxt = astar_next_step(pos.x, pos.y, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
            if nxt is not None:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                # Destroy enemy road if blocking
                move_ent = self.entity_map.get((nxt[0], nxt[1]), E_NONE)
                if move_ent == E_ROAD + ENEMY_OFFSET:
                    if ct.can_destroy(move_pos):
                        ct.destroy(move_pos)
                    return
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return

        # --- Explore mode ---
        if self.goal is None or self._recalc_goal:
            self._calculate_explore_goal(ct)
            self._recalc_goal = False

        if self.goal is None:
            return

        goal_x, goal_y = self.goal
        if pos.x == goal_x and pos.y == goal_y:
            self.update_goal_check(ct)
            return

        nxt = astar_next_step(pos.x, pos.y, goal_x, goal_y,
                              self.terrain_map, self.entity_map,
                              map_w, map_h, self.temp_entity_map)
        if nxt is None:
            self._recalc_goal = True
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        self.update_goal_check(ct)

        # Destroy enemy road if blocking
        move_ent = self.entity_map.get((nxt[0], nxt[1]), E_NONE)
        if move_ent == E_ROAD + ENEMY_OFFSET:
            if ct.can_destroy(move_pos):
                ct.destroy(move_pos)
            return

        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _run_defender(self, ct: Controller):
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- 1. Heal any damaged friendly entity within action radius ---
        healed = False
        if ct.get_action_cooldown() == 0:
            for dx in range(-1, 2):
                for dy in range(-1, 2):
                    if dx * dx + dy * dy > 2:
                        continue
                    tx, ty = pos.x + dx, pos.y + dy
                    if tx < 0 or tx >= map_w or ty < 0 or ty >= map_h:
                        continue
                    heal_pos = Position(tx, ty)
                    if ct.can_heal(heal_pos):
                        ct.heal(heal_pos)
                        healed = True
                        self._idle_turns = 0
                        break
                if healed:
                    break

        # --- 2. Scan vision for nearest damaged friendly entity ---
        nearest_damaged = None
        nearest_dist = float('inf')
        has_damaged_in_vision = False

        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != self.my_team:
                continue
            if ct.get_hp(bid) < ct.get_max_hp(bid):
                has_damaged_in_vision = True
                bpos = ct.get_position(bid)
                dist = (bpos.x - pos.x) ** 2 + (bpos.y - pos.y) ** 2
                if dist < nearest_dist:
                    nearest_dist = dist
                    nearest_damaged = (bpos.x, bpos.y)

        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != self.my_team:
                continue
            if ct.get_hp(uid) < ct.get_max_hp(uid):
                has_damaged_in_vision = True
                upos = ct.get_position(uid)
                dist = (upos.x - pos.x) ** 2 + (upos.y - pos.y) ** 2
                if dist < nearest_dist:
                    nearest_dist = dist
                    nearest_damaged = (upos.x, upos.y)

        # --- 3. Self-destruct if idle too long ---
        if not has_damaged_in_vision and not healed:
            self._idle_turns += 1
            if self._idle_turns >= DEFENDER_IDLE_LIMIT:
                ct.self_destruct()
                return
        elif has_damaged_in_vision or healed:
            self._idle_turns = 0

        # --- 4. Decide movement target ---
        if nearest_damaged is not None:
            goal_x, goal_y = nearest_damaged
        elif self._defender_target_pos is not None:
            goal_x, goal_y = self._defender_target_pos
        else:
            goal_x, goal_y = self.core_pos.x, self.core_pos.y

        if pos.x == goal_x and pos.y == goal_y:
            return

        # --- 5. Pathfind and move ---
        nxt = astar_next_step(pos.x, pos.y, goal_x, goal_y,
                              self.terrain_map, self.entity_map,
                              map_w, map_h, self.temp_entity_map)
        if nxt is None:
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        # Destroy enemy road if blocking
        move_ent = self.entity_map.get((nxt[0], nxt[1]), E_NONE)
        if move_ent == E_ROAD + ENEMY_OFFSET:
            if ct.can_destroy(move_pos):
                ct.destroy(move_pos)
            return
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