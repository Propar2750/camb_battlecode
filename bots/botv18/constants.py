# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Shared constants, entity/terrain codes, direction maps, spawn config.

This module is the single source of truth for every tunable threshold, numeric
code, and lookup table used across the bot. Every other module imports from here
rather than defining its own codes.

Exports (by category):
    Direction/delta: DIRECTIONS (8-way, CENTRE filtered), CARDINALS (N/E/S/W),
        DIAGONALS (NE/SE/SW/NW), _DELTAS (8 (dx,dy) tuples), _CARDINAL_DELTAS,
        _DIRECTION_TO_DELTA / _DELTA_TO_DIRECTION mappings.
    A* budgets: ASTAR_BUDGET_PER_ROUND (350), ASTAR_TOTAL_EXPANSION_CAP (2000),
        CONV_ASTAR_BUDGET_PER_ROUND (120), CONV_ASTAR_TOTAL_CAP (3000), and
        intermediate-waypoint thresholds (INTERMEDIATE_TRIGGER_DIST_SQ etc.).
    Role codes: ROLE_HARVESTER=1 ... ROLE_AX_CONVEYOR=15, plus VALID_ROLES tuple.
    Symmetry codes: SYM_ROTATION=1, SYM_VERTICAL=2, SYM_HORIZONTAL=3.
    Bulletin encoding: value = (symmetry << 5) | role. Bits 0-4 role (1-31),
        bits 5-6 symmetry. role=0 means "scout symmetry report, no role".
    Entity codes: E_NONE..E_MARKER (15 codes) for the local map's entity layer.
        Enemy entities = base code + ENEMY_OFFSET (16). `_ETYPE_TO_CODE` maps
        cambc EntityType to our codes.
    Terrain codes: T_UNKNOWN=0, T_EMPTY, T_WALL, T_ORE_TI, T_ORE_AX.
        `_ENV_TO_TERRAIN` maps cambc Environment to our codes.
    A*/conveyor blockers: _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
        _CONV_IMPASSABLE, _ENEMY_TURRETS, _ENEMY_IMPASSABLE_BUILDINGS,
        _ENEMY_PASSABLE, _ENEMY_MARKER.
    Conveyor edge types & costs: EDGE_CONVEYOR/EDGE_BRIDGE; CONV_COST_* values
        for empty/unknown/road/ore/bridge/merge/enemy tiles.
    Spawn configuration: thresholds per role (INITIAL_HARVESTERS, MAX_*, *_TI_THRESHOLD,
        *_ROUND_THRESHOLD, RANDOM_ATTACK_COOLDOWN, MAX_ATTACK_FOLLOWERS). Treat
        this file as the source of truth — CLAUDE.md's summary drifts when tuned.
    Titanium reserve: RESERVE_ROUND_THRESHOLD (after round 50), RESERVE_MULTIPLIER
        (2x cost of builder-bot + sentinel) — enforced by SharedBotMixin.

Notes:
    - Leading-underscore names (`_IMPASSABLE_*`, `_DELTAS` etc.) are "module-private
      but imported everywhere" — the underscore only signals "not part of the
      cambc public API."
    - Enemy variants are added on demand; if you add a new enemy code check every
      impassable/passable/turret frozen set below.
