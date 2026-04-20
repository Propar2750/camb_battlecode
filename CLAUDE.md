# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Cambridge Battlecode (cambc) competition project. Bots are written in Python and use the `cambc` library which provides a `Controller` API for unit control. Each unit gets its own `Player` instance; the engine calls `Player.run(ct: Controller)` once per round. Only Python standard library is available -- no external packages. **WORK IN VERSION 18** (botv18). Do NOT modify botv14 or any earlier versions.

## Key Commands

```bash
# Run a local match (bot dirs are under bots/)
cambc run bots/botv18 bots/starter maps/default_small1.map26
cambc run bots/botv18 bots/starter --map-random    # random map
cambc run bots/botv18 bots/starter --watch          # auto-open visualizer after

# Test with enforced time limits (2ms/unit/round) -- local runner does NOT enforce time
cambc test-run bots/botv18 bots/starter maps/default_small1.map26

# Watch a replay
cambc watch replay.replay26

# Submit bot to platform
cambc submit bots/botv18

# Check ladder / team status
cambc ladder
cambc status

# Batch-run a bot across every map in parallel and tally results
python run_all_maps.py --bot-a bots/downloadedbotv15 --bot-b bots/botv18 -j 4
# or the bash equivalent (parses `cambc run` stdout):
./run_all_maps.sh 4
```

## Debugging

Use plain `print(...)` to log debug output — stdout is surfaced live in the terminal during `cambc run`, no `import sys` or `file=sys.stderr` needed.

**Do NOT use `ct.print()`** — that call goes into the replay bytestream, not the terminal, and clutters replays.

**Standard log format**: prefix every line with a short role tag, the round number, and the unit's `(x,y)` so logs from ~50 concurrent units can be grepped apart:

```python
print(f"[RA r{ct.get_current_round()} ({px},{py})] message here, key={val}")
```

Tag conventions: `RA` random-attack, `HV` harvester, `AT` attacker, `FB` foundry-builder, `CORE` core, `SCT` scout, `DEF` defender, `OD` offensive-defense, `CA` conveyor-attack, `OB` ore-blocker, `OA` outer-attacker, `MG` marker-guard, `HA` harvester-ax. Keep messages terse — one phase/decision per line.

## Architecture

- **`bots/`** -- Each subdirectory is a self-contained bot. A bot must have a `main.py` with a `Player` class exposing `def run(self, ct: Controller) -> None`.
- **`bots/botv18/`** -- **Latest bot** (~10300 lines across 25 files). Active development version. Extends the v11 mixin architecture with the ore-blocker and outer-attacker roles, dedicated sentinel/launcher top-level dispatch, and conveyor flow-rate measurement.
- **`bots/botv14/`** -- Previous stable checkpoint. Do NOT modify.
- **`bots/downloadedbotv15/`** -- Opponent snapshot used as baseline for `run_all_maps.py` / `run_all_maps.sh`.
- **`bots/botv11/`** -- (~8620 lines across 24 files). Introduced conveyor attack, attack follower, launcher, offensive defense, flow measure.
- **`bots/botv10/`** -- Previous version. Do NOT modify.
- **`bots/botv9/`** -- Older version.
- **`bots/botv8/`** -- Older version.
- **`bots/botv7/`** -- (~3500 lines across 16 files). Iteration on v6 mixin architecture. See "Bot Architecture (v6)" below.
- **`bots/botv6/`** -- (~6300 lines across 16 files). Mixin-based modular refactor of botv5.2.
- **`bots/botv5.2/`** -- (~2925 lines). Refined axionite delivery, marker re-placement.
- **`bots/botv5.1/`** -- (~2181 lines). Leader attacker, gunner placement.
- **`bots/botv5/`** -- (~1958 lines). Per-round A* budgets, ROLE_HARVESTER_AX.
- **`bots/botv4.1/`** -- (~1860 lines). Refined A* and intermediate waypoints.
- **`bots/botv4/`** -- (~1755 lines). First version with full A*, attacker coordination, conveyor cost model.
- **`bots/botv3/`** -- (~1627 lines). Added scouts and symmetry detection.
- **`bots/botv2/`** -- (~1168 lines). First role-based version.
- **`bots/botv1/`** -- Strategy planned in `STRATEGY.md` but no implementation.
- **`bots/starter/`** -- Minimal reference bot (~60 lines).
- **`maps/`** -- 61 map files (`.map26`), sizes 20x20 to 50x50, all rotationally/reflectionally symmetric.
- **`documentation/`** -- Full game spec (`spec/`), API reference (`api/`), and getting started guides.
- **`cambc.toml`** -- Project config: `bots_dir`, `maps_dir`, replay path, seed.

