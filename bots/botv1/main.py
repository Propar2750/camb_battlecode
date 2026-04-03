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

STATE_EXPLORE = 0
STATE_SEEK_ORE = 1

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
    E_BARRIER, E_HARVESTER, E_FOUNDRY,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    E_BARRIER + ENEMY_OFFSET, E_HARVESTER + ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET, E_CORE + ENEMY_OFFSET,
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET, E_LAUNCHER + ENEMY_OFFSET,
    E_CONVEYOR + ENEMY_OFFSET, E_SPLITTER + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET,
))


def astar_next_step(sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h):
    """A* from (sx,sy) to (gx,gy). Returns (x,y) of the next step, or None."""
    if sx == gx and sy == gy:
        return None

    t_get = terrain_map.get
    e_get = entity_map.get
    impass_t = _IMPASSABLE_TERRAIN
    impass_e = _IMPASSABLE_ENTITIES
    deltas = _DELTAS
    heap = []
    push = heapq.heappush
    pop = heapq.heappop

    h = max(abs(gx - sx), abs(gy - sy))
    push(heap, (h, 0, sx, sy))
    g_score = {(sx, sy): 0}
    came_from = {}
    counter = 1

    while heap:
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
            old = g_score.get(key)
            if old is not None and ng >= old:
                continue
            g_score[key] = ng
            came_from[key] = (cx, cy)
            h = max(abs(gx - nx), abs(gy - ny))
            push(heap, (ng + h, counter, nx, ny))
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
        self.terrain_map = {}  # dict[(x,y)] -> terrain code (T_*)

        # --- Bot-only ---
        self.role = None
        self.forbidden_tiles = set()
        self.goal = None  # (x, y) target position
        self.state = STATE_EXPLORE
        self.ore_target = None  # (x, y) of the ore tile we're seeking

    # ------------------------------------------------------------------
    # One-time init
    # ------------------------------------------------------------------

    def _init_core(self, ct: Controller):
        self.core_pos = ct.get_position()
        self.my_team = ct.get_team()
        self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)

        # Spawn order: random cardinal first, its opposite, remaining two, then diags
        first = random.choice(CARDINALS)
        second = first.opposite()
        rest = [d for d in CARDINALS if d not in (first, second)]
        random.shuffle(rest)
        diags = list(DIAGONALS)
        random.shuffle(diags)
        self.spawn_order = [first, second] + rest + diags

    def _init_bot(self, ct: Controller):
        self.my_team = ct.get_team()
        for eid in ct.get_nearby_units():
            if (ct.get_entity_type(eid) == EntityType.CORE
                    and ct.get_team(eid) == self.my_team):
                self.core_pos = ct.get_position(eid)
                break

        if self.core_pos is not None:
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
                terrain_map[key] = env_to_terrain[get_tile_env(pos)]
            entity_map.pop(key, None)

        # Populate entities from buildings
        for bid in ct.get_nearby_buildings():
            code = etype_to_code.get(get_entity_type(bid), 0)
            if code == 0:
                continue
            if get_team(bid) != my_team:
                code += ENEMY_OFFSET
            epos = get_position(bid)
            entity_map[(epos.x, epos.y)] = code

        # Populate entities from units
        for uid in ct.get_nearby_units():
            code = etype_to_code.get(get_entity_type(uid), 0)
            if code == 0:
                continue
            if get_team(uid) != my_team:
                code += ENEMY_OFFSET
            epos = get_position(uid)
            entity_map[(epos.x, epos.y)] = code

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
        """Calculate goal: extend direction from core outward to map edge."""
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        if self.core_pos is None:
            self.goal = (map_w // 2, map_h // 2)
            return

        # Direction vector from core to current position
        dx = pos.x - self.core_pos.x
        dy = pos.y - self.core_pos.y

        # Normalize to -1/0/1
        dx = (dx > 0) - (dx < 0)
        dy = (dy > 0) - (dy < 0)

        # If somehow on the core, default outward
        if dx == 0 and dy == 0:
            dx, dy = 1, 0

        # Walk from core in that direction until hitting map edge
        gx, gy = pos.x, pos.y
        while True:
            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                break
            gx, gy = nx, ny

        self.goal = (gx, gy)

    def _scan_for_ore(self, ct: Controller):
        """Find the closest visible titanium ore tile. Returns (x, y) or None."""
        pos = ct.get_position()
        best = None
        best_dist = float('inf')
        for key, terrain in self.terrain_map.items():
            if terrain != T_ORE_TI:
                continue
            if not ct.is_in_vision(Position(key[0], key[1])):
                continue
            # Skip ore that already has a harvester on it
            ent = self.entity_map.get(key, E_NONE)
            if ent in (E_HARVESTER, E_HARVESTER + ENEMY_OFFSET):
                continue
            dist = (key[0] - pos.x) ** 2 + (key[1] - pos.y) ** 2
            if dist < best_dist:
                best_dist = dist
                best = key
        return best

    def _pick_ore_adjacent(self, ore_x, ore_y):
        """Pick the best cardinal-adjacent tile to stand on next to ore.

        Prefers the tile closest to core. Returns (x, y) or None.
        """
        candidates = []
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):  # N, E, S, W
            nx, ny = ore_x + dx, ore_y + dy
            key = (nx, ny)
            terrain = self.terrain_map.get(key, T_UNKNOWN)
            if terrain in (T_WALL, T_ORE_TI, T_ORE_AX):
                continue
            ent = self.entity_map.get(key, E_NONE)
            if ent in _IMPASSABLE_ENTITIES:
                continue
            candidates.append(key)

        if not candidates:
            return None

        if self.core_pos is not None:
            cx, cy = self.core_pos.x, self.core_pos.y
            candidates.sort(key=lambda k: (k[0] - cx) ** 2 + (k[1] - cy) ** 2)
        return candidates[0]

    def _run_harvester(self, ct: Controller):
        pos = ct.get_position()
        map_w = ct.get_map_width()
        map_h = ct.get_map_height()

        # --- Ore scanning (runs every turn regardless of state) ---
        ore = self._scan_for_ore(ct)
        if ore is not None and self.state == STATE_EXPLORE:
            adj = self._pick_ore_adjacent(ore[0], ore[1])
            if adj is not None:
                self.state = STATE_SEEK_ORE
                self.ore_target = ore
                self.goal = adj

        # --- SEEK_ORE state ---
        if self.state == STATE_SEEK_ORE:
            # Validate ore target still viable
            if self.ore_target is not None:
                ent = self.entity_map.get(self.ore_target, E_NONE)
                if ent in (E_HARVESTER, E_HARVESTER + ENEMY_OFFSET):
                    # Ore is taken — revert to explore
                    self.state = STATE_EXPLORE
                    self.ore_target = None
                    self._calculate_goal(ct)

        # --- EXPLORE: ensure we have a goal ---
        if self.state == STATE_EXPLORE and self.goal is None:
            self._calculate_goal(ct)

        if self.goal is None:
            return

        goal_x, goal_y = self.goal

        # --- Arrived at goal ---
        if pos.x == goal_x and pos.y == goal_y:
            if self.state == STATE_SEEK_ORE and self.ore_target is not None:
                ore_pos = Position(self.ore_target[0], self.ore_target[1])
                if ct.can_build_harvester(ore_pos):
                    ct.build_harvester(ore_pos)
                # Whether we built or can't afford it, stay put and retry
                return
            # EXPLORE goal reached — stop
            return

        # --- Pathfind toward goal ---
        nxt = astar_next_step(pos.x, pos.y, goal_x, goal_y,
                               self.terrain_map, self.entity_map,
                               map_w, map_h)
        if nxt is None:
            return

        move_pos = Position(nxt[0], nxt[1])
        move_dir = pos.direction_to(move_pos)

        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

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