"""

from cambc import Direction, EntityType, Environment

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

ASTAR_BUDGET_PER_ROUND = 350  # legacy; unused — time-based pause via ASTAR_TIME_LIMIT_US
ASTAR_TOTAL_EXPANSION_CAP = 2000  # cumulative cap across rounds before giving up
ASTAR_BARRIER_STEP_COST = 10  # cost of stepping onto a friendly barrier (must destroy it first: +1 round, +2 Ti) — high so A* prefers to route around
ASTAR_DANGER_STEP_COST = 5    # extra cost of stepping onto a tile in dangerous_tiles (turret/launcher coverage)
CONV_ASTAR_BUDGET_PER_ROUND = 120  # legacy; unused — time-based pause via ASTAR_TIME_LIMIT_US
CONV_ASTAR_TOTAL_CAP = 3000  # conveyor A* cumulative cap

# Time-based A* pause: check ct.get_cpu_time_elapsed() every N expansions and
# save state if elapsed > limit. Check interval ≈ 1/30 of expansions typically
# achieved before pausing, so ~30 checks per paused run.
ASTAR_TIME_LIMIT_US = 1900          # microseconds — stop before 2ms hard limit
ASTAR_TIME_CHECK_INTERVAL = 12      # expansions between time checks (astar)
CONV_ASTAR_TIME_CHECK_INTERVAL = 4  # expansions between time checks (conveyor_astar)

# Intermediate waypoint thresholds (navigation)
INTERMEDIATE_TRIGGER_DIST_SQ = 400     # dist² above which A* uses an intermediate waypoint
INTERMEDIATE_ARRIVAL_DIST_SQ = 16      # dist² at which we consider intermediate reached
INTERMEDIATE_STEP_TILES = 10           # how many tiles toward goal the intermediate is placed
CONV_INTERMEDIATE_MANHATTAN = 10       # manhattan distance above which conveyor A* uses an intermediate
FLOW_TRACK_TIMEOUT = 10                # max rounds to wait for second resource cycle in flow measurement
GOAL_ARRIVAL_DIST_SQ = 16             # dist² at which exploration goal is considered reached
ATTACKER_CORE_ARRIVAL_DIST_SQ = 16    # dist² at which attacker transitions from travel to attack
CONV_ATTACK_STOP_DIST_SQ = 32         # dist² from enemy core at which conveyor attack bot stops building

# Titanium reserve for defense
RESERVE_ROUND_THRESHOLD = 50   # reserve kicks in after round 50
RESERVE_MULTIPLIER = 2       # 2x the cost of (builder bot + sentinel)

# ---------------------------------------------------------------------------
# Spawn configuration
# ---------------------------------------------------------------------------

INITIAL_HARVESTERS = 3          # harvesters spawned unconditionally at start
INITIAL_HARVESTER_TI_THRESHOLD = 0  # no resource gate for initial harvesters

MAX_SCOUTS = 1
SCOUT_TI_THRESHOLD = 40
SCOUT_ROUND_THRESHOLD = 50       # min round before spawning scouts

MAX_HARVESTERS = 5              # total harvesters (including initial)
HARVESTER_TI_THRESHOLD = 400
HARVESTER_ROUND_THRESHOLD = 300   # min round before spawning extra harvesters

MAX_DEFENDERS = 5                # defenders spawned on-demand when core sees enemy
DEFENDER_MAX_CORE_DIST_SQ = 100   # max dist² from friendly core a defender may patrol to
MAX_OFFENSIVE_DEFENDERS = 2# offensive defenders spawned on-demand when core sees enemy

MAX_ATTACKERS = 1
ATTACKER_TI_THRESHOLD = 200
ATTACKER_ROUND_THRESHOLD = 200    # min round before spawning attackers

MAX_HARVESTERS_AX = 1           # max axionite harvesters
HARVESTER_AX_TI_THRESHOLD = 100   # Ti needed before spawning ax harvesters
HARVESTER_AX_ROUND_THRESHOLD = 600  # min round before spawning ax harvesters

# Opportunistic Ti -> Ax harvester conversion: a Ti harvester that happens to
# see an axionite ore in its vision while exploring can temporarily switch to
# harvester_ax behavior to grab it, then switch back to Ti mode once the ax
# chain completes (or the ax target turns out to be unreachable).
OPP_AX_ROUND_THRESHOLD = 250      # round above which a Ti harvester may opportunistically convert
OPP_AX_TI_THRESHOLD = 300         # Ti reserve above which the conversion is allowed

RANDOM_ATTACK_TI_THRESHOLD = 60
RANDOM_ATTACK_ROUND_THRESHOLD = 51
RANDOM_ATTACK_COOLDOWN = 200         # minimum rounds between two random attacker spawns

MAX_ORE_BLOCKERS = 0               # ore blockers spawned early to deny enemy ore
ORE_BLOCKER_SPAWN_AFTER = 3        # spawn ore blocker after this many harvesters

MAX_AX_CONVEYOR = 0              # ax conveyor builders — spawned early once Ti threshold is met
AX_CONVEYOR_TI_THRESHOLD = 350     # Ti needed before spawning an ax conveyor builder
AX_CONVEYOR_ROUND_THRESHOLD = 350    # no round gate — spawn as soon as Ti threshold is met
AXC_EXPLORE_INITIAL_RADIUS = 15    # Chebyshev half-width of exploration box around our core; opens to whole map after first chain_back completes

MAX_RUSH_ATTACKERS = 1             # rush attackers — spawned at match start before initial harvesters

# Give-up thresholds: scout/rush-attacker converts to ROLE_HARVESTER_AX when it
# cannot find or reach the enemy core within these bounds.
SCOUT_GIVEUP_STALL_LIMIT = 40      # rounds at same (px,py) during symmetry search
SCOUT_GIVEUP_TOTAL_LIMIT = 500     # total rounds scouting without finding symmetry

MAX_CONVEYOR_PATROL = 3            # conveyor-patrol bots (stub role — feature-flagged off)
CONVEYOR_PATROL_TI_THRESHOLD = 200 # Ti required before spawning a conveyor patrol
CONVEYOR_PATROL_ROUND_THRESHOLD = 200  # min round before spawning

MAX_ATTACK_AMBUSH = 2              # ambush/decoy bots — draw fire, break conveyors, place sentinels
MAX_ATTACK_SUPPORT = 2             # support bots — heal leader, place launchers
MAX_ATTACK_OUTER = 1              # outer attacker — breaks conveyors at 6-7 tiles, places sentinels
MAX_ATTACK_FOLLOWERS = MAX_ATTACK_AMBUSH + MAX_ATTACK_SUPPORT + MAX_ATTACK_OUTER  # total followers before leader spawns

ROLE_HARVESTER = 1
ROLE_ATTACKER = 2
ROLE_DEFENDER = 3
ROLE_SCOUT = 4
ROLE_HARVESTER_AX = 5
ROLE_FOUNDRY_BUILDER = 6
ROLE_MARKER_GUARD = 7
ROLE_OFFENSIVE_DEFENSE = 8
ROLE_RANDOM_ATTACK = 9
ROLE_ATTACK_AMBUSH = 10
ROLE_ATTACK_SUPPORT = 11
ROLE_CONVEYOR_ATTACK = 12
ROLE_ATTACK_OUTER = 13
ROLE_ORE_BLOCKER = 14
ROLE_AX_CONVEYOR = 15
ROLE_AX_ATTACK = 16
ROLE_CONVEYOR_PATROL = 17
ROLE_RUSH_ATTACKER = 18
VALID_ROLES = (ROLE_HARVESTER, ROLE_ATTACKER, ROLE_DEFENDER, ROLE_SCOUT, ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER, ROLE_MARKER_GUARD, ROLE_OFFENSIVE_DEFENSE, ROLE_RANDOM_ATTACK, ROLE_ATTACK_AMBUSH, ROLE_ATTACK_SUPPORT, ROLE_CONVEYOR_ATTACK, ROLE_ATTACK_OUTER, ROLE_ORE_BLOCKER, ROLE_AX_CONVEYOR, ROLE_AX_ATTACK, ROLE_CONVEYOR_PATROL, ROLE_RUSH_ATTACKER)

# Symmetry types (stored in bits 5-6 of bulletin marker)
SYM_ROTATION = 1    # 180° rotation: (W-1-x, H-1-y)
SYM_VERTICAL = 2    # vertical (top-bottom) reflection: (x, H-1-y)
SYM_HORIZONTAL = 3  # horizontal (left-right) reflection: (W-1-x, y)

# Bulletin marker encoding:
#   bits 0-4: role (1-31), 0 = scout report (no role)
#   bits 5-6: symmetry (0 = unknown, 1-3 = see SYM_* above)
# Value = (symmetry << 5) | role
BULLETIN_ROLE_MASK = 0b11111       # 5-bit role field
BULLETIN_SYM_SHIFT = 5
BULLETIN_SYM_MASK = 0b11           # 2-bit symmetry field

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

_CODE_TO_ETYPE_CONV = {
    E_CONVEYOR:          EntityType.CONVEYOR,
    E_SPLITTER:          EntityType.SPLITTER,
    E_ARMOURED_CONVEYOR: EntityType.ARMOURED_CONVEYOR,
    E_BRIDGE:            EntityType.BRIDGE,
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

# Barriers are intentionally OMITTED here: A* treats them as passable so the
# planned path can run through a barrier tile; the NavigationMixin movement
# helper (`_try_move_step`) is responsible for breaking a barrier sitting on
# the next step instead of moving onto it.
_IMPASSABLE_ENTITIES = frozenset((
    E_HARVESTER, E_FOUNDRY, E_MARKER,
    E_BUILDER_BOT, E_BUILDER_BOT + ENEMY_OFFSET,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    E_HARVESTER + ENEMY_OFFSET, E_BARRIER+ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET, E_CORE + ENEMY_OFFSET,
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET, E_LAUNCHER + ENEMY_OFFSET,
))

# Subset of _IMPASSABLE_ENTITIES excluding mobile builder bots. Use when deciding
# whether a blocker is permanent (stationary turret / building) vs. transient
# (builder bot that will move next round).
_STATIONARY_IMPASSABLE_ENTITIES = frozenset(
    e for e in _IMPASSABLE_ENTITIES
    if e not in (E_BUILDER_BOT, E_BUILDER_BOT + ENEMY_OFFSET)
)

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
CONV_COST_UNKNOWN = 4       # slightly penalize unexplored tiles
CONV_COST_ROAD = 1
CONV_COST_ORE_TI = 4         # penalty for routing over titanium ore
CONV_COST_ORE_AX = 8         # passable but expensive (higher than Ti ore)
CONV_COST_BRIDGE = 12         # bridges are expensive but bypass walls
CONV_COST_MERGE_PENALTY = 8  # extra cost when merging into existing chain
CONV_COST_ENEMY_CONV = 12      # enemy conveyor/splitter: 20 HP / 2 dmg = 10 rounds
CONV_COST_ENEMY_BRIDGE = 12    # enemy bridge: 20 HP / 2 dmg = 10 rounds
CONV_COST_ENEMY_ARMOURED = 30  # enemy armoured conveyor: 50 HP / 2 dmg = 25 rounds
CONV_COST_BARRIER = 5          # friendly barrier — passable but pay destroy (+1 round, +2 Ti)

_ENEMY_TURRETS = frozenset((
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET, E_BREACH + ENEMY_OFFSET,
))

# Enemy buildings that are impassable *and* therefore cannot be attacked by
# builder bots (attack requires standing ON the target; can't enter impassable).
# Used to skip ore tiles blocked by one of these during goal selection, and to
# give up on arrival if we discover one on our target ore. E_BUILDER_BOT is
# excluded — mobile, tracked in temp_entity_map, and handled separately.
_ENEMY_IMPASSABLE_BUILDINGS = frozenset((
    E_CORE + ENEMY_OFFSET,
    E_HARVESTER + ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET,
    E_BARRIER + ENEMY_OFFSET,
    E_GUNNER + ENEMY_OFFSET,
    E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET,
    E_LAUNCHER + ENEMY_OFFSET,
))

_ENEMY_PASSABLE = frozenset((
    E_CONVEYOR + ENEMY_OFFSET, E_SPLITTER + ENEMY_OFFSET,
    E_ARMOURED_CONVEYOR + ENEMY_OFFSET, E_BRIDGE + ENEMY_OFFSET,
    E_ROAD + ENEMY_OFFSET,
))

_ENEMY_MARKER = E_MARKER + ENEMY_OFFSET

_CONV_IMPASSABLE = frozenset((
    E_CORE, E_HARVESTER, E_FOUNDRY, E_MARKER,
    E_CORE + ENEMY_OFFSET, E_HARVESTER + ENEMY_OFFSET,
    E_FOUNDRY + ENEMY_OFFSET, E_BARRIER + ENEMY_OFFSET,
    E_BRIDGE,
    E_GUNNER, E_SENTINEL, E_BREACH, E_LAUNCHER,
    E_GUNNER + ENEMY_OFFSET, E_SENTINEL + ENEMY_OFFSET,
    E_BREACH + ENEMY_OFFSET, E_LAUNCHER + ENEMY_OFFSET,
))
# NOTE: friendly E_BARRIER is intentionally NOT in _CONV_IMPASSABLE — conveyor
# A* routes through them with CONV_COST_BARRIER penalty; the build loop destroys
# the barrier before placing the conveyor on that tile.
