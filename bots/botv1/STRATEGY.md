# Bot v1 Strategy

## Overview
Two player roles:
- **Harvester Builders** — explore, find ore, build harvesters, lay conveyor chains back to core
- **Attackers** — seek and disrupt enemy units/structures

Future change: Defenders as a new player or harvester acts as a defender
---

## Problem 1: Spawn Logic (Core)

### Goal
Decide **where** and **when** the core spawns builder bots, and which role each bot gets.

### Constraints
- Core is a 3×3 footprint. Bots spawn on one of the 9 core tiles via `spawn_builder(pos)`.
- `can_spawn(pos)` must be checked before spawning.
- Each spawned bot needs to know its role: **1** = harvester builder, **2** = attacker, **3** = defender (future).

### Spawn Placement Strategy
1. **Cardinal-first spawning** — Spawn the first 4 bots on the N/S/E/W edges of the core. These directions give the best straight-line exploration coverage.
   - Pick a random cardinal direction first, then its opposite, then random of the remaining two, then the last.
   - If a cardinal tile is blocked, fall back to the nearest diagonal.
2. **Later spawns** — After the initial 4, fill diagonals or re-use cardinals as tiles free up.

### Role Assignment
- Currently: **random choice** among all valid roles (1, 2, 3) — placeholder logic.
- Planned: titanium-based thresholds or scouting-driven decisions (TODO in code).

### Role Communication — Fixed Bulletin Board

Each `Player` instance is isolated — the core and the bot share no memory. A single permanent marker tile ("bulletin board") is the communication channel.

#### Bulletin Tile Location

Fixed tile **2 tiles west** of core center: `(cx-2, cy)`.
- Within core's action radius (distance² = 4 ≤ 8 ✓).
- Within any bot's vision from any core tile (worst case distance² = 10 ≤ 20 ✓).
- Fallback: if west tile is a wall/ore, tries east → north → south (deterministic — both core and bots run the same selection logic so they always agree).

#### Marker Encoding (role only)

```
Value 0 : idle — no spawn this turn
Value 1 : harvester builder
Value 2 : attacker
Value 3 : defender

encode: value = role
decode: role = value (if 1-3, else idle)
```

No direction is encoded — bots determine their own exit direction by moving outward from core.

#### Protocol

**Every core turn:**
- **Spawning:** `place_marker(bulletin, role)` then `spawn_builder(tile)`.
  Marker is written BEFORE spawn so the new bot can read it in the same round
  (units act in spawn order — core first, then bots).
- **Not spawning:** `place_marker(bulletin, 0)` — clears the bulletin.

**Bot's first run():**
1. Read bulletin marker at the known fixed position.
2. Store `self.role` (1, 2, or 3).
3. Add bulletin tile to `self.forbidden_tiles` — bot will never walk on or build over this tile.
4. Bot determines its own exit direction by moving outward from core center.
5. If marker is 0 or unreadable → default to role 1 (harvester).

#### Timing — Same-Round Read

```
Round N (all in spawn order):
  Core: place_marker(bulletin, role=2)   ← free, no cooldown
  Core: spawn_builder(S)                 ← action cooldown
  ...existing bots act...
  Bot:  first run() → reads bulletin → role=2 ✓
```

The bot acts in the same round it's spawned (end of spawn order), so it reads the correct marker value before the core can overwrite it next round.

#### Why This Works
- **Permanent tile**: No cleanup needed. The bulletin is never built over.
- **Deterministic**: Both core and bots compute the same tile position.
- **Bots avoid it**: `forbidden_tiles` set prevents accidental road/conveyor placement.
- **Robust**: If bulletin is unreadable (wall, enemy destroyed it, out of bounds), bots default to harvester + outward direction.
- **Low cost**: Markers are free. One placement per round regardless of spawning.

### Open Questions
- [ ] Should spawn order adapt to scouting info (e.g., enemy nearby → prioritize attackers early)?

---

## Problem 2: Harvester Builder Behavior

### 2a. Movement System

The bot operates as a **state machine** with three modes:

#### States
1. **EXPLORE** — no ore in sight, chase the frontier of the unknown
2. **SEEK_ORE** — ore spotted in vision, pathfind toward it
3. **RETURN_TO_CORE** — harvester built, lay conveyors back to core

---

#### Local Map Memory (foundation for everything)

Each bot maintains two personal maps keyed by `(x, y)` tuples:
- `terrain_map: dict[(int,int), int]` — terrain codes: `T_UNKNOWN=0`, `T_EMPTY=1`, `T_WALL=2`, `T_ORE_TI=3`, `T_ORE_AX=4`. Only written once per tile (unknown tiles filled on first sight).
- `entity_map: dict[(int,int), int]` — entity codes (`E_CORE`, `E_CONVEYOR`, etc.). Enemy entities use `code + ENEMY_OFFSET (16)`. Refreshed every turn (cleared then repopulated from `get_nearby_buildings()` + `get_nearby_units()`).
- Updated **every turn** by scanning `get_nearby_tiles()`, `get_nearby_buildings()`, `get_nearby_units()`.
- Any position NOT in `terrain_map` is **unknown** territory.
- This is instance-level state (persists across rounds for this bot).
- Also store `core_pos` (saved at spawn) for outward-bias calculations.

---

#### EXPLORE Mode — Frontier-Based Exploration

**Core idea**: Always move toward the edge of what you haven't seen yet. This naturally covers the map, routes around walls, and never oscillates.

**What is a frontier?**
- A "frontier" tile is any **unknown** tile that is adjacent to a **known passable** tile (i.e., reachable from explored territory).
- Frontier = the boundary between what we know and what we don't.

**Each turn**:
1. Update `known_map` from vision.
2. Check for ore in vision — if found, switch to SEEK_ORE (see below).
3. Identify all frontier tiles visible or known near the bot.
4. Score each of the 8 adjacent move directions (skip invalid ones) by:

| Factor | Weight | Description |
|--------|--------|-------------|
| Frontier proximity | **+3** | Move gets closer to the nearest frontier tile (Eucledian Distance) |
| Outward from core | **+1** | Move increases distance from `core_pos` |
| Not recently visited | **+1** | Target tile is NOT in last 6 positions |
| Random jitter | **+[0,1)** | Small random float to break ties and add variety |

5. Pick the direction with the **highest score**.
6. Build road on target tile, then move. If can't afford → **skip entire turn** (no move, no state change, retry next round).

**Why this works**:
- **No oscillation**: Explored tiles have no frontier near them, so the bot is never drawn backward. The visited-set penalty adds extra safety.
- **Walls handled naturally**: Walls aren't passable, so they're never frontier tiles. The bot routes *around* walls to find frontier on the other side — no special wall-following logic needed.
- **Adapts to map shape**: Unlike a fixed heading, the bot goes where the unknowns actually are. If one direction is a dead end, it pivots to where there's still unexplored space.
- **Bots spread out**: Multiple bots starting in different directions will explore different frontiers. As one bot clears an area, there's no frontier left there for others.

**Friendly bot avoidance**: If a friendly builder bot is visible within ~3 tiles ahead in your planned direction, add a **-2 penalty** to that direction's score. This pushes bots apart and reduces redundant exploration.

**Edge case — no reachable frontier visible**:
- If no frontier tile is within vision, use A* on `known_map` to pathfind toward the nearest frontier in memory.
- If `known_map` has no frontier at all (fully explored local area), move in the direction that maximizes distance from core as a fallback.

---

#### SEEK_ORE Mode — A* Pathfinding

**Trigger**: During any state, each turn scan visible tiles for ore:
```
for pos in ct.get_nearby_tiles():
    if ct.get_tile_env(pos) in (Environment.ORE_TITANIUM, Environment.ORE_AXIONITE):
        → switch to SEEK_ORE, set target = pos
```
If multiple ore tiles are visible, pick the **closest** one (Manhattan distance). Ties broken by preferring the one more outward from core (likely less contested).