## Bot Architecture (v18)

v18 continues the mixin-based modular design first introduced in v6. The `Player` class in `main.py` composes ~20 mixins via MRO (see `bots/botv18/main.py:39` for the canonical order — do NOT reorder lightly, later mixins win on method conflicts).

**Dispatch**: `run(ct)` inspects `EntityType` and routes to `_run_core()`, `_run_bot()`, `_run_gunner()`, `_run_sentinel()`, or `_run_launcher()`. Gunners/sentinels/launchers now have dedicated top-level dispatch (v6 only had core/bot/gunner). `_run_bot()` then branches on `self.role`, which is read from the bulletin marker during `_init_bot()`.

### v18 role catalogue (14 roles)

Numeric codes in `constants.py`: `ROLE_HARVESTER=1`, `ROLE_ATTACKER=2`, `ROLE_DEFENDER=3`, `ROLE_SCOUT=4`, `ROLE_HARVESTER_AX=5`, `ROLE_FOUNDRY_BUILDER=6`, `ROLE_MARKER_GUARD=7`, `ROLE_OFFENSIVE_DEFENSE=8`, `ROLE_RANDOM_ATTACK=9`, `ROLE_ATTACK_AMBUSH=10`, `ROLE_ATTACK_SUPPORT=11`, `ROLE_CONVEYOR_ATTACK=12`, `ROLE_ATTACK_OUTER=13`, `ROLE_ORE_BLOCKER=14`. Each role lives in `role_<name>.py`; ambush/support share `_run_attack_follower`.

**Module breakdown**:
- `main.py` (198 lines) — Player class, `__init__` state, `run()` dispatch
- `constants.py` (184 lines) — All codes, direction maps, A* budgets, spawn thresholds
- `pathfinding.py` (354 lines) — `astar()` and `conveyor_astar()` implementations
- `navigation.py` (125 lines) — `_astar_harness()` with intermediate waypoints & resume state
- `local_map.py` (101 lines) — Terrain/entity/temp_entity map caching from vision
- `bulletin.py` (114 lines) — `_pick_bulletin_tile()` with complex fallback, `_read_bulletin()`
- `shared.py` (162 lines) — Goal calculation, exploration direction, utility methods
- `role_core.py` (187 lines) — Core spawning, queue management, raw axionite detection
- `role_harvester.py` (602 lines) — Ore exploration, harvester placement, conveyor chain building
- `role_harvester_ax.py` (230 lines) — Axionite ore targeting (similar to harvester)
- `role_attacker.py` (333 lines) — Enemy core pathfinding, conveyor destruction, gunner placement
- `role_scout.py` (159 lines) — Symmetry detection via candidate visitation
- `role_foundry.py` (496 lines) — Raw-ax detection, splitter placement, foundry building (4-phase)
- `role_defender.py` (17 lines) — Stub (TODO)
- `role_guard.py` (77 lines) — Bulletin marker protection & restoration
- `role_gunner.py` (14 lines) — Auto-fire on enemies

**Module-level shared state**: None. Each unit runs in its own `Player` instance with no shared state between units. All inter-unit communication goes through markers.

### Bot Architecture (v4–v5, legacy)

Older bots (v4 through v5.2) use a monolithic single `main.py` with the same role-based dispatch but all code inline.

### Marker Communication Protocol

**Bulletin tile**: v6 uses `_pick_bulletin_tile()` with complex fallback: prefers far diagonals (dist²=8 from core, away from enemy), then cardinal dist-2, knight-like positions, edge candidates. Both core and bots call the same function to agree on the tile. Must be within core's action radius (dist² ≤ 8) and bot vision from core tiles (dist² ≤ 20).

**Encoding** (u32, v18): `value = (symmetry << 4) | role`
- Bits 0-3: Role (1–14, see role catalogue above; 0 = scout symmetry report, no role)
- Bits 4-5: Symmetry (0=unknown, 1=180° rotation, 2=vertical reflection, 3=horizontal reflection)

