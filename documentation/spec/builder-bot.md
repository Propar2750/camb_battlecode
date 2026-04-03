# Builder Bot

> The only mobile unit — responsible for constructing all buildings.

Builder bots serve as the game's sole mobile unit type. They construct buildings, restore health to allied entities on chosen tiles, and can attack buildings they're standing on.

## Properties

| Property             | Value |
| -------------------- | ----- |
| HP                   | 30    |
| Base cost            | 30 Ti |
| Scaling contribution | 20%   |
| Vision radius²       | 20    |
| Action radius²       | 2     |

## Movement

Builder bots move to adjacent tiles (including diagonals) when their move cooldown reaches 0, with movement increasing cooldown by 1.

**Walkable tiles include:**
- Conveyors (any variant, direction, or team)
- Roads (either team)
- The allied core

The conveyor direction and resource presence don't affect walkability.

```python
direction = c.get_position().direction_to(target)
if c.can_move(direction):
    c.move(direction)
```

## Actions

When action cooldown is 0, builder bots can:

### Build
Construct buildings or turrets on unoccupied tiles within action radius. Only walkable buildings can be built on tiles with builder bots.

### Heal
Spend 1 Ti to heal 4 HP to all friendly entities on a tile within action radius. The action fails if nothing would gain HP.

```python
if c.can_heal(target_pos):
    c.heal(target_pos)
```

### Attack
Spend 2 Ti to deal 2 damage to the building on the tile the builder bot is standing on.

```python
my_pos = c.get_position()
if c.can_fire(my_pos):
    c.fire(my_pos)
```

### Destroy
Destroy any allied building within action radius without action cooldown cost or quantity limits.

```python
if c.can_destroy(building_pos):
    c.destroy(building_pos)
```

## Self-destruct

Builder bots can self-destruct at any time without dealing damage.

```python
c.self_destruct()
```

## Markers

Builder bots (like all units) can place one marker per round within action radius, separate from the action cooldown.