**Pathfinding**:
- Use A* from current position to a tile **adjacent** to the ore (not the ore tile itself — bot needs to stand next to it to build harvester).
- **Only cardinal moves** (N/E/S/W) — conveyors will follow this path later.
- Walls are impassable. Use known wall positions from `known_map`.
- Recompute path each turn (vision reveals new walls, path may need updating).
- Manhattan distance as heuristic.
- Build road on each step before moving.

**On arrival**: Bot is adjacent to ore → `build_harvester(ore_pos)` → switch to RETURN_TO_CORE.

**If ore disappears** (enemy harvested it, or harvester already there): Switch back to EXPLORE.

**Can't afford to build road/harvester?** — Same rule: **skip entire turn**, retry next round. No state changes, no direction changes.

### 2b. Return to Core — Conveyor Chain Construction

After building a harvester adjacent to ore, the bot switches to **RETURN_TO_CORE** and walks back toward the core, laying conveyors as it goes. The goal: a complete conveyor chain from the harvester to an adjacent tile of the core.

---

#### Overview

The bot **retraces a path from the harvester toward the core**, placing one conveyor per tile. It does NOT plan the full path up front — it uses a **greedy step-by-step A\* re-plan each turn**, because the bot's `known_map` may be incomplete and walls may force detours.

Key constraints the algorithm must respect:
1. **Never build a conveyor on an ore tile** — this would block future harvesters.
2. **Prefer not to merge into existing friendly conveyors** — keep chains independent so one broken link doesn't cascade. Only merge as a last resort when no other path exists.
3. **Bridges are first-class edges in A\*** — the pathfinder's graph includes both cardinal conveyor steps AND bridge jumps over walls. A\* picks whichever is cheaper, so a 1-bridge shortcut naturally beats a 10-conveyor detour without any special-case logic.
4. **Cardinal moves only for conveyors** — conveyors point N/S/E/W only, so normal steps are cardinal. Bridge edges can jump to any tile within distance² ≤ 9.

---

#### State for RETURN_TO_CORE

```
self.chain_start: Position       # tile where the harvester sits (conveyor chain starts adjacent to this)
self.chain_cursor: Position      # current tile the bot is building at (starts at harvester-adjacent tile, advances toward core)
self.chain_direction: Direction  # direction the NEXT conveyor should point (toward core)
```

---

#### Algorithm — Bridge-Aware A\* (Full Path Planning)

Instead of a greedy step-by-step approach, we plan the **full conveyor path** from harvester to core using a single A\* search on an augmented graph that includes bridge jumps as first-class edges. This lets the pathfinder naturally weigh "bridge over wall (20 Ti)" vs "detour around wall (N × 3 Ti conveyors)" and pick the cheapest option.

##### Graph Definition

Each node is a tile `(x, y)`. Edges:

| Edge type | From | To | Cost | Condition |
|-----------|------|----|------|-----------|
| **Cardinal conveyor** | any non-wall, non-ore tile | adjacent N/S/E/W tile | see tile costs below | target must not be a wall |
| **Bridge jump** | any non-wall, non-ore tile | any tile within distance² ≤ 9 | `BRIDGE_COST` (see below) | target must not be wall, not ore; at least one wall lies between src and target (otherwise a conveyor is cheaper) |

##### Tile Costs (for cardinal conveyor edges)

| Tile type | Edge cost | Rationale |
|-----------|-----------|-----------|
| Known empty (no building) | **1** | Normal conveyor step (~3 Ti) |
| Unknown tile | **2** | Mild penalty for uncertainty |
| Friendly conveyor already present | **15** | Strong avoidance but not blocked — merge as last resort |
| Ore tile | **∞ (impassable)** | Never build conveyor on ore |
| Wall tile | **∞ (impassable)** | Can't place conveyor on wall (but bridge edges jump over) |
| Enemy building | **∞ (impassable)** | Can't build there |

##### Bridge Edge Cost

```
BRIDGE_COST = 7
```

