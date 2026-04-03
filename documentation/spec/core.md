# Core

> Your central building — if it's destroyed, you lose.

Each team starts with one core. If your core is destroyed, you lose the game.

## Properties

| Property        | Value                  |
| --------------- | ---------------------- |
| HP              | 500                    |
| Footprint       | 3x3 tiles              |
| Vision radius²  | 36                     |
| Action radius²  | 8 (measured from centre) |

## Spawning

The core can spawn one builder bot per round on any of the 9 tiles it occupies. Spawning costs one action cooldown.

Each team can have at most **50 living units total** (including the core), meaning you can have at most 49 additional living units.

```python
if c.can_spawn(spawn_pos):
    c.spawn_builder(spawn_pos)
```

Use `c.get_unit_count()` and `GameConstants.MAX_TEAM_UNITS` to check how close you are to the cap. `c.can_spawn()` already accounts for it.

## Resource collection

Resources reach your team's global pool when conveyors deliver them to the core.

> **Warning:** Raw axionite delivered to the core is destroyed. You must refine it in a foundry first to preserve it as refined axionite.

## Conversion

The core can convert refined axionite from the global resource pool into titanium:

**1 Axionite → 4 Titanium**

```python
c.convert(amount)
```

Converted axionite is removed from the Ax collected stat and added to the Ti collected stat. This matters for the tiebreaker sequence.