The layout widened from v6 (3 role bits, shift=3) to v18 (4 role bits, shift=4) when the role count passed 7. Check `bulletin.py` for the decode mask before assuming any field width.

**Protocol**: Core places marker with role+symmetry, then spawns bot. Bot reads marker on first `run()`. Core skips the next round to avoid overwriting. Scouts report symmetry by placing a marker with role bits=0 and symmetry bits set.

### Local Map Caching

Three layers cached as `dict[(x,y) → int]`:
- **`terrain_map`** -- Environment codes (T_UNKNOWN=0, T_EMPTY=1, T_WALL=2, T_ORE_TI=3, T_ORE_AX=4). Set once per tile, never changes.
- **`entity_map`** -- Building/unit codes (E_CORE=1 through E_MARKER=15; enemy = code + ENEMY_OFFSET(16)). Refreshed from vision each round.
- **`temp_entity_map`** -- Transient builder bot positions only. Rebuilt each round from `get_nearby_units()`.

Updated in `_update_local_map()` every round from `get_nearby_tiles()` and `get_nearby_units()`.

### A* Pathfinding

Both live in `pathfinding.py`; the resume harness is in `navigation.py`.

**Next-step A*** (`astar()`): Returns next tile toward goal. 8-directional movement, Chebyshev distance heuristic. Treats walls, barriers, harvesters, foundries, markers, builder bots, turrets, enemy cores as impassable. Budget: 350 expansions/round (ASTAR_BUDGET_PER_ROUND), 2000 cumulative cap (ASTAR_TOTAL_EXPANSION_CAP). Returns resumption state if budget exhausted mid-search.

**Conveyor A*** (`conveyor_astar()`): Cardinal-only movement for building conveyor chains from harvester to core. Bridge edges (dist² ≤ 9) over walls. Tile costs: empty=1, unknown=2, ore_ti=4, ore_ax=8, bridge=7, merge=5, enemy_conv=12, enemy_armoured=30. Budget: 200/round, 3000 cumulative.

### Spawn Configuration (v18)

All thresholds live in `bots/botv18/constants.py` — treat that file as the source of truth; the summary below drifts when thresholds are tuned. Current values:

```
INITIAL_HARVESTERS = 3              (no resource gate)
MAX_SCOUTS = 1                      (Ti ≥ 40, round ≥ 50)
MAX_HARVESTERS = 5                  (Ti ≥ 400, round ≥ 300 for beyond initial)
MAX_HARVESTERS_AX = 1               (Ti ≥ 100, round ≥ 400, only if raw ax detected)
MAX_ATTACKERS = 1                   (Ti ≥ 200, round ≥ 200, only if symmetry known)
MAX_DEFENDERS = 3                   (on-demand when core sees enemy)
MAX_OFFENSIVE_DEFENDERS = 2         (on-demand when core sees enemy)
MAX_ATTACK_AMBUSH = 2 / MAX_ATTACK_SUPPORT = 2 / MAX_ATTACK_OUTER = 1  (follower pool spawned before attacker leader)
MAX_ORE_BLOCKERS = 0                (feature-flagged off; set >0 + ORE_BLOCKER_SPAWN_AFTER to enable)
RANDOM_ATTACK_TI_THRESHOLD = 60, RANDOM_ATTACK_ROUND_THRESHOLD = 51, RANDOM_ATTACK_COOLDOWN = 200
Ti reserve: after round 50, keep 2× (builder bot + sentinel) cost for emergency defense
```

Core spawns one bot every 2 rounds (places marker round N, skips N+1 so the new bot can read it before it is overwritten).

### Key Differences Between Versions

