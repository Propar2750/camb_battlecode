# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Cambridge Battlecode (cambc) competition project. Bots are written in Python and use the `cambc` library which provides a `Controller` API for unit control. Each unit gets its own `Player` instance; the engine calls `Player.run(ct: Controller)` once per round. Only Python standard library is available -- no external packages. **WORK IN VERSION 5** (botv5).

## Key Commands

```bash
# Run a local match (bot dirs are under bots/)
cambc run bots/botv5 bots/starter maps/default_small1.map26
cambc run bots/botv5 bots/starter --map-random    # random map
cambc run bots/botv5 bots/starter --watch          # auto-open visualizer after

# Test with enforced time limits (2ms/unit/round) -- local runner does NOT enforce time
cambc test-run bots/botv5 bots/starter maps/default_small1.map26

# Watch a replay
cambc watch replay.replay26

# Submit bot to platform
cambc submit bots/botv5

# Check ladder / team status
cambc ladder
cambc status
```

## Architecture

- **`bots/`** -- Each subdirectory is a self-contained bot. A bot must have a `main.py` with a `Player` class exposing `def run(self, ct: Controller) -> None`.
- **`bots/botv5/`** -- **Latest bot** (~2400 lines). Role-based (harvester/attacker/defender/harvester_ax) with bulletin-board marker communication, resumable A* pathfinding with per-round budgets, conveyor chain building with merge + bridge support, local map caching (terrain + entity layers), axionite harvesting + foundry support.
- **`bots/botv4.1/`** -- Previous version (~1860 lines). Refined A* and intermediate waypoints.
- **`bots/botv4/`** -- (~1755 lines). First version with full A*, attacker coordination, conveyor cost model.
- **`bots/botv3/`** -- (~1627 lines). Added scouts and symmetry detection.
- **`bots/botv2/`** -- (~1168 lines). First role-based version.
- **`bots/botv1/`** -- Strategy planned in `STRATEGY.md` (420-line design doc covering bulletin protocol, exploration, A*, conveyor algorithms) but no implementation.
- **`bots/starter/`** -- Minimal reference bot (~60 lines).
- **`maps/`** -- 41 map files (`.map26`), sizes 20x20 to 50x50, all rotationally/reflectionally symmetric.
- **`documentation/`** -- Full game spec (`spec/`), API reference (`api/`), and getting started guides.
- **`cambc.toml`** -- Project config: `bots_dir`, `maps_dir`, replay path, seed.

## Bot Architecture (v4+)

All production bots share this structure in a single `main.py`:

**Player class**: `__init__` sets up state → `run(ct)` dispatches to `_run_core()` or `_run_bot()` → bot reads role from bulletin marker on first run → executes role-specific handler (`_run_harvester()`, `_run_attacker()`, `_run_defender()`, `_run_scout()`, `_run_harvester_ax()` in v5).

**Module-level shared state**: `_atk_claimed_targets` dict maps `(x,y) → round_number` for attacker coordination across all Player instances in the same process.

### Marker Communication Protocol

**Bulletin tile**: Fixed at 2 tiles west of core center `(cx-2, cy)`. Fallback: east → north → south if wall. Within core's action radius (dist²=4 ≤ 8) and any bot's vision from core tiles (dist²=10 ≤ 20).

**Encoding** (u32): `value = (symmetry << 3) | role`
- Bits 0-2: Role (1=harvester, 2=attacker, 3=defender, 4=scout, 5=harvester_ax)
- Bits 3-4: Symmetry (0=unknown, 1=180° rotation, 2=vertical reflection, 3=horizontal reflection)

**Protocol**: Core places marker with role+symmetry, then spawns bot. Bot reads marker on first `run()`. Core skips the next round to avoid overwriting. Scouts report symmetry by placing a marker with role bits=0 and symmetry bits set.

### Local Map Caching

Three layers cached as `dict[(x,y) → int]`:
- **`terrain_map`** -- Environment codes (T_UNKNOWN=0, T_EMPTY=1, T_WALL=2, T_ORE_TI=3, T_ORE_AX=4). Set once per tile, never changes.
- **`entity_map`** -- Building/unit codes (E_CORE=1 through E_MARKER=15; enemy = code + ENEMY_OFFSET(16)). Refreshed from vision each round.
- **`temp_entity_map`** -- Transient builder bot positions only. Rebuilt each round from `get_nearby_units()`.

Updated in `_update_local_map()` every round from `get_nearby_tiles()` and `get_nearby_units()`.

### A* Pathfinding

**Next-step A*** (`astar()`): Returns next tile toward goal. 8-directional movement, Chebyshev distance heuristic. Treats walls, barriers, harvesters, foundries, markers, builder bots, turrets, enemy cores as impassable.

**v5 budget system**: 350 expansions/round (ASTAR_BUDGET_PER_ROUND), 2000 cumulative cap (ASTAR_TOTAL_EXPANSION_CAP). Returns resumption state if budget exhausted mid-search.

**Conveyor A*** (`conveyor_astar()`): Cardinal-only movement for building conveyor chains from harvester to core. Bridge edges (dist² ≤ 9) over walls. Tile costs: empty=1, unknown=2, ore_ti=4, ore_ax=8, bridge=7, merge=5, enemy_conv=12, enemy_armoured=30. Budget: 200/round, 3000 cumulative (v5).

### Spawn Configuration (v5)

```
Initial harvesters: 4 (no resource gate)
Total Ti harvesters: 4 max, Ti > 1000 for additional
Ax harvesters: 2 max, Ti > 500
Scouts: 0 (disabled)
Attackers: 0 (disabled)
```

### Key Differences Between Versions