**Why 7?** A bridge costs ~20 Ti vs a conveyor at ~3 Ti, so cost-ratio is ~7:1. Setting bridge cost to 7 means A\* will prefer a bridge when the detour around the wall would require ≥ 8 conveyor steps. This is the right break-even point — a bridge saves time AND total cost when the alternative is a long walk around.

> This value can be tuned. Lower → more aggressive bridging. Higher → prefer walking around. 7 is the cost-neutral starting point.

##### A\* Details

```
Goal set  = tiles cardinally adjacent to core's 3×3 footprint (not wall, not ore)
Heuristic = Manhattan distance to nearest goal tile (admissible for cardinal moves)
            For bridge edges: still Manhattan to goal (admissible since bridge
            jumps always reduce distance by at most 3)
```

The path returned is a list of **(tile, edge_type)** pairs:
- `(tile, CONVEYOR)` → build a conveyor here
- `(tile, BRIDGE, target)` → build a bridge here targeting `target`

##### Per-Turn Execution Logic

A\* is re-run **every turn**. The bot's vision updates each round, so the known_map improves constantly — replanning every turn means the path always reflects the latest information with zero stale-path bugs. A\* on a local known_map is cheap (small graph, <2ms).

With bridge edges in the graph, A\* always finds a path. The only theoretical failure is being fully enclosed by walls thicker than bridge range (distance² > 9 in every direction), which doesn't occur on real maps.

```
Each turn in RETURN_TO_CORE:

1. UPDATE known_map from vision.

2. RUN bridge-aware A* from current position to core.
   → Returns full path as list of (tile, edge_type) pairs.

3. EXECUTE the first step on the path:

   step = path[0]

   a. IF step is (tile, CONVEYOR):
        - Determine direction: point toward path[1].tile
          (or toward core if this is the last step).
        - Is tile empty (no building)?
          → Build road first. Done for this turn (action cooldown).
            Next turn's replan will return same path; bot will see the
            road and replace it with conveyor.
        - Has a road on it?
          → can_build_conveyor(tile, direction) → build it.
            Move onto it. Track tile as built in `chain_built` set.
        - Has a friendly conveyor already (merge)?
          → Check our previous conveyor feeds into its input side.
            If yes → chain complete, DONE.
            If no → A* already accounted for this (cost=15), so this
            only happens as last resort. Build our conveyor pointing
            into it from a different adjacent tile if possible.

   b. IF step is (tile, BRIDGE, target):
        - can_build_bridge(tile, target)?
          → Yes: build the bridge.
            Set WALK_WAYPOINT = target.
            Pathfind for walking (diagonals OK, roads/conveyors) to
            reach target. Move one step toward waypoint.
          → On arrival at target next turn, A* replan picks up from
            there automatically.

   c. RESOURCE CHECK — can't afford the next build?
        → Skip entire turn. Retry next round.

4. IF bot is adjacent to core and last conveyor built feeds into core:
     → Switch state to EXPLORE. DONE.
```

---

#### Conveyor Direction Rules

The conveyor at each tile must point **toward the next tile in the chain** (toward core):

```
Path: [tile_0] → [tile_1] → [tile_2] → ... → [core_adjacent]

Conveyor at tile_0 points toward tile_1
Conveyor at tile_1 points toward tile_2
...
Conveyor at core_adjacent points toward core
```

Since conveyors only accept cardinal directions, and A* only uses cardinal moves, each step naturally gives us the correct direction.

---

#### Bridge Placement Details

Bridges are expensive (20 Ti base, +10% scaling) but A\* will choose them when they save enough conveyor steps. The cost=7 tuning means a bridge is preferred when the detour is ≥8 cardinal steps.

```
WALL WALL WALL WALL WALL
  .    .  [B]→→→→→[T]  .
  .    .   ↑  WALL  .   .
  .    .   ↑  WALL  .   .
  .   [C] [C]  .    .   .    ← conveyor chain approaching wall
```

B = bridge (on a non-wall tile adjacent to the wall)
T = bridge target (non-wall tile on other side, within distance² ≤ 9)

The bridge accepts resources from the conveyor behind it and teleports them to T.
From T onward, regular conveyors continue to core.

