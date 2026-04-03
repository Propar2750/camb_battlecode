# CLI Reference

> Every command available in the cambc CLI.

The `cambc` CLI is the primary tool for local development, testing, and platform interaction. Install via `pip install cambc`.

## Project Setup Commands

### cambc starter

Scaffolds a new Cambridge Battlecode project with this structure:
- `cambc.toml` (project configuration)
- `.gitignore` (excludes replays, caches, virtual environments)
- `bots/starter/main.py` (optional starter bot)
- `maps/` (optional custom maps)

The starter bot demonstrates core mechanics: core spawns builders, builders explore via road-laying, and construct harvesters upon discovering ore.

### cambc.toml Configuration

Default configuration file with these fields:
- `bots_dir = "bots"` — bot location directory
- `maps_dir = "maps"` — custom maps directory
- `replay = "replay.replay26"` — default replay output path
- `seed = 1` — default map seed

Bot paths resolve by checking the raw path first, then `bots_dir`.

## Local Development Commands

### cambc run

Executes a local match between two bots without time enforcement.

**Syntax:** `cambc run <bot_a> <bot_b> [map]`

**Arguments:**
- `bot_a` — First bot (directory with `main.py`, single `.py` file, or `bots_dir` name)
- `bot_b` — Second bot (same format as `bot_a`)
- `map` — Optional `.map26` file (defaults to first map in `maps_dir`)

**Options:**
- `--replay PATH` — Custom replay output path
- `--seed N` — Map seed override
- `--watch` — Auto-open visualizer after match completion

**Examples:**
```bash
cambc run starter starter
cambc run my_bot opponent --seed 42
cambc run my_bot opponent maps/custom.map26
cambc run --watch my_bot opponent
cambc run my_bot opponent --replay out.replay26
```

Output includes winner, win condition, turn count, and resource breakdown (titanium, axionite, units, buildings) per team.

### cambc watch

Views replays in the browser-based visualizer.

**Local replay syntax:** `cambc watch [replay_file]`
Serves visualizer on localhost; press `Ctrl+C` to stop.

**Platform match syntax:** `cambc watch --match <match_id> [--game <n>]`
Opens platform visualizer for specific match or game within match.

**Examples:**
```bash
cambc watch replay.replay26
cambc watch --match abc123
cambc watch --match abc123 --game 3
```

### cambc map-editor

Opens map editor for creating `.map26` files.

**Syntax:**
```bash
cambc map-editor              # local editor
cambc map-editor --platform   # platform editor
```

## Platform Commands

All platform commands require authentication via `cambc login`.

### cambc login

Authenticates with game.battlecode.cam via OAuth, storing session locally. Session persists until expiration or manual logout.

### cambc logout

Clears stored credentials.

### cambc submit

Uploads bots to the ladder.

**Syntax:** `cambc submit <path>`

Accepts directories (auto-zipped), single `.py` files, or `.zip` archives.

**Examples:**
```bash
cambc submit ./my_bot/
cambc submit my_bot.py
cambc submit my_bot.zip
```

### cambc status

Displays current team, rating, rank, and membership details including username, team name, category, Elo rating, matches played, and team members with roles.

### cambc test-run

Uploads two local bots and runs a remote match with full time limit enforcement on AWS Graviton3 hardware.

**Syntax:** `cambc test-run <bot_a> <bot_b> [map]`

Enforces 2ms CPU time limit per round.

**Examples:**
```bash
cambc test-run my_bot opponent
cambc test-run my_bot opponent maps/custom.map26
```

### cambc unrated

Challenges another team to an unrated match using latest submissions.

**Syntax:** `cambc unrated <opponent_team_id> [--match <source_match_id>]`

The `--match` option uses the opponent's submission version from a specific past match.

**Rate limiting:** Maximum 10 test/unrated matches per 5 minutes, plus 5-minute cooldown per matchup.

### cambc matches

Views recent match history.

**Syntax:** `cambc matches [options]`

**Options:**
- `--type {ladder|unrated}` — Filter by match type
- `--team NAME` — Filter by team name (substring matching)
- `--limit N` — Number of matches (default 20, maximum 100)
- `--cursor CURSOR` — Pagination cursor from previous results

### cambc match

Displays specific match details including per-game results.

**Syntax:** `cambc match <match_id>`

Shows match status, teams, score, rating delta, timestamps, and individual game table with map, winner, win condition, and turns.

### cambc test-matches

Views remote test run history.

**Syntax:** `cambc test-matches [--limit N]`

### cambc teams

Searches for teams or retrieves team information.

**Syntax:**
```bash
cambc teams search <query>    # name-based search
cambc teams info <team_id>    # retrieve team details
```
