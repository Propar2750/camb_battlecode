# Graph Report - bots/botv18 + documentation  (2026-04-17)

## Corpus Check
- 45 files · ~65,944 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 637 nodes · 1005 edges · 55 communities detected
- Extraction: 80% EXTRACTED · 20% INFERRED · 0% AMBIGUOUS · INFERRED: 203 edges (avg confidence: 0.73)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- [[_COMMUNITY_Pathfinding & HarvesterFoundry|Pathfinding & Harvester/Foundry]]
- [[_COMMUNITY_Constants & Encoding Tables|Constants & Encoding Tables]]
- [[_COMMUNITY_Player Dispatch & Mixin Composition|Player Dispatch & Mixin Composition]]
- [[_COMMUNITY_Shared Bot Infrastructure|Shared Bot Infrastructure]]
- [[_COMMUNITY_Attack Follower (AmbushSupport)|Attack Follower (Ambush/Support)]]
- [[_COMMUNITY_Axionite Conveyor Builder|Axionite Conveyor Builder]]
- [[_COMMUNITY_Attacker & Outer Attacker|Attacker & Outer Attacker]]
- [[_COMMUNITY_Offensive Defense|Offensive Defense]]
- [[_COMMUNITY_Random Attack|Random Attack]]
- [[_COMMUNITY_Conveyor Attack & Guardian|Conveyor Attack & Guardian]]
- [[_COMMUNITY_Ore Blocker|Ore Blocker]]
- [[_COMMUNITY_Axionite Harvester Goals|Axionite Harvester Goals]]
- [[_COMMUNITY_Core Spawn Logic|Core Spawn Logic]]
- [[_COMMUNITY_Scout & Symmetry Detection|Scout & Symmetry Detection]]
- [[_COMMUNITY_Navigation & A Harness|Navigation & A* Harness]]
- [[_COMMUNITY_Flow Measurement|Flow Measurement]]
- [[_COMMUNITY_Turret Run Loops|Turret Run Loops]]
- [[_COMMUNITY_Turret Specifications|Turret Specifications]]
- [[_COMMUNITY_Harvester Family|Harvester Family]]
- [[_COMMUNITY_Titanium Economy|Titanium Economy]]
- [[_COMMUNITY_Player Initialization|Player Initialization]]
- [[_COMMUNITY_GunnerSentinel Mixins|Gunner/Sentinel Mixins]]
- [[_COMMUNITY_constants.py Entry|constants.py Entry]]
- [[_COMMUNITY_Quick Start Guide|Quick Start Guide]]
- [[_COMMUNITY_Starting Resources|Starting Resources]]
- [[_COMMUNITY_GameError Exception|GameError Exception]]
- [[_COMMUNITY_cambc run Command|cambc run Command]]
- [[_COMMUNITY_cambc submit Command|cambc submit Command]]
- [[_COMMUNITY_cambc watch Replay|cambc watch Replay]]
- [[_COMMUNITY_cambc.toml Config|cambc.toml Config]]
- [[_COMMUNITY_One Player Per Unit|One Player Per Unit]]
- [[_COMMUNITY_Installation Requirements|Installation Requirements]]
- [[_COMMUNITY_CLI Module Overview|CLI Module Overview]]
- [[_COMMUNITY_Ladder & Elo|Ladder & Elo]]
- [[_COMMUNITY_Debugging Guide|Debugging Guide]]
- [[_COMMUNITY_Submission Requirements|Submission Requirements]]
- [[_COMMUNITY_Armoured Conveyor|Armoured Conveyor]]
- [[_COMMUNITY_Harvester Building|Harvester Building]]
- [[_COMMUNITY_Barrier|Barrier]]
- [[_COMMUNITY_Entity Reference Tables|Entity Reference Tables]]
- [[_COMMUNITY_Spawn Thresholds|Spawn Thresholds]]
- [[_COMMUNITY_Titanium Reserve Gate|Titanium Reserve Gate]]
- [[_COMMUNITY_Core Adjacent Goals Helper|Core Adjacent Goals Helper]]
- [[_COMMUNITY_dbg() Helper|dbg() Helper]]
- [[_COMMUNITY_FlowMeasureMixin Class|FlowMeasureMixin Class]]
- [[_COMMUNITY_NavigationMixin Class|NavigationMixin Class]]
- [[_COMMUNITY_SharedBotMixin Class|SharedBotMixin Class]]
- [[_COMMUNITY_AttackFollowerMixin Class|AttackFollowerMixin Class]]
- [[_COMMUNITY_Ore Pair Finder|Ore Pair Finder]]
- [[_COMMUNITY_CoreMixin Class|CoreMixin Class]]
- [[_COMMUNITY_DefenderMixin Class|DefenderMixin Class]]
- [[_COMMUNITY_FoundryBuilderMixin Class|FoundryBuilderMixin Class]]
- [[_COMMUNITY_MarkerGuardMixin Class|MarkerGuardMixin Class]]
- [[_COMMUNITY_LauncherMixin Class|LauncherMixin Class]]
- [[_COMMUNITY_ScoutMixin Class|ScoutMixin Class]]