**Bot movement after bridge placement**: The bot can't walk through the wall either. After placing the bridge, it sets a WALK_WAYPOINT to T and pathfinds around the wall using roads/existing walkable tiles (diagonal moves OK for walking). On arrival at T, it resumes conveyor building.

---

#### Merging Into Existing Conveyors (Last Resort)

During step 5c, if the A* path crosses a tile that already has a friendly conveyor:

- **Default behavior**: Treat that tile as high-cost (50) in pathfinding so A* prefers alternatives.
- **If forced** (no alternative path): Stop building the chain. The last conveyor we built should point into the input side of the existing conveyor (one of its 3 non-output sides). This effectively merges our chain into the existing infrastructure. The resources from our harvester will flow through the existing chain to core.

Why avoid merging:
- Two harvesters feeding into one chain can cause backpressure (conveyors hold only 1 stack at a time).
- If the enemy destroys a shared conveyor, both harvesters lose their connection.

Why allow it as fallback:
- On tight maps with many walls, independent paths may not exist.
- A merged chain is better than no chain at all.

---

#### Bot Walking vs Conveyor Path (Road-First Building)

The bot's physical walking route during EXPLORE/SEEK_ORE may differ from the optimal conveyor path back to core. This means the conveyor path may cross tiles that have no road on them yet — the bot can't stand on bare ground and can only build on adjacent tiles.

**Solution**: When the next conveyor tile has no road/conveyor/walkable surface:
1. The bot must first **build a road** on that tile (cost: 1 Ti, action cooldown).
2. Next turn, **replace it with a conveyor** by building the conveyor on the same tile (building over the road).
3. This costs one extra turn and ~1 Ti per affected tile.

The execution logic in step 3a becomes:
```
To build conveyor on tile T:
  - Am I adjacent to T (distance² ≤ 2)?
    → No: pathfind toward T using walkable tiles (roads, conveyors). Move.
    → Yes:
      - Is T walkable (has road/conveyor) or is T empty?
        → If T is empty (no building): build road on T first. Wait next turn.
        → If T has a road: can_build_conveyor(T, dir) → build conveyor (replaces road).
        → If T has a friendly conveyor: merge case (see below).
      - After building conveyor on T, move onto it and advance chain_idx.
```

This is expected to happen rarely — most of the conveyor path will overlap with tiles the bot already roaded during exploration. But near walls or when the A\* conveyor path diverges from the explored route, road-first is necessary.

---

#### Edge Cases

| Situation | Handling |
|-----------|----------|
| Ore tile blocks cardinal path | A\* treats ore as impassable; path routes around |
| Enemy building on planned tile | `can_build_conveyor` fails → re-plan excluding tile |
| Bot dies mid-chain | Partial chain is useless but low cost; future bots may complete it or build parallel |
| Known_map incomplete | Unknown tiles get cost=3 in A\*; bot builds into fog, updating map as it goes. Re-plan when vision reveals obstacles |
| Multiple walls in sequence (thick wall) | Bridge range is distance²≤9 (~3 tiles). If wall is thicker, A\* routes around. Multiple bridges possible if cost-effective |
| Core adjacency blocked by buildings | Goal set includes ALL tiles cardinally adjacent to the 3×3 core; if all blocked, bot waits or self-destructs |
| Conveyor tile has no road (bot took different route) | Build road first, then replace with conveyor next turn (see section above) |
| Bot can't reach next conveyor tile | Pathfind to an adjacent walkable tile using roads; build road toward target if needed |

---

#### Cost Budget

A typical chain of length L costs:
- **L conveyors** × ~3 Ti each = ~3L Ti
- **0–2 bridges** × ~20 Ti each = 0–40 Ti
- **Roads for bot walking** were already built during EXPLORE/SEEK_ORE

For a chain of length 15: ~45 Ti in conveyors + maybe 1 bridge = ~65 Ti total. This is affordable when titanium < 2000 threshold is used for role switching.

## Problem 3: Attacker Behavior
*TODO*

## Problem 4: Conveyor Placement & Pathing
*Covered in Problem 2b above.*
