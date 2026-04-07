# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Cambridge Battlecode (cambc) competition project. Bots are written in Python and use the `cambc` library which provides a `Controller` API for unit control. Each unit gets its own `Player` instance; the engine calls `Player.run(ct: Controller)` once per round. Only Python standard library is available -- no external packages. WORK IN VERSION 4

## Key Commands

```bash
# Run a local match (bot dirs are under bots/)
cambc run bots/botclaude bots/starter maps/default_small1.map26
cambc run bots/botclaude bots/starter --map-random    # random map
cambc run bots/botclaude bots/starter --watch          # auto-open visualizer after

# Test with enforced time limits (2ms/unit/round) -- local runner does NOT enforce time
cambc test-run bots/botclaude bots/starter maps/default_small1.map26

# Watch a replay
cambc watch replay.replay26

# Submit bot to platform
cambc submit bots/botclaude

# Check ladder / team status
cambc ladder
cambc status
```

## Architecture

- **`bots/`** -- Each subdirectory is a self-contained bot. A bot must have a `main.py` with a `Player` class exposing `def run(self, ct: Controller) -> None`.
- **`bots/botclaude/`** -- Earlier production bot (~825 lines). Role-based economy/combat with marker communication, 5-phase strategy, BFS pathfinding.
- **`bots/botv4/`** -- **Latest bot** (~1170 lines). Role-based (harvester/attacker/defender) with bulletin-board marker communication, A* pathfinding, conveyor chain building with merge support, bridge pathfinding, local map caching (terrain + entity layers), intermediate waypoints for long conveyor routes.
- **`bots/botv1/`** -- Strategy planned in STRATEGY.md but no implementation yet.
- **`bots/starter/`** -- Minimal reference bot (~60 lines).
- **`maps/`** -- 41 map files (`.map26`), sizes 20x20 to 50x50, all rotationally/reflectionally symmetric.
- **`documentation/`** -- Full game spec (`spec/`), API reference (`api/`), and getting started guides.
- **`cambc.toml`** -- Project config: `bots_dir`, `maps_dir`, replay path, seed.

## Bot API (cambc library)

Key imports: `Controller, Direction, EntityType, Environment, Position`

### Controller -- Core Methods

**Queries**: `get_position()`, `get_entity_type()`, `get_team()`, `get_current_round()`, `get_global_resources()` (returns ti, ax tuple), `get_scale_percent()`, `get_unit_count()`, `get_action_cooldown()`, `get_move_cooldown()`

**Vision**: `get_nearby_tiles(dist_sq)`, `get_nearby_buildings()`, `get_nearby_units()`, `is_in_vision(pos)`, `get_tile_env(pos)`, `get_tile_building_id(pos)`, `get_tile_builder_bot_id(pos)`, `is_tile_passable(pos)`

**Movement**: `move(direction)` / `can_move(direction)` -- builder bots only, requires move_cooldown == 0

**Building** (builder bots): `build_conveyor(pos, dir)`, `build_road(pos)`, `build_harvester(pos)`, `build_gunner(pos, dir)`, `build_sentinel(pos, dir)`, `build_breach(pos, dir)`, `build_launcher(pos)`, `build_bridge(pos, target_pos)`, `build_barrier(pos)`, `build_splitter(pos, dir)` -- each has a `can_build_*` counterpart

**Core-only**: `spawn_builder(pos)` / `can_spawn(pos)`, `convert(amount)` (1 Ax -> 4 Ti)

**Markers**: `place_marker(pos, value)` / `can_place_marker(pos)` -- one u32 marker per round per unit, cannot overwrite enemy markers. `get_marker_value(id)`.

**Combat**: `fire(target)` / `can_fire(target)`, `rotate(direction)` (gunner, costs 10 Ti), `launch(bot_pos, target_pos)` / `can_launch(...)`, `get_gunner_target()`, `get_attackable_tiles()`, `get_ammo_amount()`, `get_ammo_type()`

**Costs**: `get_builder_bot_cost()`, `get_conveyor_cost()`, `get_harvester_cost()`, `get_gunner_cost()`, `get_sentinel_cost()`, etc. -- all return (ti, ax) tuples

**Debug**: `draw_indicator_line(pos_a, pos_b, r, g, b)`, `draw_indicator_dot(pos, r, g, b)`, `print()` captured to replay

### Types

- **EntityType** -- CORE, BUILDER_BOT, GUNNER, SENTINEL, BREACH, LAUNCHER, CONVEYOR, SPLITTER, ARMOURED_CONVEYOR, BRIDGE, HARVESTER, FOUNDRY, ROAD, BARRIER, MARKER
- **Direction** -- NORTH, SOUTH, EAST, WEST, NORTHEAST, NORTHWEST, SOUTHEAST, SOUTHWEST, CENTRE. Methods: `rotate_left()`, `rotate_right()`, `opposite()`, `delta()`. Filter out CENTRE for movement.
- **Position** -- NamedTuple(x, y). (0,0) is top-left. Methods: `add(direction)`, `distance_squared(other)`, `direction_to(other)`
- **Environment** -- EMPTY, WALL, ORE_TITANIUM, ORE_AXIONITE

## Critical Game Mechanics

- **2ms CPU per unit per round** -- exceeded = execution interrupted, no resumption. Local runner does NOT enforce this; use `cambc test-run`.
- **Max 50 units per team** (49 + core). `get_unit_count()` includes core.
- **2000 rounds max**. Tiebreakers in order: refined axionite delivered, titanium delivered, harvesters alive, axionite stored, titanium stored, coinflip.
- **Cost scaling** is additive: each entity adds a percentage to ALL future costs. Builder bots +20%, harvesters +5%, gunners/breach/launcher +10%, sentinel +20%, roads +0.5%, conveyors +1%, foundry +100%. Scaling decreases when entities are destroyed.
- **Starting resources**: 500 Ti, 0 Ax. Passive income: 10 Ti every 4 rounds.
- **Conveyors are cardinal-only** (N/S/E/W). Accept input from 3 non-output sides. Resources move in stacks of 10. Resources CAN be sent to enemy buildings.
- **Turrets need ammo** fed via conveyors. Only accept resources when completely empty. Raw axionite fed to turrets is destroyed. Refined axionite boosts gunner damage (10->30) and adds stun to sentinel hits.
- **Builder bots can attack** for 2 damage costing 2 Ti per hit.
- **Maps are symmetric** -- enemy core position can be inferred by 180-degree rotation.
- **Launchers throw builder bots** up to distance^2=26, bypassing walls. No ammo needed.
- **Breach has friendly fire** on splash (8 surrounding tiles).
- Buildings must be built within action radius (r^2=2 for builder bots, r^2=8 for core spawning).
- Units must build roads/conveyors on a tile before moving onto it.
- The `can_*` methods should always be checked before performing the corresponding action.
