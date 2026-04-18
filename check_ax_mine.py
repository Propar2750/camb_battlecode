#!/usr/bin/env python3
"""Run botv18 across all maps; report maps where axionite was never mined.

Each worker writes AX_MINE_LOG env var to a per-map path. The bot appends
'[AX MINE SUCCESS]' lines to that file every time it successfully builds a
harvester on axionite ore."""

import os
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import cambc
from cambc.cambc_engine import run_game

ENGINE_ROOT = str(Path(cambc.__file__).parent.resolve())


def run_one(map_path, player_a, player_b, replay_path, log_path):
    os.environ["AX_MINE_LOG"] = log_path
    map_name = os.path.basename(map_path)
    # Silence engine stdout.
    old_stdout = os.dup(1)
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    winner = None
    try:
        try:
            result = run_game(player_a, player_b, ENGINE_ROOT, map_path,
                              replay=replay_path, seed=1, turn_timeout_ms=0)
            winner = result.get("winner")
        except Exception as e:
            winner = f"ERR:{e}"
        finally:
            os.dup2(old_stdout, 1)
            os.close(devnull)
            os.close(old_stdout)
    finally:
        pass
    count = 0
    if os.path.exists(log_path):
        with open(log_path, "r", errors="replace") as f:
            count = sum(1 for ln in f if "AX MINE SUCCESS" in ln)
        try:
            os.unlink(log_path)
        except OSError:
            pass
    return (map_name, count, winner)


def main():
    root = Path(__file__).parent.resolve()
    # botv18 is B; downloadedbotv15 is A. Only B logs ax mines.
    player_a = str((root / "bots/downloadedbotv15/main.py").resolve())
    player_b = str((root / "bots/botv18/main.py").resolve())
    maps = sorted((root / "maps").glob("*.map26"))
    tmp = tempfile.mkdtemp(prefix="cambc_ax_")
    log_dir = tempfile.mkdtemp(prefix="ax_log_")
    print(f"Running {len(maps)} maps (botv18=B vs downloadedbotv15=A)...", file=sys.stderr)

    results = {}
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = {}
        for m in maps:
            replay = str(Path(tmp) / f"{m.stem}.replay26")
            log_path = str(Path(log_dir) / f"{m.stem}.log")
            futs[ex.submit(run_one, str(m.resolve()), player_a, player_b, replay, log_path)] = m.name
        done = 0
        for fut in as_completed(futs):
            done += 1
            name, count, winner = fut.result()
            results[name] = (count, winner)
            status = "OK" if count > 0 else "FAIL"
            print(f"[{done}/{len(maps)}] {name}: mines={count} winner={winner} {status}",
                  file=sys.stderr)

    print()
    print("=" * 60)
    print("MAPS WHERE botv18 NEVER MINED AXIONITE SUCCESSFULLY:")
    print("=" * 60)
    failing = [n for n, (c, _) in sorted(results.items()) if c == 0]
    ok = [(n, c) for n, (c, _) in sorted(results.items()) if c > 0]
    for n in failing:
        _, winner = results[n]
        print(f"  {n}  (winner={winner})")
    print()
    print(f"Failing: {len(failing)}/{len(results)}   Succeeding: {len(ok)}/{len(results)}")
    print()
    print("Maps where ax mining succeeded (count):")
    for n, c in ok:
        print(f"  {n}: {c}")


if __name__ == "__main__":
    main()
