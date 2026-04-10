"""Bot v5"""
# DONE : Handle if another bot came and built a harvester while you were reaching there.
# TODO : Checking if they conveyor line is full 
import heapq
import random
import sys

from cambc import Controller, Direction, EntityType, Environment, Position, ResourceType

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

ASTAR_BUDGET_PER_ROUND = 350  # max expansions per round; tune as needed
ASTAR_TOTAL_EXPANSION_CAP = 2000  # cumulative cap across rounds before giving up
CONV_ASTAR_BUDGET_PER_ROUND = 200  # conveyor A* expansions per round
CONV_ASTAR_TOTAL_CAP = 3000  # conveyor A* cumulative cap

# ---------------------------------------------------------------------------
# Spawn configuration
# ---------------------------------------------------------------------------

INITIAL_HARVESTERS = 4          # harvesters spawned unconditionally at start
INITIAL_HARVESTER_TI_THRESHOLD = 0  # no resource gate for initial harvesters

MAX_SCOUTS = 2
SCOUT_TI_THRESHOLD = 300
SCOUT_ROUND_THRESHOLD = 75       # min round before spawning scouts

MAX_HARVESTERS = 8              # total harvesters (including initial)
HARVESTER_TI_THRESHOLD = 400
HARVESTER_ROUND_THRESHOLD = 100   # min round before spawning extra harvesters

MAX_ATTACKERS = 1
ATTACKER_TI_THRESHOLD = 500
ATTACKER_ROUND_THRESHOLD = 200    # min round before spawning attackers

MAX_HARVESTERS_AX = 1             # max axionite harvesters
HARVESTER_AX_TI_THRESHOLD = 700   # Ti needed before spawning ax harvesters
HARVESTER_AX_ROUND_THRESHOLD = 400  # min round before spawning ax harvesters

ROLE_HARVESTER = 1
ROLE_ATTACKER = 2
ROLE_DEFENDER = 3
ROLE_SCOUT = 4
ROLE_HARVESTER_AX = 5
ROLE_FOUNDRY_BUILDER = 6
ROLE_MARKER_GUARD = 7
VALID_ROLES = (ROLE_HARVESTER, ROLE_ATTACKER, ROLE_DEFENDER, ROLE_SCOUT, ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER, ROLE_MARKER_GUARD)

# Symmetry types (stored in bits 3-4 of bulletin marker)
SYM_ROTATION = 1    # 180° rotation: (W-1-x, H-1-y)
SYM_VERTICAL = 2    # vertical (top-bottom) reflection: (x, H-1-y)
SYM_HORIZONTAL = 3  # horizontal (left-right) reflection: (W-1-x, y)

# Bulletin marker encoding:
#   bits 0-2: role (1-4), 0 = scout report (no role)
#   bits 3-4: symmetry (0 = unknown, 1-3 = see SYM_* above)
# Value = (symmetry << 3) | role

# ---------------------------------------------------------------------------
# Entity codes (for local map entity layer)
# ---------------------------------------------------------------------------

# Integer codes for entities stored in the local map's entity layer.
# Enemy entities are stored as base_code + ENEMY_OFFSET (16).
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

# Integer codes for terrain stored in the local map's terrain layer.
# T_UNKNOWN = tile not yet observed (default for unseen tiles).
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
_DIRECTION_TO_DELTA = {v: k for k, v in _DELTA_TO_DIRECTION.items()}

# Edge types in conveyor A* path representation
EDGE_CONVEYOR = 0  # normal cardinal conveyor step
EDGE_BRIDGE = 1    # bridge hop over walls (dist² ≤ 9)

# Costs for conveyor A* — tuned to prefer roads/empty > bridges > reusing conveyors
CONV_COST_EMPTY = 1
CONV_COST_UNKNOWN = 2       # slightly penalize unexplored tiles
CONV_COST_ROAD = 1
CONV_COST_ORE_TI = 4         # penalty for routing over titanium ore
CONV_COST_ORE_AX = 8         # passable but expensive (higher than Ti ore)
CONV_COST_BRIDGE = 7         # bridges are expensive but bypass walls
CONV_COST_MERGE_PENALTY = 5  # extra cost when merging into existing chain
CONV_COST_ENEMY_CONV = 12      # enemy conveyor/splitter: 20 HP / 2 dmg = 10 rounds
CONV_COST_ENEMY_BRIDGE = 12    # enemy bridge: 20 HP / 2 dmg = 10 rounds
CONV_COST_ENEMY_ARMOURED = 30  # enemy armoured conveyor: 50 HP / 2 dmg = 25 rounds

_CONV_IMPASSABLE = frozenset((
    E_CORE, E_HARVESTER, E_FOUNDRY, E_BARRIER, E_MARKER,
    E_CORE + ENEMY_OFFSET, E_HARVESTER + ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET, E_BARRIER + ENEMY_OFFSET,
    E_BRIDGE,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET, E_LAUNCHER + ENEMY_OFFSET,
))

def dbg(*args):
    print(*args, file=sys.stderr)
    
def astar(sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h,
          temp_entity_map=None, saved_state=None):
    """A* from (sx,sy) to (gx,gy). Returns:
    - (x, y) tuple: next step toward goal
    - 1: already at goal
    - 2: goal tile is impassable
    - 3: total expansion cap reached (path too complex)
    - 4: goal is unreachable (walled off)
    - (5, heap, g_score, came_from, counter, total_expansions): budget exhausted,
      resume next round by passing this as saved_state"""
    if sx == gx and sy == gy:
        return 1

    t_get = terrain_map.get
    e_get = entity_map.get
    te_get = temp_entity_map.get if temp_entity_map else None
    impass_t = _IMPASSABLE_TERRAIN
    impass_e = _IMPASSABLE_ENTITIES
    deltas = _DELTAS

    # --- Early check: if goal is impassable ---
    goal_key = (gx, gy)
    goal_blocked = (t_get(goal_key, 0) in impass_t
                    or e_get(goal_key, 0) in impass_e
                    or (te_get is not None and te_get(goal_key, 0) in impass_e))
    if goal_blocked:
        return 2

    push = heapq.heappush
    pop = heapq.heappop

    if saved_state is not None:
        # Resume from saved state
        _, heap, g_score, came_from, counter, total_expansions = saved_state
    else:
        # Fresh start
        heap = []
        h = max(abs(gx - sx), abs(gy - sy))
        push(heap, (h, 0, sx, sy))
        g_score = {(sx, sy): 0}
        came_from = {}
        counter = 1
        total_expansions = 0

    expansions = 0
    budget = ASTAR_BUDGET_PER_ROUND

    while heap:
        if expansions >= budget:
            return (5, heap, g_score, came_from, counter, total_expansions)
        if total_expansions >= ASTAR_TOTAL_EXPANSION_CAP:
            return 3
        f, _, cx, cy = pop(heap)
        expansions += 1
        total_expansions += 1

        if cx == gx and cy == gy:
            # Walk came_from back — validate each tile is still passable
            nx, ny = gx, gy
            while True:
                pk = (nx, ny)
                if (t_get(pk, 0) in impass_t or e_get(pk, 0) in impass_e
                        or (te_get is not None and te_get(pk, 0) in impass_e)):
                    break  # path is stale — a tile became blocked
                px, py = came_from[(nx, ny)]
                if px == sx and py == sy:
                    return (nx, ny)
                nx, ny = px, py
            # Path blocked — treat as unreachable so harness retries
            return 4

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

    return 4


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
            if t == T_WALL:
                continue
            e = entity_map.get((nx, ny), E_NONE)
            if e in _CONV_IMPASSABLE:
                continue
            goals.add((nx, ny))
    return goals


def _has_wall_between(x1, y1, x2, y2, terrain_map, entity_map):
    """Return True if at least one tile on the line between endpoints is a wall, titanium ore, or harvester."""
    dx = x2 - x1
    dy = y2 - y1
    steps = max(abs(dx), abs(dy))
    if steps <= 1:
        return False
    for i in range(1, steps):
        t = i / steps
        ix = round(x1 + dx * t)
        iy = round(y1 + dy * t)
        mid_t = terrain_map.get((ix, iy), T_UNKNOWN)
        if mid_t == T_WALL or mid_t == T_ORE_TI:
            return True
        mid_e = entity_map.get((ix, iy), E_NONE)
        if mid_e == E_HARVESTER:
            return True
    return False


