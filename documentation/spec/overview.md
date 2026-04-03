# Game Overview

> Objective, map, units, buildings, and win conditions for Cambridge Battlecode.

## Background

The setting is 2076 on Titan, Saturn's moon, where corporations have deployed autonomous robot fleets to extract **axionite**, a room-temperature superconductor. Humans cannot operate there due to extreme conditions (-179°C temperature, hostile atmosphere, 76-minute communication delay), so all operations are carried out by robots.

## Objective

Collect resources and destroy the enemy's core by locating ore deposits, constructing harvesters, establishing conveyor networks, and expanding territory.

## Win Conditions

If both cores survive 2000 rounds, winners are determined by sequential tiebreakers:

1. Refined axionite delivered to core
2. Titanium delivered to core
3. Harvesters currently alive
4. Axionite currently stored
5. Titanium currently stored
6. Random coinflip

Note: Axionite converted by the core is reclassified from collected axionite to collected titanium.

## Map Details

Maps are rectangular grids (20x20 to 50x50 cells) with guaranteed symmetry through reflection or rotation. The top-left corner is coordinate (0, 0).

Four cell types exist:
- **Empty**: buildable terrain
- **Walls**: impassable, non-buildable obstacles
- **Titanium ore**: harvesters extract titanium here
- **Axionite ore**: harvesters extract raw axionite here

## Units Overview

Units execute independent code instances and act in spawn order each round. Teams may have maximum 50 living units total (49 additional units plus the core).

### Vision and action radii by unit type

| Unit | Vision r² | Action r² |
|------|-----------|-----------|
| Core | 36 | 8 (from centre) |
| Builder bot | 20 | 2 |
| Gunner | 13 | 2 |
| Sentinel | 32 | 2 |
| Breach | 13 | 2 |
| Launcher | 26 | 2 |

All units except the core have sqrt(2) action radius. The core's sqrt(8) action radius is measured from its center.

## Cooldowns and Actions

Units track action and move cooldowns (non-negative integers decreasing by 1 per round). Actions and movement require cooldown == 0. The move cooldown applies only to builder bots.

Units may place one marker per round within action radius (separate from action cooldown) and cannot overwrite enemy markers. All units can self-destruct; only builder bots deal no damage when self-destructing.

## Buildings and IDs

Buildings are immovable entities. Cores and turrets function as both units and buildings. All entities possess unique integer IDs accessed through getter functions like `c.get_hp(id)`.

Resource stacks also have unique IDs, queryable with `c.get_stored_resource_id(id)` in conveyors, splitters, armoured conveyors, bridges, or foundries.

## Computational Constraints

Each unit receives 2ms CPU time per round. Exceeding this interrupts execution (no resumption). An extra 5% time buffer absorbs variance. Bots have 1GB memory limits and access only Python standard library modules — no external packages.

The local runner does not enforce time limits; use `cambc test-run` for hardware-accurate testing.

## Debugging Tools

- `print()` captures stdout to replays for visualizer inspection
- stderr prints in real-time during local runs
- `c.draw_indicator_line()` and `c.draw_indicator_dot()` create debug overlays saved to replays
