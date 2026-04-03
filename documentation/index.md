# Cambridge Battlecode

Documentation for the Cambridge Battlecode programming competition.

Cambridge Battlecode is a programming competition where you write Python bots that compete in a turn-based strategy game. Your bots control autonomous mining fleets on Titan — harvesting resources, building infrastructure, and destroying the enemy core.

For competition details, dates, prizes, and eligibility, visit the [main website](https://battlecode.cam).

## Quick start

```bash
pip install cambc
cambc starter
cambc run starter starter --watch
```

## Documentation

### Getting Started
- [Installation](getting-started/installation.md) — Install the CLI and run your first local match.
- [Your First Bot](getting-started/first-bot.md) — Learn the basics: spawning builder bots, placing conveyors, and harvesting resources.
- [Running Matches](getting-started/running-matches.md) — Run local matches with the CLI and view replays in the visualiser.
- [How Matches Work](getting-started/matches.md) — How ladder matches, Elo ratings, and the 5-game format work.
- [Submitting](getting-started/submitting.md) — Upload your bot to the platform to compete on the ladder.
- [CLI Reference](getting-started/cli.md) — Every command available in the cambc CLI.

### Game Specification
- [Game Overview](spec/overview.md) — Objective, map, units, buildings, and win conditions.
- [Builder Bot](spec/builder-bot.md) — The only mobile unit — responsible for constructing all buildings.
- [Conveyors](spec/conveyors.md) — Transport resources across the map.
- [Core](spec/core.md) — Your central building — if it's destroyed, you lose.
- [Harvester & Foundry](spec/harvester-and-foundry.md) — Resource production — mining ore and refining axionite.
- [Road, Barrier & Marker](spec/other-buildings.md) — Utility buildings — walkable paths, defensive walls, and inter-unit communication.
- [Resources](spec/resources.md) — Titanium, axionite, and the cost scaling formula.
- [Turrets](spec/turrets.md) — Defensive and offensive combat units.
- [Reference Tables](spec/reference.md) — Quick-reference stat tables for all entities.

### API Reference
- [Controller](api/controller.md) — Complete reference for all Controller methods available to your bot.
- [Types & Enums](api/types.md) — All game types available from `from cambc import *`.
- [Game Constants](api/constants.md) — All numeric constants available via GameConstants.