def conveyor_astar(sx, sy, goals, terrain_map, entity_map, map_w, map_h, forbidden, cx=0, cy=0, merge_tiles=None, saved_state=None):
    """Cardinal + bridge A* from (sx, sy) to any tile in goals or merge_tiles.

    Returns (path, is_merge) tuple:
      path: list of tuples — (x, y, EDGE_CONVEYOR) or (x, y, EDGE_BRIDGE, tx, ty)
            OR ("resume", ...) tuple when budget exhausted (caller should save & retry)
      is_merge: True if path terminates at a merge tile (existing conveyor)
    Returns (None, False) if no path found.  Path[0] is the first tile after start.
    cx, cy = core center for O(1) heuristic (manhattan to core underestimates by ≤2).
    Uses flat arrays for g_score/came_from instead of dicts for speed.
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

    def tile_cost(nx, ny):
        if (nx, ny) in forbidden:
            return -1
        t = t_get((nx, ny), T_UNKNOWN)
        if t == T_WALL:
            return -1
        # Check entities BEFORE ore terrain — a harvester/foundry on ore is impassable
        e = e_get((nx, ny), E_NONE)
        if e in impass:
            return -1
        if e == E_CONVEYOR + ENEMY_OFFSET or e == E_SPLITTER + ENEMY_OFFSET:
            return CONV_COST_ENEMY_CONV
        if e == E_BRIDGE + ENEMY_OFFSET:
            return CONV_COST_ENEMY_BRIDGE
        if e == E_ARMOURED_CONVEYOR + ENEMY_OFFSET:
            return CONV_COST_ENEMY_ARMOURED
        if e == E_CONVEYOR:
            return -1  # never route through existing friendly conveyors
        if t == T_ORE_TI:
            return CONV_COST_ORE_TI
        if t == T_ORE_AX:
            return CONV_COST_ORE_AX
        if t == T_UNKNOWN:
            return CONV_COST_UNKNOWN
        if e == E_ROAD:
            return CONV_COST_ROAD
        return CONV_COST_EMPTY

    push = heapq.heappush
    pop = heapq.heappop
    h_cx, h_cy = cx, cy  # heuristic target (core center)

    if saved_state is not None:
        # Resume from saved state
        _, heap, g_score, cf_parent, cf_is_bridge, counter, total_expansions, all_goals, si = saved_state
    else:
        # Fresh start
        all_goals = goals | merge_tiles if merge_tiles else goals
        size = map_w * map_h
        g_score = [999999] * size
        cf_parent = [-1] * size
        cf_is_bridge = bytearray(size)
        si = sy * map_w + sx
        g_score[si] = 0
        heap = [(abs(sx - h_cx) + abs(sy - h_cy), 0, sx, sy)]
        counter = 1
        total_expansions = 0

    expansions = 0
    budget = CONV_ASTAR_BUDGET_PER_ROUND

    while heap:
        expansions += 1
        total_expansions += 1
        if expansions > budget:
            return ("resume", heap, g_score, cf_parent, cf_is_bridge, counter, total_expansions, all_goals, si), False
        if total_expansions > CONV_ASTAR_TOTAL_CAP:
            return None, False
        f, _, cur_x, cur_y = pop(heap)
        ci = cur_y * map_w + cur_x

        if (cur_x, cur_y) in all_goals:
            is_merge = (cur_x, cur_y) in merge_tiles and (cur_x, cur_y) not in goals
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
            return path, is_merge

        cg = g_score[ci]
        if f > cg + abs(cur_x - h_cx) + abs(cur_y - h_cy):
            continue  # stale heap entry

        # --- Cardinal conveyor edges ---
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = cur_x + ddx, cur_y + ddy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in merge_tiles:
                tc = CONV_COST_MERGE_PENALTY
            else:
                tc = tile_cost(nx, ny)
                if tc < 0:
                    continue
            ng = cg + tc
            ni = ny * map_w + nx
            if ng < g_score[ni]:
                g_score[ni] = ng
                cf_parent[ni] = ci
                cf_is_bridge[ni] = 0
                push(heap, (ng + abs(nx - h_cx) + abs(ny - h_cy), counter, nx, ny))
                counter += 1

        # --- Bridge edges (skip if no adjacent wall) ---
        has_adj_wall = False
        for ddx, ddy in _CARDINAL_DELTAS:
            ax, ay = cur_x + ddx, cur_y + ddy
            adj_t = t_get((ax, ay), T_UNKNOWN)
            if adj_t == T_WALL or adj_t == T_ORE_TI or adj_t == T_ORE_AX:
                has_adj_wall = True
                break
            adj_e = e_get((ax, ay), E_NONE)
            if adj_e == E_HARVESTER or adj_e == E_FOUNDRY:
                has_adj_wall = True
                break
        if has_adj_wall:
            for ddx in range(-3, 4):
                for ddy in range(-3, 4):
                    if ddx == 0 and ddy == 0:
                        continue
                    if ddx * ddx + ddy * ddy > 9:
                        continue
                    if (ddx == 0 or ddy == 0) and abs(ddx) + abs(ddy) == 1:
                        continue
                    nx, ny = cur_x + ddx, cur_y + ddy
                    if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                        continue
                    if (nx, ny) in merge_tiles:
                        tc = CONV_COST_MERGE_PENALTY
                    else:
                        tc = tile_cost(nx, ny)
                        if tc < 0:
                            continue
                    if not _has_wall_between(cur_x, cur_y, nx, ny, terrain_map, entity_map):
                        continue
                    ng = cg + CONV_COST_BRIDGE
                    ni = ny * map_w + nx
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
    """Pick the bulletin tile — far diagonal backside of core (away from enemy).

    Both core and bots call this with the same core_pos so they always agree.
    Uses distance-2 diagonals (dist_sq=8, edge of core action radius) to keep
    the marker far from the frontline. When called by core, also validates
    can_place_marker; bots skip that check since their action radius differs.
    """
    map_w = ct.get_map_width()
    map_h = ct.get_map_height()
    cx, cy = core_pos.x, core_pos.y
    is_core = ct.get_entity_type() == EntityType.CORE

    # Direction away from enemy (toward our corner)
    dx = -1 if cx <= (map_w - 1) / 2 else 1
    dy = -1 if cy <= (map_h - 1) / 2 else 1

    # Far diagonals (distance 2 on each axis, dist_sq=8) — best backside first
    corner_candidates = [
        Position(cx + 2 * dx, cy + 2 * dy),   # backside corner (best)
        Position(cx + 2 * dx, cy - 2 * dy),   # same x-side, wrong y
        Position(cx - 2 * dx, cy + 2 * dy),   # same y-side, wrong x
        Position(cx - 2 * dx, cy - 2 * dy),   # opposite corner (worst)
    ]

    # Edge candidates — cardinal distance-2, then close diagonals (dist_sq≤5)
    edge_candidates = [
        Position(cx + 2 * dx, cy),             # cardinal along x
        Position(cx, cy + 2 * dy),             # cardinal along y
        Position(cx - 2 * dx, cy),             # cardinal opposite x
        Position(cx, cy - 2 * dy),             # cardinal opposite y
        Position(cx + dx, cy + dy),            # close diagonal backside
        Position(cx + dx, cy - dy),
        Position(cx - dx, cy + dy),
        Position(cx - dx, cy - dy),
        Position(cx + 2 * dx, cy + dy),        # knight-like positions
        Position(cx + dx, cy + 2 * dy),
        Position(cx - 2 * dx, cy + dy),
        Position(cx - dx, cy + 2 * dy),
        Position(cx + 2 * dx, cy - dy),
        Position(cx + dx, cy - 2 * dy),
        Position(cx - 2 * dx, cy - dy),
        Position(cx - dx, cy - 2 * dy),
    ]

    all_candidates = corner_candidates + edge_candidates

    my_team = ct.get_team()
    for pos in all_candidates:
        if pos.x < 0 or pos.x >= map_w or pos.y < 0 or pos.y >= map_h:
            continue
        env = ct.get_tile_env(pos)
        if env != Environment.EMPTY:
            continue
        # Skip tiles occupied by enemy buildings (e.g., road built over our marker)
        bid = ct.get_tile_building_id(pos)
        if bid is not None and ct.get_team(bid) != my_team:
            continue
        if is_core and not ct.can_place_marker(pos):
            continue
        return pos
    # fallback: first in-bounds candidate that core can place on (even on ore)
    for pos in all_candidates:
        if not (0 <= pos.x < map_w and 0 <= pos.y < map_h):
            continue
        bid = ct.get_tile_building_id(pos)
        if bid is not None and ct.get_team(bid) != my_team:
            continue
        if is_core and not ct.can_place_marker(pos):
            continue
        return pos
    return corner_candidates[0]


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
        self.num_harvesters_spawned = 0
        self.num_attackers_spawned = 0
        self.num_scouts_spawned = 0
        self.num_harvesters_ax_spawned = 0
        self.num_foundry_builders_spawned = 0
        self._marker_guard_spawned = False
        self._raw_ax_detected = False  # True when core sees raw axionite on nearby conveyors
        self.spawn_queue = []
        self._wait_turn = False        # True = skip one turn after spawn so bot can read bulletin
        self._known_symmetry = 0       # 0 = unknown, 1-3 = SYM_* (learned from scout)
        self._last_marker_value = None # last marker value placed on bulletin tile (for restoration)

        # --- Local map ---
        self.my_team = None
        self.entity_map = {}   # dict[(x,y)] -> entity code (E_* or E_*+ENEMY_OFFSET)
        self.temp_entity_map = {}  # transient units (builder bots etc.) — rebuilt each turn
        self.terrain_map = {}  # dict[(x,y)] -> terrain code (T_*)

        # --- Bot-only state ---
        self.role = None              # ROLE_HARVESTER / ROLE_ATTACKER / ROLE_DEFENDER / ROLE_SCOUT
        self.known_symmetry = 0       # 0 = unknown, 1-3 = SYM_* (decoded from bulletin)
        self.init_dir = (0, 0)        # exploration direction (away from core at spawn)
        self.forbidden_tiles = set()  # tiles we must never build on (e.g., bulletin tile)
        self.unreachable_tiles = set()  # tiles A* failed to reach — skipped in goal selection
        self._visited_tiles = set()   # tiles bot has been on, prevents intermediate oscillation
        self.goal = None              # (x, y) current navigation target
        self._recalc_goal = False     # flag: recalculate goal next tick
        self._stuck_pos = None        # last recorded position for stuck detection
        self._stuck_count = 0         # rounds spent at the same position
        self._goal_is_ore = False     # True when goal is a titanium tile (not just exploring)
        # Conveyor chain state (active when _conveyor_mode is True)
        self._conveyor_mode = False   # True while building conveyor chain back to core
        self._conveyor_path = None    # cached conveyor A* path (list of step tuples)
        self._conveyor_cache_pos = None  # position when path was last computed (cache key)
        self._using_intermediate = False  # True if targeting an intermediate waypoint (long paths)
        self._intermediate_goal = None    # (x, y) intermediate waypoint for long A* paths
        self._astar_saved = None          # saved A* state for resuming across rounds
        self._conv_astar_saved = None     # saved conveyor A* state for resuming across rounds
        self._is_merge_chain = False  # True if chain will merge into an existing conveyor
        self._my_chain_tiles = set()  # tiles THIS bot built in current chain (avoid self-merge)
        self._my_bridge_tiles = set() # bridge tiles THIS bot built (for auto-merge detection only)
        self._conv_stuck_count = 0    # rounds with no path found in conveyor mode
        self._walk_waypoint = None    # (x, y) walk target after building a bridge

        # --- Attacker-only state ---
        self._atk_enemy_core = None       # (x, y) computed enemy core position
        self._atk_phase = "travel"        # "travel" -> "attack" -> "attacking"
        self._atk_travel_goal = None      # (x, y) passable tile near enemy core
        self._atk_target = None           # (x, y) enemy conveyor/bridge to reach
        self._atk_destroyed = False       # True once we destroyed the conveyor ourselves
        self._atk_stepoff_pos = None      # (x, y) tile we stepped off to after destroying
        self._atk_protected_tiles = set() # (x,y) upstream conveyors feeding our gunners

        # --- Scout-only state ---
        self._scout_candidates = []       # [(x, y, symmetry_code), ...]
        self._scout_candidate_idx = 0     # which candidate we're heading to
        self._scout_found_symmetry = None # symmetry code once enemy core found
        self._scout_reported = False      # True after marker placed

        # --- Ax harvester state ---
        self._ax_goal_is_ore = False      # True when goal is an axionite tile

        # --- Foundry builder state ---
        self._fb_target_pos = None        # (x, y) conveyor tile carrying raw ax to destroy
        self._fb_target_dir = None        # Direction the target conveyor was pointing
        self._fb_phase = 1                # 1 = find & replace with splitter, 2 = place foundry, 3 = connect, 4 = done
        self._fb_foundry_target = None    # (x, y) tile chosen for foundry placement (saved once)
        self._fb_stepped_off = False      # True after bot walked onto target and stepped off
        self._fb_ax_chain = set()         # tiles belonging to the current incoming ax supply chain
        self._fb_all_processed_chains = set()  # union of all ax chains we've already set up foundries for

        # --- Marker guard state ---
        self._mg_last_marker_value = None  # last known marker value to restore

    # ------------------------------------------------------------------
    # One-time init
    # ------------------------------------------------------------------

    def _init_core(self, ct: Controller):
        self.core_pos = ct.get_position()
        self.my_team = ct.get_team()
        self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)

        self.spawn_order = list(CARDINALS)  # N, E, S, W

    def _init_bot(self, ct: Controller):
        """One-time bot setup: find our core, compute initial exploration direction,
        locate the bulletin tile, and mark it as forbidden for building."""
        self.my_team = ct.get_team()
        # Scan nearby units to find our core
        for eid in ct.get_nearby_units():
            if (ct.get_entity_type(eid) == EntityType.CORE
                    and ct.get_team(eid) == self.my_team):
                self.core_pos = ct.get_position(eid)
                break

        if self.core_pos is not None:
            # Compute initial exploration direction: away from core
            bot_pos = ct.get_position()
            dx = bot_pos.x - self.core_pos.x
            dy = bot_pos.y - self.core_pos.y
            self.init_dir = ((dx > 0) - (dx < 0), (dy > 0) - (dy < 0))
            if self.init_dir == (0, 0):
                self.init_dir = (1, 0)

            self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)
            # Prevent building on the bulletin tile (would overwrite role marker)
            self.forbidden_tiles.add(
                (self.bulletin_tile.x, self.bulletin_tile.y)
            )

            # Read role immediately on spawn (before core can overwrite next round)
            self._read_bulletin(ct)

    # ------------------------------------------------------------------
    # A* harness (intermediate waypoint wrapper)
    # ------------------------------------------------------------------

    def _validate_goal(self, x, y, terrain_map, entity_map, map_w, map_h):
        """Check if (x, y) is a valid goal: not in unreachable_tiles and not
        completely surrounded by impassable tiles."""
        if (x, y) in self.unreachable_tiles:
            return False
        if (x, y) in self._visited_tiles:
            return False
        if x < 0 or x >= map_w or y < 0 or y >= map_h:
            return False
        # Check if tile itself is impassable
        if terrain_map.get((x, y), 0) in _IMPASSABLE_TERRAIN:
            return False
        if entity_map.get((x, y), 0) in _IMPASSABLE_ENTITIES:
            return False
        # Check if all 8 neighbors are impassable (surrounded)
        all_blocked = True
        for dx, dy in _DELTAS:
            nx, ny = x + dx, y + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (terrain_map.get((nx, ny), 0) not in _IMPASSABLE_TERRAIN
                    and entity_map.get((nx, ny), 0) not in _IMPASSABLE_ENTITIES):
                all_blocked = False
                break
        if all_blocked:
            return False
        return True

    def _calc_intermediate(self, sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h):
        """Calculate an intermediate goal ~10 tiles toward (gx, gy).
        Returns (ix, iy) if valid, or None if the candidate is not passable."""
        dx = gx - sx
        dy = gy - sy
        mag = max(abs(dx), abs(dy), 1)
        ix = max(0, min(map_w - 1, sx + round(dx * 10 / mag)))
        iy = max(0, min(map_h - 1, sy + round(dy * 10 / mag)))
        if self._validate_goal(ix, iy, terrain_map, entity_map, map_w, map_h):
            return (ix, iy)
        return None

    def _handle_astar_result(self, result, sx, sy, target_x, target_y):
        """Process astar() return value."""
        if isinstance(result, tuple):
            if len(result) == 6:
                # Budget exhausted (code 5) — save state for next round
                self._astar_saved = (sx, sy, target_x, target_y, result)
                return False  # distinct from None: A* still in progress, don't recalculate goal
            # (x, y) next step
            self._astar_saved = None
            return result

        self._astar_saved = None
        if result == 1:
            return None
        elif result == 2:
            # goal tile is impassable — clear intermediate so a new one is picked
            if self._intermediate_goal is not None:
                self._intermediate_goal = None
            return None
        elif result == 3:
            return None
        elif result == 4:
            # goal is unreachable (walled off) — clear intermediate
            if self._intermediate_goal is not None:
                self._intermediate_goal = None
            return None
        return None

    def _astar_harness(self, sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h, temp_entity_map=None):
        """Wrapper around astar() with intermediate waypoint for long paths
        and resumable A* across rounds."""
        # --- Priority 1: resume saved A* state if it matches current start ---
        if self._astar_saved is not None:
            s_sx, s_sy, s_gx, s_gy, s_state = self._astar_saved
            if s_sx == sx and s_sy == sy:
                # Resume with the saved target — skip intermediate recalculation
                result = astar(sx, sy, s_gx, s_gy, terrain_map, entity_map,
                               map_w, map_h, temp_entity_map, s_state)
                return self._handle_astar_result(result, sx, sy, s_gx, s_gy)
            else:
                self._astar_saved = None  # start changed, discard

        # --- Priority 2: intermediate waypoint logic ---
        # If close to current intermediate, clear it
        if self._intermediate_goal is not None:
            ix, iy = self._intermediate_goal
            if (sx - ix) ** 2 + (sy - iy) ** 2 <= 16:
                self._intermediate_goal = None

        # If goal is far, try intermediate waypoint
        dist_sq = (gx - sx) ** 2 + (gy - sy) ** 2
        if dist_sq > 400 and self._intermediate_goal is None:
            self._intermediate_goal = self._calc_intermediate(
                sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h)

        if self._intermediate_goal is not None:
            target_x, target_y = self._intermediate_goal
        else:
            target_x, target_y = gx, gy

        # --- Run A* fresh ---
        result = astar(sx, sy, target_x, target_y, terrain_map, entity_map,
                       map_w, map_h, temp_entity_map)
        return self._handle_astar_result(result, sx, sy, target_x, target_y)

    # ------------------------------------------------------------------
    # Local map
    # ------------------------------------------------------------------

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
        elif self.entity_type == EntityType.GUNNER:
            self._run_gunner(ct)

    # ==================================================================
    #  CORE
    # ==================================================================

    def _refresh_spawn_queue(self, ct: Controller):
        """Rebuild spawn queue based on current resources and spawn counts.
        First 4 spawns are always harvesters (no resource gate).
        After that, resource thresholds control additional spawns."""
        self.spawn_queue.clear()
        ti, _ax = ct.get_global_resources()
        current_round = ct.get_current_round()

        # Marker guard — very first spawn
        if not self._marker_guard_spawned:
            self.spawn_queue.append(ROLE_MARKER_GUARD)
            return

        # Initial harvesters spawn unconditionally
        if self.num_harvesters_spawned < INITIAL_HARVESTERS:
            needed = INITIAL_HARVESTERS - self.num_harvesters_spawned
            self.spawn_queue.extend([ROLE_HARVESTER] * needed)
            return

        # Scouts
        if ti > SCOUT_TI_THRESHOLD and current_round > SCOUT_ROUND_THRESHOLD and self.num_scouts_spawned < MAX_SCOUTS:
            needed = MAX_SCOUTS - self.num_scouts_spawned
            self.spawn_queue.extend([ROLE_SCOUT] * needed)

        # Additional harvesters
        if ti > HARVESTER_TI_THRESHOLD and current_round > HARVESTER_ROUND_THRESHOLD and self.num_harvesters_spawned < MAX_HARVESTERS:
            needed = MAX_HARVESTERS - self.num_harvesters_spawned
            self.spawn_queue.extend([ROLE_HARVESTER] * needed)

        # Axionite harvesters
        if ti > HARVESTER_AX_TI_THRESHOLD and current_round > HARVESTER_AX_ROUND_THRESHOLD and self.num_harvesters_ax_spawned < MAX_HARVESTERS_AX:
            needed = MAX_HARVESTERS_AX - self.num_harvesters_ax_spawned
            self.spawn_queue.extend([ROLE_HARVESTER_AX] * needed)

        # Foundry builder (triggered when raw axionite detected on conveyors near core)
        if self._raw_ax_detected and self.num_foundry_builders_spawned < 1:
            self.spawn_queue.append(ROLE_FOUNDRY_BUILDER)

        # Attackers (requires known symmetry)
        if ti > ATTACKER_TI_THRESHOLD and current_round > ATTACKER_ROUND_THRESHOLD and self.num_attackers_spawned < MAX_ATTACKERS and self._known_symmetry != 0:
            needed = MAX_ATTACKERS - self.num_attackers_spawned
            self.spawn_queue.extend([ROLE_ATTACKER] * needed)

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

    def _protect_bulletin_marker(self, ct: Controller):
        """Re-place the bulletin marker if it was destroyed. Never relocates."""
        if self.bulletin_tile is None or self._last_marker_value is None:
            return
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if (bid is not None
                and ct.get_entity_type(bid) == EntityType.MARKER
                and ct.get_team(bid) == ct.get_team()):
            return
        if ct.can_place_marker(self.bulletin_tile):
            ct.place_marker(self.bulletin_tile, self._last_marker_value)

    def _detect_raw_axionite(self, ct: Controller):
        """Scan nearby buildings for conveyors carrying raw axionite toward core."""
        if self._raw_ax_detected:
            return
        my_team = ct.get_team()
        for bid in ct.get_nearby_buildings():
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.BRIDGE, EntityType.SPLITTER):
                continue
            if ct.get_team(bid) != my_team:
                continue
            res = ct.get_stored_resource(bid)
            if res == ResourceType.RAW_AXIONITE:
                self._raw_ax_detected = True
                return

    def _run_core(self, ct: Controller):
        """Core logic: spawn one bot every two rounds.
        Round N  : place marker + spawn bot.
        Round N+1: skip (let the bot read its marker).
        Round N+2: place next marker + spawn next bot.
        Bulletin encoding: (symmetry << 3) | role."""
        # Check bulletin for scout report (role bits = 0, symmetry bits set)
        if self._known_symmetry == 0:
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                if (ct.get_entity_type(bid) == EntityType.MARKER
                        and ct.get_team(bid) == ct.get_team()):
                    val = ct.get_marker_value(bid)
                    sym = (val >> 3) & 0b11
                    role_bits = val & 0b111
                    if sym != 0 and role_bits == 0:
                        self._known_symmetry = sym

        # --- Detect raw axionite on nearby conveyors ---
        self._detect_raw_axionite(ct)

        # --- Marker protection: restore bulletin if enemy destroyed it ---
        self._protect_bulletin_marker(ct)

        self._refresh_spawn_queue(ct)

        if not self.spawn_queue:
            return

        if ct.get_action_cooldown() != 0:
            return

        # After spawning, wait one turn so the bot can read the bulletin
        if self._wait_turn:
            self._wait_turn = False
            return

        role = self.spawn_queue[0]
        marker_value = (self._known_symmetry << 3) | role

        spawn_dir = self._pick_spawn_direction(ct)
        if spawn_dir is None:
            return

        spawn_pos = self.core_pos.add(spawn_dir)

        if ct.can_place_marker(self.bulletin_tile):
            ct.place_marker(self.bulletin_tile, marker_value)
            self._last_marker_value = marker_value

        if ct.can_spawn(spawn_pos):
            ct.spawn_builder(spawn_pos)
            self._wait_turn = True
            self.num_spawned += 1
            if role == ROLE_HARVESTER:
                self.num_harvesters_spawned += 1
            elif role == ROLE_ATTACKER:
                self.num_attackers_spawned += 1
            elif role == ROLE_SCOUT:
                self.num_scouts_spawned += 1
            elif role == ROLE_HARVESTER_AX:
                self.num_harvesters_ax_spawned += 1
            elif role == ROLE_FOUNDRY_BUILDER:
                self.num_foundry_builders_spawned += 1
            elif role == ROLE_MARKER_GUARD:
                self._marker_guard_spawned = True
            self.spawn_queue.pop(0)

    # ==================================================================
    #  BOT
    # ==================================================================

    def _run_bot(self, ct: Controller):
        # Fallback: if role wasn't read during init (e.g., bulletin not in vision)
        if self.role is None:
            self._read_bulletin(ct)

        if self.role == ROLE_HARVESTER:
            self._run_harvester(ct)
        elif self.role == ROLE_ATTACKER:
            self._run_attacker(ct)
        elif self.role == ROLE_DEFENDER:
            self._run_defender(ct)
        elif self.role == ROLE_SCOUT:
            self._run_scout(ct)
        elif self.role == ROLE_HARVESTER_AX:
            self._run_harvester_ax(ct)
        elif self.role == ROLE_FOUNDRY_BUILDER:
            self._run_foundry_builder(ct)
        elif self.role == ROLE_MARKER_GUARD:
            self._run_marker_guard(ct)

    # ------------------------------------------------------------------
    # Bulletin reading
    # ------------------------------------------------------------------

    def _read_bulletin(self, ct: Controller):
        """Read the bulletin-board marker to learn role and symmetry.
        Encoding: (symmetry << 3) | role.  Bits 0-2 = role, bits 3-4 = symmetry."""
        if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                if (ct.get_entity_type(bid) == EntityType.MARKER
                        and ct.get_team(bid) == ct.get_team()):
                    value = ct.get_marker_value(bid)
                    role = value & 0b111
                    sym = (value >> 3) & 0b11
                    if sym != 0:
                        self.known_symmetry = sym
                    if role in VALID_ROLES:
                        self.role = role
                        return

        # Fallback — no readable bulletin
        self.role = ROLE_HARVESTER

    # ------------------------------------------------------------------
    # Role behaviors 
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
                if self.temp_entity_map.get((tx, ty), E_NONE) == E_BUILDER_BOT:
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
        all_explored = True
        while True:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                break
            gx, gy = nx, ny
            if (gx, gy) not in self.terrain_map:
                all_explored = False
            n += 1
            if n > 10:
                break

        # Direction fully explored or no room — pick a new one
        if all_explored or n == 0:
            self.init_dir = self._least_explored_dir(ct)
            dx, dy = self.init_dir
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
        if dist_sq <= 16 and not self._goal_is_ore and not self._ax_goal_is_ore:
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
        """Harvester state machine:
        1. Explore outward to find titanium ore (A* toward init_dir).
        2. Once ore is found, walk to a cardinal neighbor and build a harvester.
        3. Switch to conveyor-building mode to chain resources back to core.
        4. After chain is complete, loop back to step 1."""
        # --- Conveyor building mode ---
        if self._conveyor_mode:
            self._run_conveyor_build(ct)
            return

        # --- Stuck detection ---
        pos = ct.get_position()
        cur = (pos.x, pos.y)
        if cur == self._stuck_pos:
            self._stuck_count += 1
        else:
            self._stuck_pos = cur
            self._stuck_count = 0
        if self._stuck_count >= 8:
            self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            self._stuck_count = 0

        #TODO : Change logic to recalculate goal when you see an ore in the way
        if self.goal is None or self._recalc_goal:
            self._calculate_goal(ct)
            self._recalc_goal = False
            self._visited_tiles.clear()
            self._intermediate_goal = None
            self._astar_saved = None
            self._my_bridge_tiles = set()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        goal_x, goal_y = self.goal

        # --- If goal is ore and we're cardinally adjacent, build harvester ---
        if self._goal_is_ore:
            ore_x, ore_y = goal_x, goal_y
            # If a friendly harvester already exists on the target ore, abandon and recalculate
            ent = self.entity_map.get((ore_x, ore_y), E_NONE)
            if ent == E_HARVESTER:
                self._goal_is_ore = False
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
                self._goal_is_ore = False
                self._recalc_goal = True
                return
            dx, dy = ore_x - pos.x, ore_y - pos.y
            is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
            if is_cardinal_adj:
                ore_pos = Position(ore_x, ore_y)
                # Enemy building on ore — attack it (2 damage for 2 Ti)
                if ent >= ENEMY_OFFSET:
                    if ct.can_fire(ore_pos):
                        ct.fire(ore_pos)
                    return  # takes multiple rounds to destroy; retry next round
                # Destroy friendly road on ore if one was built accidentally
                # Don't destroy conveyors/bridges — they may be active chains
                if ent == E_ROAD:
                    if ct.can_destroy(ore_pos):
                        ct.destroy(ore_pos)
                if ct.can_build_harvester(ore_pos):
                    ct.build_harvester(ore_pos)
                    self._conveyor_mode = True
                    self._my_chain_tiles = set()
                    self._my_bridge_tiles = set()
                    self._goal_is_ore = False
                elif ent != E_NONE and ent != E_ROAD:
                    # Friendly building (conveyor/bridge/etc.) blocking — skip this ore
                    self.unreachable_tiles.add(self.goal)
                    self._goal_is_ore = False
                    self._recalc_goal = True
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

        nxt = self._astar_harness(pos.x, pos.y, goal_x, goal_y,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return  # A* still computing across rounds, wait
        if nxt is None:
            self.unreachable_tiles.add(self.goal)
            if not self._goal_is_ore:
                self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        self.update_goal_check(ct)

        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        elif not ct.can_move(move_dir):
            # Can't build road and can't move — check if insufficient funds
            ti, _ax = ct.get_global_resources()
            road_ti, road_ax = ct.get_road_cost()
            if ti < road_ti or _ax < road_ax:
                if self._stuck_count > 0:
                    self._stuck_count -= 1
            return
        if ct.can_move(move_dir):
            ct.move(move_dir)

    # ------------------------------------------------------------------
    # Conveyor chain building (RETURN_TO_CORE)
    # ------------------------------------------------------------------

    def _run_conveyor_build(self, ct: Controller):
        """Build a conveyor chain from the harvester tile back to the core.
        Uses conveyor A* to plan an optimal path (cardinal conveyors + bridges).
        For long distances, uses intermediate waypoints to stay within the A*
        expansion limit (800 nodes). Can merge into existing friendly conveyor chains."""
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
                nxt = self._astar_harness(px, py, wx, wy,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt and nxt is not False:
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

        # --- Fix 4: Intermediate targets for long distances ---
        manhattan = abs(px - cx) + abs(py - cy)
        using_intermediate = False
        if manhattan > 10:
            dx = cx - px
            dy = cy - py
            mag = max(abs(dx), abs(dy), 1)
            int_x = px + round(dx * 10 / mag)
            int_y = py + round(dy * 10 / mag)
            temp_goals = set()
            for ddx in range(-2, 3):
                for ddy in range(-2, 3):
                    tx, ty = int_x + ddx, int_y + ddy
                    if 0 <= tx < map_w and 0 <= ty < map_h:
                        t = self.terrain_map.get((tx, ty), T_UNKNOWN)
                        if t != T_WALL:
                            temp_goals.add((tx, ty))
            if temp_goals:
                use_goals = temp_goals
                using_intermediate = True
            else:
                use_goals = goals
        else:
            use_goals = goals
        self._using_intermediate = using_intermediate

        # --- Build merge_tiles: known friendly conveyors/bridges ---
        merge_tiles = set()
        for tile_pos, ent in self.entity_map.items():
            if ent in (E_CONVEYOR, E_BRIDGE):
                merge_tiles.add(tile_pos)
        # Don't merge into a tile we're standing on
        merge_tiles.discard((px, py))
        # Don't merge into conveyors/bridges this bot built in the current chain
        merge_tiles -= self._my_chain_tiles
        merge_tiles -= self._my_bridge_tiles

        if not use_goals and not merge_tiles:
            return

        # --- Fix 3b: Cache path, only recompute when position changes ---
        if (self._conveyor_path is not None
                and self._conveyor_cache_pos == (px, py)):
            path = self._conveyor_path
        else:
            # Check for saved conveyor A* state to resume
            conv_saved = None
            if self._conv_astar_saved is not None:
                if self._conv_astar_saved[0] == (px, py):
                    conv_saved = self._conv_astar_saved[1]
                else:
                    self._conv_astar_saved = None

            path, is_merge = conveyor_astar(px, py, use_goals, self.terrain_map,
                                   self.entity_map, map_w, map_h,
                                   self.forbidden_tiles, cx, cy,
                                   merge_tiles=merge_tiles,
                                   saved_state=conv_saved)

            # Check if conveyor A* needs to resume next round
            if isinstance(path, tuple) and len(path) > 0 and path[0] == "resume":
                self._conv_astar_saved = ((px, py), path)
                return  # wait for next round
            self._conv_astar_saved = None

            self._conveyor_path = path
            self._conveyor_cache_pos = (px, py)
            self._is_merge_chain = is_merge
        if path is None:
            self._conv_stuck_count += 1
            if self._conv_stuck_count >= 5:
                self._conveyor_mode = False
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                self._is_merge_chain = False
                self._my_chain_tiles = set()
                self._my_bridge_tiles = set()
                self._walk_waypoint = None
                self._recalc_goal = True
                self._goal_is_ore = False
                self._conv_stuck_count = 0
            return
        self._conv_stuck_count = 0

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
                # At last tile before merge — find the adjacent merge conveyor/bridge
                # (must NOT be one we built ourselves in this chain)
                next_x, next_y = px, py
                for ddx_m, ddy_m in _CARDINAL_DELTAS:
                    mx, my = px + ddx_m, py + ddy_m
                    merge_e = self.entity_map.get((mx, my), E_NONE)
                    if (merge_e in (E_CONVEYOR, E_BRIDGE)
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
        needs_build = cur_ent not in (E_CONVEYOR, E_BRIDGE)
        if needs_build and conv_dir is not None:
            my_pos = Position(px, py)
            # Clear existing building first
            if cur_ent != E_NONE:
                if cur_ent >= ENEMY_OFFSET:
                    # Enemy building — attack it (2 damage for 2 Ti)
                    if ct.can_fire(my_pos):
                        ct.fire(my_pos)
                    return  # will take multiple rounds to destroy; retry next round
                else:
                    # Friendly building — instant destroy
                    if ct.can_destroy(my_pos):
                        ct.destroy(my_pos)
                    else:
                        return
            if ct.can_build_conveyor(my_pos, conv_dir):
                ct.build_conveyor(my_pos, conv_dir)
                self._my_chain_tiles.add((px, py))
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                # If at real goal (core-adjacent), chain is complete
                if len(path) == 0 and not using_intermediate:
                    self._conveyor_mode = False
                    self._is_merge_chain = False
                    self._my_chain_tiles = set()
                    self._my_bridge_tiles = set()
                    self._walk_waypoint = None
                    self._recalc_goal = True
                    self._goal_is_ore = False
                    return
                # Merge: last remaining tile is the existing conveyor/bridge — chain complete
                if self._is_merge_chain and len(path) == 1:
                    merge_x, merge_y = path[0][0], path[0][1]
                    merge_ent = self.entity_map.get((merge_x, merge_y), E_NONE)
                    if merge_ent in (E_CONVEYOR, E_BRIDGE):
                        self._conveyor_mode = False
                        self._is_merge_chain = False
                        self._my_chain_tiles = set()
                        self._my_bridge_tiles = set()
                        self._walk_waypoint = None
                        self._recalc_goal = True
                        self._goal_is_ore = False
                        return
                # Auto-merge: next tile already has another bot's conveyor/bridge
                if len(path) > 0:
                    nxt_x, nxt_y = path[0][0], path[0][1]
                    nxt_ent = self.entity_map.get((nxt_x, nxt_y), E_NONE)
                    if (nxt_ent in (E_CONVEYOR, E_BRIDGE)
                            and (nxt_x, nxt_y) not in self._my_chain_tiles
                            and (nxt_x, nxt_y) not in self._my_bridge_tiles):
                        self._conveyor_mode = False
                        self._is_merge_chain = False
                        self._my_chain_tiles = set()
                        self._my_bridge_tiles = set()
                        self._walk_waypoint = None
                        self._recalc_goal = True
                        self._goal_is_ore = False
                        return
                # Fix 3a: After building conveyor, also try to move forward
                if len(path) > 0 and path[0][2] == EDGE_CONVEYOR:
                    step_x, step_y = path[0][0], path[0][1]
                    move_dir = pos.direction_to(Position(step_x, step_y))
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
            else:
                # can_build_conveyor failed — check if resource shortage
                conv_ti, conv_ax = ct.get_conveyor_cost()
                ti, ax = ct.get_global_resources()
                if ti < conv_ti or ax < conv_ax:
                    return  # wait for resources
            return

        # --- Auto-merge detection: standing on another bot's conveyor/bridge ---
        if (cur_ent in (E_CONVEYOR, E_BRIDGE)
                and (px, py) not in self._my_chain_tiles
                and (px, py) not in self._my_bridge_tiles):
            # First tile of chain — existing conveyor/bridge already here, no need to build
            if not self._my_chain_tiles and not self._my_bridge_tiles:
                self._conveyor_mode = False
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                self._is_merge_chain = False
                self._walk_waypoint = None
                self._recalc_goal = True
                self._goal_is_ore = False
                return
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = px + ddx, py + ddy
                if (nx, ny) in self._my_chain_tiles or (nx, ny) in self._my_bridge_tiles:
                    self._conveyor_mode = False
                    self._conveyor_path = None
                    self._conveyor_cache_pos = None
                    self._is_merge_chain = False
                    self._my_chain_tiles = set()
                    self._my_bridge_tiles = set()
                    self._walk_waypoint = None
                    self._recalc_goal = True
                    self._goal_is_ore = False
                    return

        # --- Current tile already has conveyor, advance to next tile ---
        if len(path) == 0:
            if using_intermediate:
                # Arrived at intermediate — clear cache so next turn recomputes
                self._conveyor_path = None
                self._conveyor_cache_pos = None
                return
            # At goal and already has conveyor — done
            self._conveyor_mode = False
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._is_merge_chain = False
            self._my_chain_tiles = set()
            self._my_bridge_tiles = set()
            self._walk_waypoint = None
            self._recalc_goal = True
            self._goal_is_ore = False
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
            nxt = self._astar_harness(pos.x, pos.y, step_x, step_y,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt and nxt is not False:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return

        ent = self.entity_map.get((step_x, step_y), E_NONE)

        # Enemy building on target — walkable (conveyors), move onto it
        # Next round, _run_conveyor_build will detect enemy building and attack
        if ent >= ENEMY_OFFSET:
            move_dir = pos.direction_to(target_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
            return

        # Need a walkable surface to move onto
        if ent == E_NONE:
            if ct.can_build_road(target_pos):
                ct.build_road(target_pos)
            else:
                # Check if resource shortage — wait for resources
                road_ti, road_ax = ct.get_road_cost()
                ti, ax = ct.get_global_resources()
                if ti < road_ti or ax < road_ax:
                    return  # wait for resources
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
            nxt = self._astar_harness(pos.x, pos.y, bridge_x, bridge_y,
                                      self.terrain_map, self.entity_map,
                                      map_w, map_h, self.temp_entity_map)
            if nxt and nxt is not False:
                move_pos = Position(nxt[0], nxt[1])
                move_dir = pos.direction_to(move_pos)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(move_dir):
                    ct.move(move_dir)
            return

        ent = self.entity_map.get((bridge_x, bridge_y), E_NONE)

        # Enemy building on bridge tile — attack it
        if ent >= ENEMY_OFFSET:
            if ct.can_fire(bridge_pos):
                ct.fire(bridge_pos)
            return  # takes multiple rounds to destroy; retry next round
        # Destroy friendly road on bridge tile if needed
        if ent == E_ROAD:
            if ct.can_destroy(bridge_pos):
                ct.destroy(bridge_pos)
            else:
                return
        # Existing friendly conveyor/bridge — don't destroy, treat as auto-merge
        if (ent in (E_CONVEYOR, E_BRIDGE)
                and (bridge_x, bridge_y) not in self._my_chain_tiles
                and (bridge_x, bridge_y) not in self._my_bridge_tiles):
            self._conveyor_mode = False
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._is_merge_chain = False
            self._my_chain_tiles = set()
            self._my_bridge_tiles = set()
            self._walk_waypoint = None
            self._recalc_goal = True
            self._goal_is_ore = False
            return

        # Build bridge
        if ct.can_build_bridge(bridge_pos, target_pos):
            ct.build_bridge(bridge_pos, target_pos)
            self._my_bridge_tiles.add((bridge_x, bridge_y))
            # If bridge target is an existing friendly conveyor/bridge, chain is complete
            target_ent = self.entity_map.get((target_x, target_y), E_NONE)
            if (target_ent in (E_CONVEYOR, E_BRIDGE)
                    and (target_x, target_y) not in self._my_chain_tiles
                    and (target_x, target_y) not in self._my_bridge_tiles):
                self._conveyor_mode = False
                self._is_merge_chain = False
                self._my_chain_tiles = set()
                self._my_bridge_tiles = set()
                self._walk_waypoint = None
                self._recalc_goal = True
                self._goal_is_ore = False
                return
            self._walk_waypoint = (target_x, target_y)
        else:
            # Check if resource shortage — wait for resources
            bridge_ti, bridge_ax = ct.get_bridge_cost()
            ti, ax = ct.get_global_resources()
            if ti < bridge_ti or ax < bridge_ax:
                return  # wait for resources

    # ------------------------------------------------------------------
    # Attacker helpers
    # ------------------------------------------------------------------

    def _compute_enemy_core(self, ct: Controller):
        """Derive enemy core position from known symmetry (or assume rotation)."""
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        cx, cy = self.core_pos.x, self.core_pos.y
        sym = self.known_symmetry if self.known_symmetry != 0 else SYM_ROTATION
        if sym == SYM_ROTATION:
            self._atk_enemy_core = (map_w - 1 - cx, map_h - 1 - cy)
        elif sym == SYM_VERTICAL:
            self._atk_enemy_core = (cx, map_h - 1 - cy)
        elif sym == SYM_HORIZONTAL:
            self._atk_enemy_core = (map_w - 1 - cx, cy)
        else:
            self._atk_enemy_core = (map_w - 1 - cx, map_h - 1 - cy)

    def _attacker_move_toward(self, ct: Controller, gx, gy):
        """Move toward (gx, gy) using A* with intermediate waypoints."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)

    def _find_attacker_goal(self, ct: Controller, px, py):
        """Find a passable tile just outside the 9 core tiles (core + 8 adjacent).
        Never targets the 9 core tiles (dist² <= 2 from core centre).
        Picks the closest passable tile to the core outside that zone,
        breaking ties by distance to the attacker."""
        ecx, ecy = self._atk_enemy_core
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        impass_t = _IMPASSABLE_TERRAIN
        impass_e = _IMPASSABLE_ENTITIES
        t_get = self.terrain_map.get
        e_get = self.entity_map.get

        best = None
        best_core_dist = float('inf')
        best_atk_dist = float('inf')
        for dx in range(-5, 6):
            for dy in range(-5, 6):
                core_dist = dx * dx + dy * dy
                # Skip the 9 core tiles (dist² <= 2) and tiles too far out
                if core_dist <= 2 or core_dist > 25:
                    continue
                nx, ny = ecx + dx, ecy + dy
                if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                    continue
                key = (nx, ny)
                if t_get(key, 0) in impass_t:
                    continue
                if e_get(key, 0) in impass_e:
                    continue
                atk_dist = (px - nx) ** 2 + (py - ny) ** 2
                if core_dist < best_core_dist or (core_dist == best_core_dist and atk_dist < best_atk_dist):
                    best_core_dist = core_dist
                    best_atk_dist = atk_dist
                    best = (nx, ny)
        return best

    def _attacker_reach_conveyor(self, ct: Controller, px, py, ecx, ecy):
        """Find and pathfind to the nearest enemy conveyor/bridge feeding the core."""
        enemy_supply_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))

        # Check if current target is still valid
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if ct.is_in_vision(Position(tx, ty)):
                if self.entity_map.get((tx, ty), 0) not in enemy_supply_codes:
                    self._atk_target = None
                    self._astar_saved = None

        # Acquire target — priority:
        #   1. Feeding core (within bridge range of enemy core) AND in vision
        #   2. In vision (any enemy supply building we can see)
        #   3. Closest to attacker (from entity_map memory)
        if self._atk_target is None:
            feeding_core = []   # priority 1
            in_vision = []      # priority 2
            from_memory = []    # priority 3
            for (ex, ey), ecode in self.entity_map.items():
                if ecode not in enemy_supply_codes:
                    continue
                if (ex, ey) in self._atk_protected_tiles:
                    continue
                dist_to_atk = (px - ex) ** 2 + (py - ey) ** 2
                dist_to_core = (ex - ecx) ** 2 + (ey - ecy) ** 2
                visible = ct.is_in_vision(Position(ex, ey))
                if visible and dist_to_core <= 9:
                    feeding_core.append((dist_to_atk, ex, ey))
                elif visible:
                    in_vision.append((dist_to_atk, ex, ey))
                else:
                    from_memory.append((dist_to_atk, ex, ey))
            for candidates in (feeding_core, in_vision, from_memory):
                if candidates:
                    candidates.sort()
                    _, tx, ty = candidates[0]
                    self._atk_target = (tx, ty)
                    break

        # Move toward the target
        if self._atk_target is not None:
            tx, ty = self._atk_target
            if px == tx and py == ty:
                # Reached the conveyor — transition to attacking phase
                self._atk_phase = "attacking"
                self._astar_saved = None
            else:
                self._attacker_move_toward(ct, tx, ty)

    def _attacker_place_gunner(self, ct: Controller, ecx, ecy):
        """Place a gunner on the step-off tile facing the enemy core. Returns True if placed."""
        sx, sy = self._atk_stepoff_pos
        gunner_pos = Position(sx, sy)
        dir_to_core = gunner_pos.direction_to(Position(ecx, ecy))
        if ct.can_build_gunner(gunner_pos, dir_to_core):
            ct.build_gunner(gunner_pos, dir_to_core)
            return True
        return False

    def _trace_upstream_chain(self, ct: Controller, gx, gy):
        """BFS from (gx, gy) to find upstream enemy conveyors feeding into this tile."""
        enemy_conv_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
        ))
        queue = [(gx, gy)]
        visited = {(gx, gy)}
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
                bid = ct.get_tile_building_id(npos)
                if bid is None:
                    continue
                direction = ct.get_direction(bid)
                delta = _DIRECTION_TO_DELTA.get(direction)
                if delta is None:
                    continue
                # Check if this conveyor outputs to the tile we're examining
                out_x, out_y = nx + delta[0], ny + delta[1]
                if out_x == cx and out_y == cy:
                    visited.add((nx, ny))
                    self._atk_protected_tiles.add((nx, ny))
                    queue.append((nx, ny))
                    count += 1

    def _attacker_destroy_conveyor(self, ct: Controller):
        """Attack the enemy conveyor/bridge on the bot's current tile. Returns True if destroyed."""
        pos = ct.get_position()
        enemy_supply_codes = frozenset((
            E_CONVEYOR + ENEMY_OFFSET,
            E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
            E_SPLITTER + ENEMY_OFFSET,
            E_BRIDGE + ENEMY_OFFSET,
        ))
        ecode = self.entity_map.get((pos.x, pos.y), E_NONE)
        if ecode not in enemy_supply_codes:
            return True  # already gone
        if ct.can_fire(pos):
            ct.fire(pos)
        return False

    def _run_attacker(self, ct: Controller):
        """Attacker: navigate to enemy core, then destroy enemy conveyors."""
        pos = ct.get_position()
        px, py = pos.x, pos.y
        cur_round = ct.get_current_round()

        # First call: compute enemy core position
        if self._atk_enemy_core is None:
            self._compute_enemy_core(ct)

        ecx, ecy = self._atk_enemy_core

        # --- TRAVEL phase: move toward enemy core ---
        if self._atk_phase == "travel":
            dist_sq = (px - ecx) ** 2 + (py - ecy) ** 2
            if dist_sq <= 16:
                self._atk_phase = "attack"
                self._intermediate_goal = None
                self._astar_saved = None
            else:
                # Find a passable tile just outside the 9 core tiles
                if self._atk_travel_goal is None:
                    self._atk_travel_goal = self._find_attacker_goal(ct, px, py)
                if self._atk_travel_goal:
                    gx, gy = self._atk_travel_goal
                    # If bot arrived at goal, or goal turned out impassable, recompute
                    if px == gx and py == gy:
                        self._atk_travel_goal = None
                    elif (self.terrain_map.get((gx, gy), 0) in _IMPASSABLE_TERRAIN
                          or self.entity_map.get((gx, gy), 0) in _IMPASSABLE_ENTITIES):
                        self._atk_travel_goal = None
                        self._astar_saved = None
                    else:
                        self._attacker_move_toward(ct, gx, gy)
                else:
                    # No known passable tile yet — path toward core area to gain vision
                    self._attacker_move_toward(ct, ecx, ecy)
                return

        # --- REACHING CONVEYOR phase ---
        if self._atk_phase == "attack":
            self._attacker_reach_conveyor(ct, px, py, ecx, ecy)
            return

        # --- ATTACKING phase: destroy the enemy conveyor/bridge
        if self._atk_phase == "attacking":
            tx, ty = self._atk_target
            enemy_supply_codes = frozenset((
                E_CONVEYOR + ENEMY_OFFSET,
                E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
                E_SPLITTER + ENEMY_OFFSET,
                E_BRIDGE + ENEMY_OFFSET,
            ))
            on_target = (px == tx and py == ty)
            conveyor_here = self.entity_map.get((tx, ty), E_NONE) in enemy_supply_codes

            if not on_target and self._atk_destroyed:
                # We destroyed it and already stepped off — place gunner
                self._atk_phase = "placing_gunner"
                return

            if not on_target and not self._atk_destroyed:
                # Got displaced without destroying — relocate to a new conveyor
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._atk_destroyed = False
                return

            # We're on the target tile
            if not conveyor_here and not self._atk_destroyed:
                # Conveyor vanished but we didn't destroy it — relocate
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                return

            if not conveyor_here and self._atk_destroyed:
                # We destroyed it, now step off so we can place gunner
                self._atk_stepoff_pos = (px, py)  # store destroyed conveyor tile
                for d in DIRECTIONS:
                    if ct.can_move(d):
                        ct.move(d)
                        self._atk_phase = "placing_gunner"
                        return
                return  # can't move yet, retry next round

            # Conveyor still here — destroy it
            self._attacker_destroy_conveyor(ct)
            self._atk_destroyed = True
            return

        # --- PLACING GUNNER phase ---
        if self._atk_phase == "placing_gunner":
            if self._attacker_place_gunner(ct, ecx, ecy):
                self._trace_upstream_chain(ct, *self._atk_stepoff_pos)
                self._atk_phase = "attack"
                self._atk_target = None
                self._astar_saved = None
                self._atk_destroyed = False
                self._atk_stepoff_pos = None
            # Otherwise wait — retry next round


    def _run_defender(self, ct: Controller):
        # Stub: walks east indefinitely. TODO: implement real defense logic
        move_dir = Direction.EAST 
        move_pos = ct.get_position().add(move_dir)
        # we need to place a conveyor or road to stand on, before we can move onto a tile
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _run_gunner(self, ct: Controller):
        """Gunner unit: fire at enemies in range."""
        # get_gunner_target returns the auto-target if one exists
        target = ct.get_gunner_target()
        # if target is not None and ct.can_fire(target):
            # ct.fire(target)

    def _run_scout(self, ct: Controller):
        """Scout role — visit candidate enemy core positions, report symmetry via marker."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Phase 0: already reported, idle ---
        if self._scout_reported:
            return

        # --- Phase 1: init candidates on first call ---
        if not self._scout_candidates:
            cx, cy = self.core_pos.x, self.core_pos.y
            raw = [
                (map_w - 1 - cx, map_h - 1 - cy, SYM_ROTATION),
                (cx, map_h - 1 - cy, SYM_VERTICAL),
                (map_w - 1 - cx, cy, SYM_HORIZONTAL),
            ]
            seen = set()
            deduped = []
            for x, y, sym in raw:
                if (x, y) not in seen:
                    seen.add((x, y))
                    deduped.append((x, y, sym))
            deduped.sort(key=lambda c: (c[0] - cx) ** 2 + (c[1] - cy) ** 2)
            self._scout_candidates = deduped
            self._scout_candidate_idx = 0

        # --- Every round: scan for enemy core in vision ---
        if self._scout_found_symmetry is None:
            for uid in ct.get_nearby_units():
                if (ct.get_entity_type(uid) == EntityType.CORE
                        and ct.get_team(uid) != self.my_team):
                    enemy_pos = ct.get_position(uid)
                    # Match to a candidate to determine symmetry
                    for x, y, sym in self._scout_candidates:
                        if enemy_pos.x == x and enemy_pos.y == y:
                            self._scout_found_symmetry = sym
                            break
                    else:
                        self._scout_found_symmetry = SYM_ROTATION
                    break

        # --- Phase 3: return to core and place marker ---
        if self._scout_found_symmetry is not None:
            self._scout_return_and_report(ct, pos, map_w, map_h)
            return

        # --- Phase 2: travel toward current candidate ---
        if self._scout_candidate_idx >= len(self._scout_candidates):
            return  # all candidates checked, no core found (shouldn't happen)

        gx, gy, _sym = self._scout_candidates[self._scout_candidate_idx]

        # If current candidate is within vision and no enemy core found, skip to next
        dist_sq = (pos.x - gx) ** 2 + (pos.y - gy) ** 2
        if dist_sq <= 20:  # builder bot vision radius²
            self._scout_candidate_idx += 1
            if self._scout_candidate_idx >= len(self._scout_candidates):
                return
            gx, gy, _sym = self._scout_candidates[self._scout_candidate_idx]

        # Navigate toward candidate (with intermediate waypoint for long distances)
        self._scout_move_toward(ct, pos, gx, gy, map_w, map_h)

    def _scout_return_and_report(self, ct, pos, map_w, map_h):
        """Navigate back to core and overwrite bulletin marker with symmetry."""
        marker_value = self._scout_found_symmetry << 3  # role bits = 0 (scout report)

        # If bulletin tile is in range, place the marker
        dist_to_bulletin = (pos.x - self.bulletin_tile.x) ** 2 + (pos.y - self.bulletin_tile.y) ** 2
        if dist_to_bulletin <= 2:  # within action radius
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, marker_value)
                self._scout_reported = True
                return

        # Navigate to an adjacent tile of the bulletin tile (action radius r²=2)
        best_dir = None
        best_dist = float('inf')
        bx, by = self.bulletin_tile.x, self.bulletin_tile.y
        for d in DIRECTIONS:
            dx, dy = d.delta()
            nx, ny = bx + dx, by + dy
            dist = (pos.x - nx) ** 2 + (pos.y - ny) ** 2
            if dist < best_dist:
                best_dist = dist
                best_dir = d
        goal_x, goal_y = bx + best_dir.delta()[0], by + best_dir.delta()[1]
        self._scout_move_toward(ct, pos, goal_x, goal_y, map_w, map_h)

    def _scout_move_toward(self, ct, pos, gx, gy, map_w, map_h):
        """Move toward (gx, gy) using A* with intermediate waypoints."""
        px, py = pos.x, pos.y

        nxt = self._astar_harness(px, py, gx, gy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        else:
            # TODO: make sure you want to use this or not condition for fallback
            # A* truly failed (not just in progress) — random walk to get unstuck
            dbg("Scout A* failed, no path to candidate or bulletin tile")
            dirs = list(DIRECTIONS)
            random.shuffle(dirs)
            for d in dirs:
                move_pos = pos.add(d)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(d):
                    ct.move(d)
                    # Reset intermediate so it recalculates from new position
                    self._intermediate_goal = None
                    break

    # ------------------------------------------------------------------
    # Marker guard
    # ------------------------------------------------------------------

    def _run_marker_guard(self, ct: Controller):
        """Marker guard: stays near the bulletin tile and protects the marker.
        If an enemy or friendly bot destroys/overwrites the marker, this bot
        destroys whatever is on the tile and re-places the marker."""
        if self.bulletin_tile is None:
            return

        pos = ct.get_position()
        bx, by = self.bulletin_tile.x, self.bulletin_tile.y

        # Read and remember the marker value whenever it's visible and valid
        if ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if (bid is not None
                    and ct.get_entity_type(bid) == EntityType.MARKER
                    and ct.get_team(bid) == ct.get_team()):
                self._mg_last_marker_value = ct.get_marker_value(bid)

        # If within action range (r²=2), guard the marker
        dist_sq = (pos.x - bx) ** 2 + (pos.y - by) ** 2
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.MARKER and ct.get_team(bid) == ct.get_team():
                    return  # marker is fine
                # Something else on the tile — destroy it
                if ct.can_destroy(self.bulletin_tile):
                    ct.destroy(self.bulletin_tile)
                elif ct.can_fire(self.bulletin_tile):
                    ct.fire(self.bulletin_tile)
                return
            # Tile is empty — re-place the marker
            if self._mg_last_marker_value is not None:
                if ct.can_place_marker(self.bulletin_tile):
                    ct.place_marker(self.bulletin_tile, self._mg_last_marker_value)
            return

        # Not near bulletin tile — walk toward it
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        nxt = self._astar_harness(pos.x, pos.y, bx, by,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)

    # ------------------------------------------------------------------
    # Foundry builder
    # ------------------------------------------------------------------

    def _run_foundry_builder(self, ct: Controller):
        """Foundry builder role:
        Phase 1: Find conveyor carrying raw axionite near core, walk to it,
                 destroy it, and place a splitter in its place (same direction).
        Phase 2: Place foundry adjacent to splitter. (TODO)
        """
        if self._fb_phase == 1:
            self._run_fb_phase1(ct)
        elif self._fb_phase == 2:
            self._run_fb_phase2(ct)
        elif self._fb_phase == 3:
            self._run_fb_phase3(ct)
        elif self._fb_phase == 4:
            self._run_fb_phase4(ct)

    def _fb_find_raw_ax_conveyor(self, ct: Controller):
        """Scan visible friendly conveyors for one carrying raw axionite.
        Skips conveyors on already-processed chains.
        Returns (Position, building_id) or (None, None)."""
        my_team = ct.get_team()
        pos = ct.get_position()
        best = None
        best_dist = float('inf')
        best_bid = None
        for bid in ct.get_nearby_buildings():
            etype = ct.get_entity_type(bid)
            if etype != EntityType.CONVEYOR:
                continue
            if ct.get_team(bid) != my_team:
                continue
            res = ct.get_stored_resource(bid)
            if res != ResourceType.RAW_AXIONITE:
                continue
            bpos = ct.get_position(bid)
            if (bpos.x, bpos.y) in self._fb_all_processed_chains:
                continue
            dist = (bpos.x - pos.x) ** 2 + (bpos.y - pos.y) ** 2
            if dist < best_dist:
                best_dist = dist
                best = bpos
                best_bid = bid
        return best, best_bid

    def _fb_find_upstream_dir(self, ct: Controller, tx, ty):
        """Find which cardinal conveyor feeds INTO tile (tx, ty) and return the
        Direction the splitter should face so its back (input) points toward it.

        Only checks cardinal neighbors for conveyors/splitters/armoured conveyors.
        Bridges are NOT handled here — they can be non-cardinal, so the caller
        falls back to the original conveyor direction for the bridge case.

        Returns the splitter primary output Direction, or None."""
        my_team = ct.get_team()
        for dx, dy in _CARDINAL_DELTAS:
            nx, ny = tx + dx, ty + dy
            npos = Position(nx, ny)
            if not ct.is_in_vision(npos):
                continue
            bid = ct.get_tile_building_id(npos)
            if bid is None:
                continue
            if ct.get_team(bid) != my_team:
                continue
            etype = ct.get_entity_type(bid)
            if etype not in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR):
                continue
            direction = ct.get_direction(bid)
            delta = _DIRECTION_TO_DELTA.get(direction)
            if delta is None:
                continue
            # Does this neighbor output into (tx, ty)?
            out_x, out_y = nx + delta[0], ny + delta[1]
            if out_x == tx and out_y == ty:
                # Upstream is at (nx, ny) relative to (tx, ty) → delta (dx, dy)
                # Splitter back must face toward (dx, dy) = toward upstream
                # Splitter primary direction = opposite
                upstream_dir = _DELTA_TO_DIRECTION.get((dx, dy))
                if upstream_dir is not None:
                    return upstream_dir.opposite()
        return None

    def _run_fb_phase1(self, ct: Controller):
        """Phase 1: find raw-ax conveyor, walk to it, destroy it, place splitter."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Scan for target every round until found ---
        if self._fb_target_pos is None:
            conv_pos, conv_bid = self._fb_find_raw_ax_conveyor(ct)
            if conv_pos is not None:
                self._fb_target_pos = (conv_pos.x, conv_pos.y)
                self._fb_target_dir = ct.get_direction(conv_bid)
                dbg(f"FB phase1: found raw ax conveyor at {self._fb_target_pos} dir={self._fb_target_dir}")
            else:
                dbg("FB phase1: no raw ax conveyor visible, walking to core")
                cx, cy = self.core_pos.x, self.core_pos.y
                nxt = self._astar_harness(pos.x, pos.y, cx, cy,
                                          self.terrain_map, self.entity_map,
                                          map_w, map_h, self.temp_entity_map)
                if nxt and nxt is not False:
                    move_pos = Position(nxt[0], nxt[1])
                    move_dir = pos.direction_to(move_pos)
                    if ct.can_build_road(move_pos):
                        ct.build_road(move_pos)
                    if ct.can_move(move_dir):
                        ct.move(move_dir)
                return

        tx, ty = self._fb_target_pos

        # --- If adjacent (action radius r²=2), destroy and place splitter ---
        dx, dy = tx - pos.x, ty - pos.y
        dist_sq = dx * dx + dy * dy
        if dist_sq <= 2:
            target_pos = Position(tx, ty)

            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.SPLITTER:
                    dbg(f"FB phase1: splitter already at {(tx,ty)}, entering phase 2")
                    self._fb_phase = 2
                    return
                # Still a conveyor — detect upstream BEFORE destroying
                if etype == EntityType.CONVEYOR:
                    original_dir = self._fb_target_dir
                    upstream_dir = self._fb_find_upstream_dir(ct, tx, ty)
                    if upstream_dir is not None:
                        self._fb_target_dir = upstream_dir
                        dbg(f"FB phase1: upstream detected, splitter dir={upstream_dir}")
                    else:
                        self._fb_target_dir = original_dir
                        dbg(f"FB phase1: no upstream found (bridge?), keeping dir={original_dir}")
                    if ct.can_destroy(target_pos):
                        dbg(f"FB phase1: destroying conveyor at {(tx,ty)}")
                        ct.destroy(target_pos)
                    return
                # Something else on the tile — skip this round
                dbg(f"FB phase1: unexpected entity {etype} at {(tx,ty)}")
                return

            # Tile is now empty — place splitter
            splitter_dir = self._fb_target_dir
            if splitter_dir is None:
                dbg("FB phase1: can't determine splitter direction, stuck")
                return
            if ct.can_build_splitter(target_pos, splitter_dir):
                dbg(f"FB phase1: placing splitter at {(tx,ty)} dir={splitter_dir}")
                ct.build_splitter(target_pos, splitter_dir)
                self._fb_phase = 2
            else:
                dbg(f"FB phase1: can't build splitter at {(tx,ty)} dir={splitter_dir}")
            return

        # --- Walk toward target conveyor ---
        dbg(f"FB phase1: walking toward target {(tx,ty)}, dist_sq={dist_sq}")
        nxt = self._astar_harness(pos.x, pos.y, tx, ty,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)

    def _get_splitter_output_tiles(self):
        """Return the 3 output tile positions of the splitter at _fb_target_pos.
        Splitter outputs to: primary direction, left perpendicular, right perpendicular.
        Returns list of (x, y) tuples."""
        tx, ty = self._fb_target_pos
        primary_delta = _DIRECTION_TO_DELTA[self._fb_target_dir]
        # Primary output tile
        px, py = tx + primary_delta[0], ty + primary_delta[1]
        # Perpendicular: rotate primary delta 90° left and right
        # (dx, dy) rotated 90° left = (dy, -dx), rotated 90° right = (-dy, dx)
        ldx, ldy = primary_delta[1], -primary_delta[0]
        rdx, rdy = -primary_delta[1], primary_delta[0]
        return [
            (px, py),                    # primary output
            (tx + ldx, ty + ldy),        # left perpendicular
            (tx + rdx, ty + rdy),        # right perpendicular
        ]

    def _run_fb_phase2(self, ct: Controller):
        """Phase 2: Place foundry on one of the splitter's 3 output tiles.
        Priority: empty/road tile first, then conveyor tile (destroy it first).
        Target is chosen once and saved to avoid re-picking a different tile."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Pick target tile once and save ---
        if self._fb_foundry_target is None:
            output_tiles = self._get_splitter_output_tiles()
            empty_tile = None
            conveyor_tile = None
            for (ox, oy) in output_tiles:
                if ox < 0 or ox >= map_w or oy < 0 or oy >= map_h:
                    continue
                t = self.terrain_map.get((ox, oy), T_UNKNOWN)
                if t == T_WALL:
                    continue
                ent = self.entity_map.get((ox, oy), E_NONE)
                if ent in (E_NONE, E_ROAD) and empty_tile is None:
                    empty_tile = (ox, oy)
                elif ent == E_CONVEYOR and conveyor_tile is None:
                    conveyor_tile = (ox, oy)

            target = empty_tile if empty_tile is not None else conveyor_tile
            if target is None:
                dbg(f"FB phase2: no valid output tile for foundry, outputs={output_tiles}")
                return
            self._fb_foundry_target = target
            dbg(f"FB phase2: chose foundry target {target} (empty={empty_tile}, conv={conveyor_tile})")

        fx, fy = self._fb_foundry_target
        target_pos = Position(fx, fy)
        dx, dy = fx - pos.x, fy - pos.y
        dist_sq = dx * dx + dy * dy

        # --- Step 3: Already stepped off — now adjacent, build foundry ---
        if self._fb_stepped_off:
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.FOUNDRY:
                    dbg(f"FB phase2: foundry already at {(fx,fy)}, done")
                    self._fb_phase = 3
                    return
                # Something still there — destroy it
                if ct.can_destroy(target_pos):
                    dbg(f"FB phase2: destroying {etype} at {(fx,fy)}")
                    ct.destroy(target_pos)
                return

            if ct.can_build_foundry(target_pos):
                dbg(f"FB phase2: placing foundry at {(fx,fy)}")
                ct.build_foundry(target_pos)
                self._fb_phase = 3
            else:
                ti, ax = ct.get_global_resources()
                f_ti, f_ax = ct.get_foundry_cost()
                cooldown = ct.get_action_cooldown()
                dbg(f"FB phase2: can't build foundry at {(fx,fy)} — "
                    f"resources: {ti}/{f_ti} Ti, {ax}/{f_ax} Ax, cooldown={cooldown}")
            return

        # --- Step 2: Standing on target tile — step off cardinally ---
        if dist_sq == 0:
            dbg(f"FB phase2: on foundry target {(fx,fy)}, stepping off")
            for d in CARDINALS:
                step_pos = pos.add(d)
                sx, sy = step_pos.x, step_pos.y
                if sx < 0 or sx >= map_w or sy < 0 or sy >= map_h:
                    continue
                # Don't step onto the splitter or any ax chain conveyor
                if (sx, sy) == self._fb_target_pos:
                    continue
                ent = self.entity_map.get((sx, sy), E_NONE)
                if ent in (E_CONVEYOR, E_SPLITTER, E_BRIDGE):
                    continue
                t = self.terrain_map.get((sx, sy), T_UNKNOWN)
                if t == T_WALL:
                    continue
                if ct.can_build_road(step_pos):
                    ct.build_road(step_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._fb_stepped_off = True
                    dbg(f"FB phase2: stepped off to {(sx, sy)}")
                    return
            dbg("FB phase2: can't step off, stuck")
            return

        # --- Step 1: Walk to the target tile ---
        # If there's a building to destroy when adjacent, do it first
        if dist_sq <= 2:
            bid = ct.get_tile_building_id(target_pos)
            if bid is not None:
                etype = ct.get_entity_type(bid)
                if etype == EntityType.FOUNDRY:
                    dbg(f"FB phase2: foundry already at {(fx,fy)}, done")
                    self._fb_phase = 3
                    return
                if ct.can_destroy(target_pos):
                    dbg(f"FB phase2: destroying {etype} at {(fx,fy)} before stepping on")
                    ct.destroy(target_pos)
                return

        dbg(f"FB phase2: walking to foundry target {(fx,fy)}, dist_sq={dist_sq}")
        nxt = self._astar_harness(pos.x, pos.y, fx, fy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)

    def _fb_trace_ax_chain(self, ct: Controller):
        """Directional BFS from the splitter tile to trace only the UPSTREAM
        incoming ax supply chain — conveyors that feed INTO the splitter.
        Does not follow downstream/unrelated conveyors."""
        chain = set()
        if self._fb_target_pos is not None:
            chain.add(self._fb_target_pos)
        if self._fb_foundry_target is not None:
            chain.add(self._fb_foundry_target)
        # BFS upstream from the splitter
        queue = [self._fb_target_pos] if self._fb_target_pos else []
        my_team = ct.get_team()
        while queue:
            cx, cy = queue.pop(0)
            if len(chain) >= 15:
                break
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = cx + ddx, cy + ddy
                if (nx, ny) in chain:
                    continue
                npos = Position(nx, ny)
                if not ct.is_in_vision(npos):
                    continue
                bid = ct.get_tile_building_id(npos)
                if bid is None:
                    continue
                if ct.get_team(bid) != my_team:
                    continue
                etype = ct.get_entity_type(bid)
                if etype in (EntityType.CONVEYOR, EntityType.SPLITTER,
                             EntityType.ARMOURED_CONVEYOR):
                    direction = ct.get_direction(bid)
                    delta = _DIRECTION_TO_DELTA.get(direction)
                    if delta is None:
                        continue
                    # Only include if this conveyor outputs INTO (cx, cy)
                    out_x, out_y = nx + delta[0], ny + delta[1]
                    if out_x == cx and out_y == cy:
                        chain.add((nx, ny))
                        queue.append((nx, ny))
                elif etype == EntityType.BRIDGE:
                    bridge_target = ct.get_bridge_target(bid)
                    if bridge_target is not None and bridge_target.x == cx and bridge_target.y == cy:
                        chain.add((nx, ny))
                        queue.append((nx, ny))
        return chain

    def _run_fb_phase3(self, ct: Controller):
        """Phase 3: Connect foundry to core.
        First traces the incoming ax chain to avoid merging into it.
        Then checks if foundry already has an adjacent conveyor (other than
        the splitter) — if so, it's already connected and we're done.
        Otherwise enters conveyor build mode with ax chain tiles excluded."""
        if not self._conveyor_mode:
            # Trace the incoming ax supply chain
            self._fb_ax_chain = self._fb_trace_ax_chain(ct)
            dbg(f"FB phase3: traced ax chain ({len(self._fb_ax_chain)} tiles): {self._fb_ax_chain}")

            # Check if foundry already has an adjacent conveyor/bridge
            # that is NOT part of the ax chain — means it's already connected
            fx, fy = self._fb_foundry_target
            for ddx, ddy in _CARDINAL_DELTAS:
                nx, ny = fx + ddx, fy + ddy
                if (nx, ny) in self._fb_ax_chain:
                    continue
                ent = self.entity_map.get((nx, ny), E_NONE)
                if ent in (E_CONVEYOR, E_BRIDGE):
                    dbg(f"FB phase3: foundry already connected via ({nx},{ny}), saving chain")
                    self._fb_all_processed_chains |= self._fb_ax_chain
                    self._fb_phase = 4
                    return

            # Not connected — enter conveyor build mode
            dbg(f"FB phase3: foundry not connected, entering conveyor mode")
            self._conveyor_mode = True
            self._my_chain_tiles = set(self._fb_ax_chain)
            self._my_bridge_tiles = set()
            self._conveyor_path = None
            self._conveyor_cache_pos = None
            self._conv_astar_saved = None
            self._is_merge_chain = False
            self._conv_stuck_count = 0
            self._walk_waypoint = None
            return

        self._run_conveyor_build(ct)

        # Conveyor build finished — enter phase 4 (walk to core, then look for more)
        if not self._conveyor_mode:
            dbg("FB phase3: conveyor chain complete, saving chain")
            self._fb_all_processed_chains |= self._fb_ax_chain
            self._fb_phase = 4

    def _run_fb_phase4(self, ct: Controller):
        """Phase 4: Walk back to core, then reset to phase 1 to look for more raw ax chains."""
        pos = ct.get_position()
        cx, cy = self.core_pos.x, self.core_pos.y
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # Reached core area — reset state and go back to phase 1
        dist_sq = (pos.x - cx) ** 2 + (pos.y - cy) ** 2
        if dist_sq <= 2:
            dbg("FB phase4: reached core, resetting to phase 1")
            self._fb_target_pos = None
            self._fb_target_dir = None
            self._fb_foundry_target = None
            self._fb_stepped_off = False
            self._fb_ax_chain = set()
            self._fb_phase = 1
            self._astar_saved = None
            self._intermediate_goal = None
            return

        # Walk toward core
        nxt = self._astar_harness(pos.x, pos.y, cx, cy,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt and nxt is not False:
            move_pos = Position(nxt[0], nxt[1])
            move_dir = pos.direction_to(move_pos)
            if ct.can_build_road(move_pos):
                ct.build_road(move_pos)
            if ct.can_move(move_dir):
                ct.move(move_dir)
        else:
            dbg("FB phase4: A* to core failed, random walk")
            dirs = list(DIRECTIONS)
            random.shuffle(dirs)
            for d in dirs:
                move_pos = pos.add(d)
                if ct.can_build_road(move_pos):
                    ct.build_road(move_pos)
                if ct.can_move(d):
                    ct.move(d)
                    self._intermediate_goal = None
                    break

    # ------------------------------------------------------------------
    # Axionite harvester
    # ------------------------------------------------------------------

    def _calculate_goal_ax(self, ct: Controller):
        """Calculate goal: nearest axionite tile, or extend direction from core outward."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        best = None
        best_dist = float('inf')
        for (tx, ty), t_code in self.terrain_map.items():
            if t_code == T_ORE_AX:
                if (tx, ty) in self.unreachable_tiles:
                    continue
                ent = self.entity_map.get((tx, ty), E_NONE)
                if ent == E_HARVESTER or ent == E_HARVESTER + ENEMY_OFFSET:
                    continue
                if self.temp_entity_map.get((tx, ty), E_NONE) == E_BUILDER_BOT:
                    continue
                dist = (tx - pos.x) ** 2 + (ty - pos.y) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best = (tx, ty)

        if best is not None:
            self.goal = best
            self._ax_goal_is_ore = True
            return

        # Fallback: extend init_dir from current position outward
        dx, dy = self.init_dir
        if dx == 0 and dy == 0:
            dx, dy = 1, 0

        gx, gy = pos.x, pos.y
        n = 0
        all_explored = True
        while True:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                break
            gx, gy = nx, ny
            if (gx, gy) not in self.terrain_map:
                all_explored = False
            n += 1
            if n > 10:
                break

        if all_explored or n == 0:
            self.init_dir = self._least_explored_dir(ct)
            dx, dy = self.init_dir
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
        self._ax_goal_is_ore = False

    def _run_harvester_ax(self, ct: Controller):
        """Axionite harvester: find ax ore → build harvester → conveyor back to core → foundry setup.
        Same pattern as _run_harvester but targets T_ORE_AX, with an extra foundry phase."""
        # --- Conveyor building mode ---
        if self._conveyor_mode:
            self._run_conveyor_build(ct)
            return

        # --- Stuck detection ---
        pos = ct.get_position()
        cur = (pos.x, pos.y)
        if cur == self._stuck_pos:
            self._stuck_count += 1
        else:
            self._stuck_pos = cur
            self._stuck_count = 0
        if self._stuck_count >= 8:
            self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            self._stuck_count = 0

        if self.goal is None or self._recalc_goal:
            self._calculate_goal_ax(ct)
            self._recalc_goal = False
            self._visited_tiles.clear()
            self._intermediate_goal = None
            self._astar_saved = None
            self._my_bridge_tiles = set()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()
        goal_x, goal_y = self.goal

        # --- If goal is ore and we're cardinally adjacent, build harvester ---
        if self._ax_goal_is_ore:
            ore_x, ore_y = goal_x, goal_y
            ent = self.entity_map.get((ore_x, ore_y), E_NONE)
            if ent == E_HARVESTER:
                self._ax_goal_is_ore = False
                self.unreachable_tiles.add(self.goal)
                self._recalc_goal = True
                return
            if self.temp_entity_map.get((ore_x, ore_y), E_NONE) == E_BUILDER_BOT:
                self._ax_goal_is_ore = False
                self._recalc_goal = True
                return
            dx, dy = ore_x - pos.x, ore_y - pos.y
            is_cardinal_adj = (dx == 0 or dy == 0) and (dx * dx + dy * dy == 1)
            if is_cardinal_adj:
                ore_pos = Position(ore_x, ore_y)
                if ent >= ENEMY_OFFSET:
                    if ct.can_fire(ore_pos):
                        ct.fire(ore_pos)
                    return
                if ent == E_ROAD:
                    if ct.can_destroy(ore_pos):
                        ct.destroy(ore_pos)
                if ct.can_build_harvester(ore_pos):
                    ct.build_harvester(ore_pos)
                    self._conveyor_mode = True
                    self._my_chain_tiles = set()
                    self._my_bridge_tiles = set()
                    self._ax_goal_is_ore = False
                elif ent != E_NONE and ent != E_ROAD:
                    self.unreachable_tiles.add(self.goal)
                    self._ax_goal_is_ore = False
                    self._recalc_goal = True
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

        nxt = self._astar_harness(pos.x, pos.y, goal_x, goal_y,
                                  self.terrain_map, self.entity_map,
                                  map_w, map_h, self.temp_entity_map)
        if nxt is False:
            return
        if nxt is None:
            self.unreachable_tiles.add(self.goal)
            if not self._ax_goal_is_ore:
                self.init_dir = self._least_explored_dir(ct)
            self._recalc_goal = True
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)
        self.update_goal_check(ct)

        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        elif not ct.can_move(move_dir):
            ti, _ax = ct.get_global_resources()
            road_ti, road_ax = ct.get_road_cost()
            if ti < road_ti or _ax < road_ax:
                if self._stuck_count > 0:
                    self._stuck_count -= 1
            return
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