## God Nodes (most connected - your core abstractions)
1. `Player` - 51 edges
2. `One-time bot setup: find our core, compute initial exploration direction,` - 24 edges
3. `OreBlockerMixin` - 23 edges
4. `AttackFollowerMixin` - 21 edges
5. `OffensiveDefenseMixin` - 20 edges
6. `RandomAttackMixin` - 20 edges
7. `AxConveyorMixin` - 19 edges
8. `HarvesterMixin` - 16 edges
9. `ScoutMixin` - 15 edges
10. `AttackerMixin` - 13 edges

## Surprising Connections (you probably didn't know these)
- `Marker (u32 inter-unit comms)` --semantically_similar_to--> `Bulletin Marker Encoding (symmetry<<4 | role)`  [INFERRED] [semantically similar]
  documentation/spec/other-buildings.md → bots/botv18/constants.py
- `OreBlockerMixin` --semantically_similar_to--> `_mirror_pos()`  [INFERRED] [semantically similar]
  bots/botv18/role_ore_blocker.py → bots\botv18\shared.py
- `Resumable A* Rationale (2ms CPU budget)` --rationale_for--> `Computational Constraints (2ms, 1GB, stdlib)`  [INFERRED]
  bots/botv18/pathfinding.py → documentation/spec/overview.md
- `Player` --uses--> `FlowMeasureMixin`  [INFERRED]
  bots\botv18\main.py → bots\botv18\flow_measure.py
- `One-time bot setup: find our core, compute initial exploration direction,` --uses--> `FlowMeasureMixin`  [INFERRED]
  bots\botv18\main.py → bots\botv18\flow_measure.py

## Hyperedges (group relationships)
- **Bulletin Marker Inter-Unit Communication Protocol** — spec_marker, botv18_constants_roles, botv18_constants_symmetry, botv18_constants_bulletin_encoding, botv18_main_init_bot [EXTRACTED 0.90]
- **Resumable A* Pipeline (budget, saved state, CPU limit)** — botv18_pathfinding_astar, botv18_pathfinding_conveyor_astar, botv18_constants_astar_budgets, spec_computational_constraints [EXTRACTED 0.90]
- **Role Dispatch Flow (Player -> _run_bot -> role handler)** — botv18_main_player_class, botv18_main_run_dispatch, botv18_main_run_bot_role_dispatch, botv18_constants_roles [EXTRACTED 0.90]
- **Harvester-class roles reusing conveyor build machinery** — role_harvester_run_conveyor_build, role_harvester_ax_run, role_ax_conveyor_run, role_foundry_phase3, role_conveyor_attack_run [EXTRACTED 0.95]
- **Attack squad leader/follower coordination via bulletin** — role_attacker_run_attacker, role_attack_follower_run, role_outer_attacker_OuterAttackerMixin, bulletin_BulletinMixin [EXTRACTED 0.90]
- **Symmetry detection via terrain-mirror elimination (shared algorithm)** — role_scout_validate_symmetry, role_ax_conveyor_sym_tick, role_ore_blocker_OreBlockerMixin, role_random_attack_RandomAttackMixin, shared_mirror_pos [INFERRED 0.90]