- **v4 → v4.1**: Refined A* logic, better intermediate waypoint handling, improved bridge pathfinding.
- **v4.1 → v5**: Per-round A* budgets with resume state (vs hard 500-cap), new ROLE_HARVESTER_AX for axionite mining + foundry building, `dbg()` function for stderr logging, higher penalties for enemy conveyors in conveyor A*.

## Bot API (cambc library)

Key imports: `Controller, Direction, EntityType, Environment, Position`

### Controller -- Core Methods

**Queries**: `get_position()`, `get_entity_type()`, `get_team()`, `get_current_round()`, `get_global_resources()` (returns ti, ax tuple), `get_scale_percent()`, `get_unit_count()`, `get_action_cooldown()`, `get_move_cooldown()`, `get_cpu_time_elapsed()` (microseconds spent this round)

**Vision**: `get_nearby_tiles(dist_sq)`, `get_nearby_buildings()`, `get_nearby_units()`, `is_in_vision(pos)`, `get_tile_env(pos)`, `get_tile_building_id(pos)`, `get_tile_builder_bot_id(pos)`, `is_tile_passable(pos)`

**Movement**: `move(direction)` / `can_move(direction)` -- builder bots only, requires move_cooldown == 0

**Building** (builder bots): `build_conveyor(pos, dir)`, `build_road(pos)`, `build_harvester(pos)`, `build_gunner(pos, dir)`, `build_sentinel(pos, dir)`, `build_breach(pos, dir)`, `build_launcher(pos)`, `build_bridge(pos, target_pos)`, `build_barrier(pos)`, `build_splitter(pos, dir)` -- each has a `can_build_*` counterpart

**Core-only**: `spawn_builder(pos)` / `can_spawn(pos)`, `convert(amount)` (1 Ax -> 4 Ti)

**Markers**: `place_marker(pos, value)` / `can_place_marker(pos)` -- one u32 marker per round per unit, cannot overwrite enemy markers. `get_marker_value(id)`.

**Combat**: `fire(target)` / `can_fire(target)`, `rotate(direction)` (gunner, costs 10 Ti), `launch(bot_pos, target_pos)` / `can_launch(...)`, `get_gunner_target()`, `get_attackable_tiles()`, `get_ammo_amount()`, `get_ammo_type()`

**Other**: `heal(pos)` (costs 1 Ti, heals 4 HP), `get_bridge_target(id)`, `get_stored_resource_id(id)` (resource stack in conveyor/splitter/bridge/foundry)

**Costs**: `get_builder_bot_cost()`, `get_conveyor_cost()`, `get_harvester_cost()`, `get_gunner_cost()`, `get_sentinel_cost()`, etc. -- all return (ti, ax) tuples

**Debug**: `draw_indicator_line(pos_a, pos_b, r, g, b)`, `draw_indicator_dot(pos, r, g, b)`, `print()` captured to replay

### Types

- **EntityType** -- CORE, BUILDER_BOT, GUNNER, SENTINEL, BREACH, LAUNCHER, CONVEYOR, SPLITTER, ARMOURED_CONVEYOR, BRIDGE, HARVESTER, FOUNDRY, ROAD, BARRIER, MARKER
- **Direction** -- NORTH, SOUTH, EAST, WEST, NORTHEAST, NORTHWEST, SOUTHEAST, SOUTHWEST, CENTRE. Methods: `rotate_left()`, `rotate_right()`, `opposite()`, `delta()`. Filter out CENTRE for movement.
- **Position** -- NamedTuple(x, y). (0,0) is top-left. Methods: `add(direction)`, `distance_squared(other)`, `direction_to(other)`
- **Environment** -- EMPTY, WALL, ORE_TITANIUM, ORE_AXIONITE

## Critical Game Mechanics

- **2ms CPU per unit per round** -- exceeded = execution interrupted, no resumption. Local runner does NOT enforce this; use `cambc test-run`. Use `get_cpu_time_elapsed()` to monitor.
- **Max 50 units per team** (49 + core). `get_unit_count()` includes core.
- **2000 rounds max**. Tiebreakers in order: refined axionite delivered, titanium delivered, harvesters alive, axionite stored, titanium stored, coinflip.
- **Cost scaling** is additive: each entity adds a percentage to ALL future costs. Builder bots +20%, harvesters +5%, gunners/breach/launcher +10%, sentinel +20%, roads +0.5%, conveyors +1%, foundry +100%. Scaling decreases when entities are destroyed.
- **Starting resources**: 500 Ti, 0 Ax. Passive income: 10 Ti every 4 rounds.
- **Conveyors are cardinal-only** (N/S/E/W). Accept input from 3 non-output sides. Resources move in stacks of 10. Resources CAN be sent to enemy buildings.
- **Turrets need ammo** fed via conveyors. Only accept resources when completely empty. Raw axionite fed to turrets is destroyed. Refined axionite boosts gunner damage (10->30) and adds stun to sentinel hits.
- **Builder bots can attack** for 2 damage costing 2 Ti per hit.
- **Maps are symmetric** -- enemy core position can be inferred by 180-degree rotation, vertical reflection, or horizontal reflection. Scouts determine which symmetry type.
- **Launchers throw builder bots** up to distance^2=26, bypassing walls. No ammo needed.
- **Breach has friendly fire** on splash (8 surrounding tiles).
- Buildings must be built within action radius (r^2=2 for builder bots, r^2=8 for core spawning).
- Units must build roads/conveyors on a tile before moving onto it.
- The `can_*` methods should always be checked before performing the corresponding action.

### Vision & Action Radii

| Entity | Vision r² | Action r² |
|--------|-----------|-----------|
| Core | 36 | 8 (spawn) |
| Builder bot | 20 | 2 (build) |
| Sentinel | 32 | -- |
| Launcher | 26 | -- |
| Gunner | 13 | -- |
| Breach | 13 | -- |