- **v4 → v4.1**: Refined A* logic, better intermediate waypoint handling, improved bridge pathfinding.
- **v4.1 → v5**: Per-round A* budgets with resume state (vs hard 500-cap), new ROLE_HARVESTER_AX for axionite mining + foundry building, `dbg()` function for stderr logging, higher penalties for enemy conveyors in conveyor A*.
- **v5 → v5.2**: Refined axionite delivery, gunner logic, marker re-placement, leader attacker.
- **v5.2 → v6**: Refactored monolithic main.py into 16 mixin-based modules (~6300 lines total). Added marker guard role (bulletin protection), foundry builder role (4-phase splitter+foundry pipeline), gunner role. Complex bulletin tile selection with directional fallback.
- **v6 → v11**: Added conveyor attack, attack follower (ambush + support), offensive defense, launcher, and flow-measurement mixins (~8620 lines). Widened bulletin encoding to 4-bit role.
- **v11 → v18**: Added outer attacker and ore-blocker roles, dedicated sentinel/launcher top-level dispatch, retuned spawn thresholds (e.g., initial harvesters 4→3, harvester round gate 100→300), and a titanium reserve gate that kicks in after round 50.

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
- **Builder bots attack by standing *on* the target tile and firing.** `can_fire(target)` is only `True` when the bot is at `target` — there is no adjacent-tile attack. Since bots can't enter impassable tiles, **impassable enemy buildings (turrets, foundry, barrier, launcher, enemy harvester, enemy core) cannot be attacked by builder bots at all** — route around them or give up on that tile. Walkable enemy buildings (conveyor, splitter, armoured conveyor, bridge, road) *can* be attacked: move onto them, then fire on the next round from the bot's own position. 2 damage per shot, 2 Ti per shot.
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
| Breach | 2 | 24 |

## Important: Handling `_astar_harness` Return Values

`_astar_harness()` returns three distinct values — callers **must** distinguish all three:

| Return | Meaning | Correct action |
|--------|---------|----------------|
| `(x, y)` tuple | Next step found | Build road + move |
| `False` | Budget exhausted, A* still computing — will resume next round | **`return`** (do nothing, wait) |
| `None` | A* truly failed (goal impassable, unreachable, etc.) | Role-specific recovery |

### The `False` vs `None` bug

`False` and `None` are both falsy in Python. Using `if nxt:` or lumping them into an `else` branch causes the unit to random-walk or run fallback logic when A* is merely mid-computation. This **discards the saved A* state** (the random move changes position, so the resume check `s_sx == sx` fails next round), degrading multi-round A* into repeated partial searches with random walks.

### Correct patterns

**With fallback (random walk, direct walk, etc.):**
```python
nxt = self._astar_harness(...)
if nxt is False:
    return  # A* still computing, wait for next round
if nxt is not None:
    # move logic
else:
    # fallback — A* truly failed
```

**Without fallback (just return if can't move):**
```python
nxt = self._astar_harness(...)
if nxt is not None and nxt is not False:
    # move logic
```

**Never do this:**
```python
if nxt:          # BUG: False falls through to else
    # move
else:
    # fallback runs on budget-exhausted too
```

### Role-specific `None` handling

`_handle_astar_result()` in `navigation.py` is shared by **all roles**. When A* fails (result codes 1–4), it returns `None` to the caller. **Do NOT add role-specific recovery logic inside `_handle_astar_result`** — different callers need different recovery actions:

- `_calculate_goal` (harvester): marks goal unreachable, triggers recalculation.
- `_advance_to_next` / `_execute_bridge_step` (conveyor building): currently silently no-ops on `None` — should invalidate the conveyor path to force a replan.
- Other roles: have their own recovery (or idle).

**Always handle `nxt is None` in the caller**, not in the shared handler. When adding new `_astar_harness` call sites, explicitly handle the `None` case with context-appropriate recovery (e.g., invalidate conveyor path, mark tile unreachable, pick new goal).

## Important: Step Off Before Building Non-Walkable Buildings

Builder bots must **always step off a tile before building any non-walkable structure on it** (sentinels, gunners, harvesters, barriers, etc.). Conveyors and roads are walkable and can be built under the bot, but everything else requires the bot to be on an **adjacent** tile (action radius r²≤2, dist²>0).

**Common bug**: A* paths the bot *onto* a passable target tile (empty tile, or a walkable conveyor). Then `can_build_sentinel(target_pos, dir)` returns `False` because the bot occupies the tile. The bot gets stuck retrying forever.

**Always check `dist² == 0` before building non-walkable buildings.** If the bot is on the target tile, step off to any adjacent tile first, then build on the next round. Example pattern:
```python
if px == tx and py == ty:
    for d in DIRECTIONS:
        if ct.can_move(d):
            ct.move(d)
            return  # retry build next round
```