## Communities

### Community 0 - "Pathfinding & Harvester/Foundry"
Cohesion: 0.05
Nodes (42): State machine to measure conveyor flow rate at tile (x,y).         Call every ro, conveyor_astar(), _get_core_adjacent_goals(), _get_tile_adjacent_goals(), _has_wall_between(), # TODO: problem making A* complex , time limit exceeding , to shorten the path, Return set of (x, y) tiles cardinally adjacent to the core 3x3 that can receive, Cardinal neighbors of a 1x1 target tile suitable for conveyor output.     Mirro (+34 more)

### Community 1 - "Constants & Encoding Tables"
Cohesion: 0.03
Nodes (70): A* Budgets (per round + total cap), Bulletin Marker Encoding (symmetry<<4 | role), Conveyor A* Tile Cost Table, Direction/Delta Lookup Maps, Entity Codes (E_NONE..E_MARKER, ENEMY_OFFSET), Impassable Sets (terrain/entities/enemies), Role Codes (ROLE_HARVESTER..ROLE_AX_CONVEYOR), Symmetry Codes (SYM_ROTATION/VERTICAL/HORIZONTAL) (+62 more)

### Community 2 - "Player Dispatch & Mixin Composition"
Cohesion: 0.04
Nodes (46): AttackerMixin, AttackFollowerMixin, AxConveyorMixin, BulletinMixin, _pick_bulletin_tile(), Mixin for reading/updating the bulletin-board marker.      State used:         s, Read the bulletin-board marker to learn role and symmetry.         Encoding: (sy, Re-read bulletin to pick up symmetry updates from scouts. (+38 more)

### Community 3 - "Shared Bot Infrastructure"
Cohesion: 0.05
Nodes (61): BulletinMixin, BulletinMixin._read_bulletin, BulletinMixin._refresh_symmetry, BulletinMixin._try_propagate_symmetry, FlowMeasureMixin._flow_find_meas_tiles, FlowMeasureMixin._measure_conveyor_flow, FlowMeasureMixin._flow_propagate, LocalMapMixin (+53 more)

### Community 4 - "Attack Follower (Ambush/Support)"
Cohesion: 0.09
Nodes (19): AttackFollowerMixin, Mixin for attack follower bots (AMBUSH + SUPPORT) that travel with the leader., Main entry point for attack follower each round., Scan entire vision radius. Returns (core_bots, all_bots) where         core_bots, Phase 1: poll bulletin and scan to identify the leader.          Every round we, Check if leader has started attacking an enemy conveyor.         Returns True if, Phase 2: follow the leader. Circle enemy base if leader lost.         Transition, Pick the best tile adjacent to leader (dist² ≤ 2) for the follower to stand on. (+11 more)

### Community 5 - "Axionite Conveyor Builder"
Cohesion: 0.1
Nodes (18): Refresh local map from vision data. Terrain is write-once (only updates, dbg(), AxConveyorMixin, Draw colored dots on each stored target and set self._debug_goal to         the, Return the cardinally-adjacent empty tile to target_ax that is closest         (, Try to find a valid (target_ti, target_ax, foundry_pos) triple from         curr, Clear the triple + all conveyor scratch so the bot can loop or retry., Return the (x, y) of the nearest unobserved tile within radius_sq of         the (+10 more)

### Community 6 - "Attacker & Outer Attacker"
Cohesion: 0.08
Nodes (18): AttackerMixin, Heal the most damaged friendly bot, gunner, sentinel, or launcher in action rang, Find and pathfind to the nearest enemy conveyor/bridge feeding the core., Place a gunner on the step-off tile facing the enemy core. Returns True if place, BFS from (gx, gy) to find upstream enemy conveyors feeding into this tile., BFS from (gx, gy) following conveyor output directions toward the core., Circle around the enemy core to gain vision and find conveyors.         Uses way, Attack the enemy conveyor/bridge on the bot's current tile. Returns True if dest (+10 more)

### Community 7 - "Offensive Defense"
Cohesion: 0.1
Nodes (17): OffensiveDefenseMixin, Rebuild the original friendly building from _odef_destroyed_info.          Suppo, Roam near an anchor point when idle. Defaults to core_pos.         Stays within, Offensive defense main loop.          Cycle: scan enemies → place gunner (prefer, Mixin for offensive defense: destroy active conveyor tiles and replace with sent, Find all conveyor tiles belonging to active (ore-carrying) chains.          Scan, Scan vision for enemy bots, turrets, conveyors, and barriers.          Returns (, Return a sentinel direction that covers the enemy but doesn't block ammo. (+9 more)

### Community 8 - "Random Attack"
Cohesion: 0.09
Nodes (17): RandomAttackMixin, Mixin for random attack role: mirror friendly positions, visit them on enemy sid, Mirror (x, y) according to symmetry type., Return the effective symmetry: known if available, else assumed., Compute enemy core position from effective symmetry., Compute midpoint between own core and enemy core., Get terrain code at (x, y), treating harvester tiles as underlying ore., Check visible tiles against mirrored positions to validate current symmetry. (+9 more)

### Community 9 - "Conveyor Attack & Guardian"
Cohesion: 0.08
Nodes (17): ConveyorAttackMixin, _get_enemy_core_adjacent_goals(), Reset conveyor chain-building state. Preserves sentinel/guardian state., Guardian mode: scan for damaged friendly buildings, walk to them, heal., Return set of (x, y) tiles cardinally adjacent to the enemy core 3x3 that can re, Mixin for conveyor attack role: extend conveyor chain toward enemy, sentinel, gu, DefenderMixin, Find the closest friendly building that has an enemy unit nearby (under attack). (+9 more)

### Community 10 - "Ore Blocker"
Cohesion: 0.13
Nodes (11): OreBlockerMixin, Return True if (x, y) is in the enemy half of the map.         Uses distance: e, Scan vision for any enemy core. If found, update position and confirm sym., Once symmetry confirmed, mirror visible tiles into terrain_map., Mirror cached ores. Only keeps targets in the ENEMY HALF., Adjacent ore (dist² ≤ 2) in enemy half only., Closest visible ore in enemy half (full vision range)., Nearest mirrored target (already filtered to enemy half in rebuild). (+3 more)

### Community 11 - "Axionite Harvester Goals"
Cohesion: 0.14
Nodes (10): HarvesterAxMixin, Mixin for axionite harvester: same as HarvesterMixin but targets T_ORE_AX., Calculate goal: nearest axionite tile, or extend direction from core outward., Mixin for shared goal calculation, exploration, and utility methods.      State, Calculate goal: nearest titanium tile, or extend direction from core outward., Return True if current position is at the map edge in init_dir direction., Return the Direction with the most unexplored tiles along a 15-tile ray., Return the direction delta with the most unexplored tiles along a 15-tile ray. (+2 more)

### Community 12 - "Core Spawn Logic"
Cohesion: 0.16
Nodes (9): CoreMixin, Rebuild spawn queue based on current resources and spawn counts.         First, Next available spawn direction, or None., Scan nearby units for enemy builder bots. Returns position of closest, or None., Count enemy units (builder bots) and enemy turrets visible to the core., Pick the spawn tile (adjacent to core) closest to target. Falls back to any avai, Scan nearby buildings for conveyors carrying raw axionite toward core., Core logic: spawn one bot every two rounds.         Round N  : place marker + s (+1 more)

### Community 13 - "Scout & Symmetry Detection"
Cohesion: 0.16
Nodes (7): Cross-check visible terrain against mirrored positions.         Returns True if, Current symmetry wrong. Remove from attempts, try next., Scan vision for enemy core. If found, determine symmetry from position., Find passable tile just outside the 3x3 enemy core tiles., Pick a passable tile adjacent to bulletin, closest to scout., Mixin for scout role: find symmetry via terrain validation, report via marker., ScoutMixin

### Community 14 - "Navigation & A* Harness"
Cohesion: 0.18
Nodes (9): NavigationMixin, Calculate an intermediate goal ~10 tiles toward (gx, gy).         Returns (ix,, Process astar() return value., Closest passable tile in the band dist² ∈ (2, 25] around self.enemy_core_pos, Wrapper around astar() with intermediate waypoint for long paths         and re, Mixin providing the A* harness (intermediate waypoints, resumable across rounds), Check if (x, y) is a valid goal: not in unreachable_tiles and not         compl, astar() (+1 more)

### Community 15 - "Flow Measurement"
Cohesion: 0.22
Nodes (6): FlowMeasureMixin, Propagate flow_rate to all tiles in the same linear chain segment as (x,y)., Finalize a flow measurement: propagate valid results, then reset., Mixin for measuring conveyor chain flow rate at a given tile.      State: _flow_, Reset all flow measurement state back to idle., Starting from (start_x, start_y), walk upstream via conv_reverse.         Collec

### Community 16 - "Turret Run Loops"
Cohesion: 0.4
Nodes (5): GunnerMixin._gunner_find_upstream_tiles, GunnerMixin._run_gunner, LauncherMixin._run_launcher, SentinelMixin._sentinel_find_upstream_tiles, SentinelMixin._run_sentinel

### Community 17 - "Turret Specifications"
Cohesion: 0.5
Nodes (4): Turret Ammo Rules (accept only when empty), Breach Turret (splash, friendly fire), Gunner Turret, Sentinel Turret

### Community 18 - "Harvester Family"
Cohesion: 0.67
Nodes (3): AxConveyorMixin, HarvesterMixin, HarvesterAxMixin

### Community 19 - "Titanium Economy"
Cohesion: 1.0
Nodes (2): Passive Titanium Income (10 per 4 rounds), Titanium Resource

### Community 20 - "Player Initialization"
Cohesion: 1.0
Nodes (2): Player.__init__ state dictionary, botv18 Player Class (mixin composition)

### Community 21 - "Gunner/Sentinel Mixins"
Cohesion: 1.0
Nodes (2): GunnerMixin, SentinelMixin

### Community 22 - "constants.py Entry"
Cohesion: 1.0
Nodes (0): 

### Community 23 - "Quick Start Guide"
Cohesion: 1.0
Nodes (1): Quick Start Guide

### Community 24 - "Starting Resources"
Cohesion: 1.0
Nodes (1): STARTING_TITANIUM=500

### Community 25 - "GameError Exception"
Cohesion: 1.0
Nodes (1): GameError Exception

### Community 26 - "cambc run Command"
Cohesion: 1.0
Nodes (1): cambc run (local match)

### Community 27 - "cambc submit Command"
Cohesion: 1.0
Nodes (1): cambc submit

### Community 28 - "cambc watch Replay"
Cohesion: 1.0
Nodes (1): cambc watch (replay viewer)

### Community 29 - "cambc.toml Config"
Cohesion: 1.0
Nodes (1): cambc.toml Configuration

### Community 30 - "One Player Per Unit"
Cohesion: 1.0
Nodes (1): One Player Per Unit Concept

### Community 31 - "Installation Requirements"
Cohesion: 1.0
Nodes (1): Installation Requirements (Python 3.12/3.13)

### Community 32 - "CLI Module Overview"
Cohesion: 1.0
Nodes (1): What's Included (CLI, module, titan_runner)

### Community 33 - "Ladder & Elo"
Cohesion: 1.0
Nodes (1): Ladder and Elo Scheduling

### Community 34 - "Debugging Guide"
Cohesion: 1.0
Nodes (1): Debugging Guide (stdout replay, stderr live, indicators)

### Community 35 - "Submission Requirements"
Cohesion: 1.0
Nodes (1): Submission Requirements (zip size, no native ext.)

### Community 36 - "Armoured Conveyor"
Cohesion: 1.0
Nodes (1): Armoured Conveyor

### Community 37 - "Harvester Building"
Cohesion: 1.0
Nodes (1): Harvester

### Community 38 - "Barrier"
Cohesion: 1.0
Nodes (1): Barrier (blocks space)

### Community 39 - "Entity Reference Tables"
Cohesion: 1.0
Nodes (1): Entity Reference Tables

### Community 40 - "Spawn Thresholds"
Cohesion: 1.0
Nodes (1): Spawn Configuration Thresholds

### Community 41 - "Titanium Reserve Gate"
Cohesion: 1.0
Nodes (1): Titanium Reserve (RESERVE_ROUND_THRESHOLD)

### Community 42 - "Core Adjacent Goals Helper"
Cohesion: 1.0
Nodes (1): _get_core_adjacent_goals helper

### Community 43 - "dbg() Helper"
Cohesion: 1.0
Nodes (1): dbg() stderr helper

### Community 44 - "FlowMeasureMixin Class"
Cohesion: 1.0
Nodes (1): FlowMeasureMixin

### Community 45 - "NavigationMixin Class"
Cohesion: 1.0
Nodes (1): NavigationMixin

### Community 46 - "SharedBotMixin Class"
Cohesion: 1.0
Nodes (1): SharedBotMixin

### Community 47 - "AttackFollowerMixin Class"
Cohesion: 1.0
Nodes (1): AttackFollowerMixin

### Community 48 - "Ore Pair Finder"
Cohesion: 1.0
Nodes (1): AxConveyorMixin._axc_find_closest_ore_pair

### Community 49 - "CoreMixin Class"
Cohesion: 1.0
Nodes (1): CoreMixin

### Community 50 - "DefenderMixin Class"
Cohesion: 1.0
Nodes (1): DefenderMixin

### Community 51 - "FoundryBuilderMixin Class"
Cohesion: 1.0
Nodes (1): FoundryBuilderMixin

### Community 52 - "MarkerGuardMixin Class"
Cohesion: 1.0
Nodes (1): MarkerGuardMixin

### Community 53 - "LauncherMixin Class"
Cohesion: 1.0
Nodes (1): LauncherMixin

### Community 54 - "ScoutMixin Class"
Cohesion: 1.0
Nodes (1): ScoutMixin

## Knowledge Gaps
- **286 isolated node(s):** `Pick the bulletin tile — far diagonal backside of core (away from enemy).      B`, `Mixin for reading/updating the bulletin-board marker.      State used:         s`, `Read the bulletin-board marker to learn role and symmetry.         Encoding: (sy`, `Re-read bulletin to pick up symmetry updates from scouts.`, `If we know symmetry and the bulletin marker doesn't, rewrite it with symmetry bi` (+281 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **Thin community `Titanium Economy`** (2 nodes): `Passive Titanium Income (10 per 4 rounds)`, `Titanium Resource`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Player Initialization`** (2 nodes): `Player.__init__ state dictionary`, `botv18 Player Class (mixin composition)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Gunner/Sentinel Mixins`** (2 nodes): `GunnerMixin`, `SentinelMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `constants.py Entry`** (1 nodes): `constants.py`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Quick Start Guide`** (1 nodes): `Quick Start Guide`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Starting Resources`** (1 nodes): `STARTING_TITANIUM=500`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `GameError Exception`** (1 nodes): `GameError Exception`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `cambc run Command`** (1 nodes): `cambc run (local match)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `cambc submit Command`** (1 nodes): `cambc submit`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `cambc watch Replay`** (1 nodes): `cambc watch (replay viewer)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `cambc.toml Config`** (1 nodes): `cambc.toml Configuration`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `One Player Per Unit`** (1 nodes): `One Player Per Unit Concept`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Installation Requirements`** (1 nodes): `Installation Requirements (Python 3.12/3.13)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `CLI Module Overview`** (1 nodes): `What's Included (CLI, module, titan_runner)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Ladder & Elo`** (1 nodes): `Ladder and Elo Scheduling`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Debugging Guide`** (1 nodes): `Debugging Guide (stdout replay, stderr live, indicators)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Submission Requirements`** (1 nodes): `Submission Requirements (zip size, no native ext.)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Armoured Conveyor`** (1 nodes): `Armoured Conveyor`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Harvester Building`** (1 nodes): `Harvester`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Barrier`** (1 nodes): `Barrier (blocks space)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Entity Reference Tables`** (1 nodes): `Entity Reference Tables`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Spawn Thresholds`** (1 nodes): `Spawn Configuration Thresholds`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Titanium Reserve Gate`** (1 nodes): `Titanium Reserve (RESERVE_ROUND_THRESHOLD)`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Core Adjacent Goals Helper`** (1 nodes): `_get_core_adjacent_goals helper`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `dbg() Helper`** (1 nodes): `dbg() stderr helper`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `FlowMeasureMixin Class`** (1 nodes): `FlowMeasureMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `NavigationMixin Class`** (1 nodes): `NavigationMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `SharedBotMixin Class`** (1 nodes): `SharedBotMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `AttackFollowerMixin Class`** (1 nodes): `AttackFollowerMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Ore Pair Finder`** (1 nodes): `AxConveyorMixin._axc_find_closest_ore_pair`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `CoreMixin Class`** (1 nodes): `CoreMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `DefenderMixin Class`** (1 nodes): `DefenderMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `FoundryBuilderMixin Class`** (1 nodes): `FoundryBuilderMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `MarkerGuardMixin Class`** (1 nodes): `MarkerGuardMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `LauncherMixin Class`** (1 nodes): `LauncherMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `ScoutMixin Class`** (1 nodes): `ScoutMixin`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Player` connect `Player Dispatch & Mixin Composition` to `Pathfinding & Harvester/Foundry`, `Attack Follower (Ambush/Support)`, `Axionite Conveyor Builder`, `Attacker & Outer Attacker`, `Offensive Defense`, `Random Attack`, `Conveyor Attack & Guardian`, `Ore Blocker`, `Axionite Harvester Goals`, `Core Spawn Logic`, `Scout & Symmetry Detection`, `Navigation & A* Harness`, `Flow Measurement`?**
  _High betweenness centrality (0.218) - this node is a cross-community bridge._
- **Why does `One-time bot setup: find our core, compute initial exploration direction,` connect `Player Dispatch & Mixin Composition` to `Pathfinding & Harvester/Foundry`, `Attack Follower (Ambush/Support)`, `Axionite Conveyor Builder`, `Attacker & Outer Attacker`, `Offensive Defense`, `Random Attack`, `Conveyor Attack & Guardian`, `Ore Blocker`, `Axionite Harvester Goals`, `Core Spawn Logic`, `Scout & Symmetry Detection`, `Navigation & A* Harness`, `Flow Measurement`?**
  _High betweenness centrality (0.139) - this node is a cross-community bridge._
- **Why does `_get_enemy_core_adjacent_goals()` connect `Conveyor Attack & Guardian` to `Pathfinding & Harvester/Foundry`, `Shared Bot Infrastructure`?**
  _High betweenness centrality (0.075) - this node is a cross-community bridge._
- **Are the 23 inferred relationships involving `Player` (e.g. with `BulletinMixin` and `LocalMapMixin`) actually correct?**
  _`Player` has 23 INFERRED edges - model-reasoned connections that need verification._
- **Are the 23 inferred relationships involving `One-time bot setup: find our core, compute initial exploration direction,` (e.g. with `BulletinMixin` and `LocalMapMixin`) actually correct?**
  _`One-time bot setup: find our core, compute initial exploration direction,` has 23 INFERRED edges - model-reasoned connections that need verification._
- **Are the 2 inferred relationships involving `OreBlockerMixin` (e.g. with `Player` and `One-time bot setup: find our core, compute initial exploration direction,`) actually correct?**
  _`OreBlockerMixin` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Are the 2 inferred relationships involving `AttackFollowerMixin` (e.g. with `Player` and `One-time bot setup: find our core, compute initial exploration direction,`) actually correct?**
  _`AttackFollowerMixin` has 2 INFERRED edges - model-reasoned connections that need verification._