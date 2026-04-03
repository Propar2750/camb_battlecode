# BotClaude Strategy

## Philosophy

The game rewards **economic efficiency over brute force**. Every entity built increases cost scaling, so each placement must generate more value than it costs in scaling pressure. The bot that gets more resources to its core per scaling-point invested wins. Combat exists to deny the enemy economy or close out games — not as an end in itself.

---

## Phase 1: Opening (Rounds 1–50)

**Goal:** Claim the nearest ore deposits and establish first income streams.

### Core behavior
- Spawn exactly **4 builder bots** in sequence, one per cardinal direction (N, S, E, W). Stagger spawns — one per round.
- After 4 spawns, pause spawning. Evaluate economy before committing more (each builder is +20% scaling = expensive).
- The core should **not convert axionite** early. Hoard refined axionite — it's the #1 tiebreaker.

### Builder roles on spawn
Assign roles based on spawn order and direction:
- **Builders 1–2: Economists** — tasked with finding the closest ore (titanium first), building harvesters, and laying conveyor chains back to core.
- **Builders 3–4: Scouts** — tasked with exploring toward the map edge and enemy half. Their primary job is intelligence (via markers), secondary job is economy if they find uncontested ore.

### Economist behavior
1. Move outward from core in assigned cardinal direction.
2. Scan vision for ore tiles using `get_tile_env()` on `get_nearby_tiles()`.
3. When ore is found:
   - Build harvester on the ore tile.
   - Pathfind back toward core (BFS/A* using only cardinal directions — conveyors are cardinal only).
   - Lay a conveyor chain pointing toward core along the path. Each conveyor costs only 3 Ti / +1% scaling — very cheap.
   - The chain must terminate adjacent to the core so resources enter the global pool.
4. After completing a chain, look for the next nearest ore deposit.

### Scout behavior
1. Move outward toward map edges and enemy territory.
2. Place markers encoding discovered information (ore locations, enemy building positions, wall layout).
3. If uncontested ore is found far from core, mark it for later but don't build — the chain would be too long and expensive early.
4. If enemy builders are encountered, note their direction of travel via markers.

### Key opening math
- Start: 500 Ti
- 4 builders at scale 1.0, 1.2, 1.4, 1.6 = 30 + 36 + 42 + 48 = **156 Ti** spent on builders
- Remaining: ~344 Ti for infrastructure
- First harvester (scale ~1.8): floor(1.8 * 20) = 36 Ti
- Conveyor chain of 5 tiles (scale ~1.85–2.1): ~15–20 Ti total
- Passive income: 10 Ti every 4 rounds = 125 Ti over first 50 rounds
- First harvester output: 10 Ti every 4 rounds starting from build round

**Target by round 50:** 2–3 harvesters online with conveyor chains to core, scouts have mapped 40%+ of the map.

---

## Phase 2: Mid-game Economy (Rounds 50–400)

**Goal:** Maximize resource throughput while keeping scaling manageable.

### Harvester saturation
- Target **4–6 titanium harvesters** connected to core. Each one is only +5% scaling.
- Prioritize titanium ore close to core (shorter chain = fewer conveyors = less scaling).
- For distant ore: consider if a bridge (20 Ti, +10% scaling) saves more in conveyor scaling than it costs. Rule of thumb: bridge is worth it if it replaces 10+ conveyors.

### Axionite pipeline (conditional)
Axionite foundries cost +100% scaling — this is the single most expensive decision in the game. Only build a foundry if:
1. There is axionite ore accessible within reasonable distance
2. You plan to use refined axionite for breach turrets, armoured conveyors, or sentinel stun ammo
3. OR you are behind and need axionite delivery as tiebreaker #1

If building a foundry:
- Place it between a titanium conveyor line and an axionite harvester
- It needs one stack of titanium AND one stack of raw axionite to produce one stack of refined axionite
- Route its output toward core (for tiebreaker stats) or toward turrets (for combat)

### Scaling budget management
Track `get_scale_percent()` carefully. Budget targets:
- By round 100: stay under 200% (1 extra builder, 2–3 harvesters, ~10 conveyors, roads)
- By round 200: stay under 300%
- Anything over 400% means your builders cost 120+ Ti each — spawning new ones becomes prohibitive

### Adaptive spawning
- Spawn additional builders only when there is concrete work for them (new ore found, turrets to build, repairs needed).
- Never exceed **6–8 builders alive** simultaneously unless executing an all-in attack. Each idle builder is wasted scaling.
- Self-destruct builders that have no more work — this **removes their 20% scaling contribution**.

---

## Phase 3: Defense Setup (Rounds 200–600)

**Goal:** Protect economy from enemy aggression, establish map control.

### Turret placement principles
1. **Gunners** (10 Ti, +10%) are the cost-efficient default. Place facing likely enemy approach directions.
2. Place gunners behind conveyors/buildings that you already have — they act as natural shields (buildings block LOS and are targetable, so the gunner is protected).
3. Feed gunners via a titanium conveyor branch off your main supply line. Gunners consume 2 ammo per shot and only reload when empty — throughput matters.

### Defensive layout
```
           [Gunner facing North]
                  |
    [Barrier] [Conveyor→] [Barrier]
                  |
            [Core 3x3]
```
- Place **barriers** (3 Ti, +1%, 30 HP) in chokepoints. They block enemy builders and take many rounds to destroy.
- Use barriers to funnel enemy approach into gunner firing lanes.
- Place **1–2 gunners** per expected approach direction initially.

### Sentinel vs Gunner decision
| Situation | Use |
|-----------|-----|
| Chokepoint defense | Gunner (cheap, fast reload) |
| Long-range area denial | Sentinel (r² = 32, 3-wide band) |
| Anti-builder (if you have refined axionite) | Sentinel with Ax ammo (stun +5 cooldown) |
| General defense on a budget | Gunner |

### When to build breach turrets
Only if you have a working axionite pipeline. Breach is devastating (40 + 20 splash) but requires 5 refined axionite per shot and costs (15 Ti + 10 Ax) to build. Use defensively at chokepoints where enemies must cluster, but beware friendly fire on splash tiles.

---

## Phase 4: Aggression (Rounds 400–1200)

**Goal:** Destroy enemy economy or threaten their core.

### Launcher rush strategy
Launchers are the key aggression tool. They throw builder bots up to distance² = 26 (about 5 tiles) onto any passable tile. This bypasses walls and enemy barriers.

**Attack composition:**
1. Build a launcher near the enemy side of the map (requires a forward builder)
2. Spawn dedicated "assault builders" — their job is to be thrown, then:
   - Destroy enemy conveyors/harvesters (use `c.destroy()` on allied buildings is free, but attacking enemy buildings costs 2 Ti for 2 damage via `c.fire()`)
   - Build roads behind enemy lines for more assault builders to walk on
   - Place markers reporting enemy core position

**Assault builder priorities once launched:**
1. If on enemy conveyor → attack it (disrupts their economy)
2. If near enemy harvester → attack it
3. If near enemy core → attack it (2 damage per round for 2 Ti — core has 500 HP so this alone is slow, but multiple builders compound)
4. Build roads to let other builders advance

### Core siege math
- Builder attack: 2 damage for 2 Ti per round
- Core HP: 500
- One builder alone: 250 rounds to kill core, 500 Ti in ammo — not viable alone
- **5 builders attacking core: 50 rounds, 500 Ti total** — viable mid/late game
- Pair with gunners/sentinels pointed at core area to add 10–18 damage per shot

### Alternative: Gunner forward base
1. Scout reveals enemy core direction
2. Build a conveyor line + road forward toward enemy half
3. Place gunners every few tiles along approach, facing enemy core direction
4. Walk builders forward to heal gunners as enemy tries to destroy them
5. Slow but methodical push that's hard to counter without turrets of their own

---

## Phase 5: Late Game & Tiebreaker Optimization (Rounds 1200–2000)

**Goal:** Secure win via core kill or tiebreaker advantage.

### Tiebreaker priority
1. **Refined axionite delivered to core** — most important. If you have a foundry, route all refined axionite to core late game. Do NOT convert it (conversion reclassifies it as titanium, hurting tiebreaker #1).
2. **Titanium delivered to core** — keep harvester chains running and don't overspend.
3. **Harvesters alive** — don't destroy your own harvesters; protect them.
4. **Axionite stored** — keep pool high by not spending.
5. **Titanium stored** — stop building and hoard.

### Late game conversion decision
- `c.convert(amount)` gives 4 Ti per 1 Ax — great exchange rate
- BUT it moves collected stat from Ax to Ti — **hurts tiebreaker #1, helps tiebreaker #2**
- Only convert if you're already winning on axionite delivery AND need titanium for an attack push

### Cleanup actions (rounds 1800+)
- Self-destruct idle builders (reduces scaling, no damage)
- Stop building anything — hoard resources
- If you're ahead on tiebreakers, play passive and protect what you have
- If you're behind, go all-in on core attack — it's now or never

---

## Marker Communication Protocol

Markers store a u32 (0 to 4,294,967,295). Use bit-packing to encode structured messages.

### Encoding scheme (32 bits)

```
[Type: 4 bits][Data: 28 bits]

Type values:
  0x0 = Empty / no info
  0x1 = Ore location      | Data: [resource_type: 2][x: 13][y: 13]
  0x2 = Enemy building     | Data: [entity_type: 4][x: 13][y: 11]
  0x3 = Enemy core sighted | Data: [x: 14][y: 14]
  0x4 = Territory claim    | Data: [builder_id: 28] (I'm working here)
  0x5 = Danger zone        | Data: [threat_level: 4][x: 12][y: 12]
  0x6 = Need help          | Data: [request_type: 4][x: 12][y: 12]
  0x7 = Conveyor waypoint  | Data: [direction: 4][chain_id: 12][seq: 12]
```

### Reading markers efficiently
- Each round, scan `get_nearby_buildings()` and filter for `EntityType.MARKER`
- Read marker values and update local state
- This costs CPU time — keep marker reads within vision radius only
- Budget: ~50 marker reads per round is safe within 2ms

### Marker placement rules
- Place markers on tiles adjacent to roads/conveyors for visibility
- Overwrite stale markers when information changes (enemy moved, ore claimed)
- Enemy can build over your markers — place them behind your own lines for persistence

---

## Pathfinding

### BFS for conveyor routing
Conveyors only point in **cardinal directions** (N/S/E/W). Use BFS from harvester to core with only cardinal moves. The path gives the conveyor chain direction sequence.

```
Algorithm:
1. BFS from harvester position toward core position
2. Each step: try N, S, E, W only
3. Avoid walls, existing buildings (unless you plan to destroy them)
4. Record the path as a list of positions
5. For each position in path, place a conveyor pointing toward the next position
6. Conveyors at turns need correct cardinal direction facing
```

### A* for builder movement
Builders can move in 8 directions (diagonals included). Use A* with:
- Movement cost: 1 per step
- Heuristic: Chebyshev distance (max of dx, dy) since diagonal moves are allowed
- Passable tiles: conveyors, roads, allied core
- **Important:** Builder must build a road/conveyor before moving onto empty tile

This means pathfinding should consider both existing walkable tiles AND tiles where you can afford to build roads.

### Map memory
Each builder maintains a local map in `self.known_tiles: dict[tuple, Environment]`. Updated each round from `get_nearby_tiles()` + `get_tile_env()`. This persists across rounds per-unit.

For sharing between units, encode key discoveries in markers.

---

## Unit Budget Plan

Target composition at key points:

| Round | Builders | Harvesters | Conveyors | Turrets | Scale |
|-------|----------|------------|-----------|---------|-------|
| 50    | 4        | 2          | 8–10      | 0       | ~190% |
| 150   | 5        | 4          | 15–20     | 2       | ~270% |
| 400   | 6        | 5          | 20–25     | 4       | ~350% |
| 800   | 8        | 6          | 25–30     | 6       | ~420% |
| 1200  | 6 (self-destruct idle) | 6 | 25–30 | 6–8 | ~380% |

These are rough targets — adapt based on map size and enemy behavior.

---

## Counter-Strategies

### vs. Early rush (enemy builders attacking by round 100)
- Build barriers around core immediately (3 Ti, 30 HP — takes 15 enemy attacks to destroy)
- Place 1–2 gunners on the approach side
- Prioritize defense over economy temporarily
- Their builders cost 20% scaling each and deal only 2 damage/round — rushing is inefficient if you can stall

### vs. Turtle (enemy stacks defense, plays for tiebreaker)
- You must out-collect them. Focus on claiming more harvesters across the map
- If they don't expand, you can take the majority of ore deposits
- Build a foundry to win tiebreaker #1 (axionite delivered)
- Launch builders over their barriers with launchers

### vs. Launcher aggression
- Barriers cannot be jumped over (builder must land on passable tile)
- Make sure tiles around your core are **not** passable — don't build roads adjacent to core unnecessarily
- Place gunners facing outward — launched builders are fragile (30 HP, gunner does 10 damage)
- Keep a healer builder near core to repair

### vs. Gunner wall push
- Sentinels outrange gunners (r²=32 vs r²=13)
- If you see a gunner push, build sentinels behind your own lines
- Builder bot destroy can remove your own conveyors that are feeding enemy gunners (remember: resources can flow to enemy buildings)

---

## Critical Rules to Never Forget

1. **Raw axionite to core = destroyed.** Always refine first.
2. **Resources can flow to enemy buildings.** Never build conveyors pointing toward enemy territory.
3. **Breach has friendly fire.** Never place friendly buildings/bots adjacent to breach turret's target zone.
4. **Destroyed entities remove their scaling.** Self-destructing idle builders is free economy.
5. **Markers are the ONLY communication.** No shared Python state between units.
6. **2ms CPU limit on server.** Test with `cambc test-run` before submitting. Local has no limit.
7. **Only stdlib imports.** No numpy, no external packages.
8. **Maps are symmetric.** If you know your core position and map dimensions, you know the enemy core's approximate position.
9. **Gunner rotate costs 10 Ti.** Don't rotate gunners frequently — place them facing the right direction initially.
10. **50 unit cap includes core.** That's 49 builders + turrets + core. Budget carefully.
