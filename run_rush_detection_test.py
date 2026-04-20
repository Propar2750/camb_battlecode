#!/usr/bin/env python3
"""Run botv18 (rush attacker) on every map and report detection round.

For each map, runs a match vs bots/starter. The rush attacker writes its
"enemy core detected" info to the path in env var RU_DETECT_LOG (CSV:
`round,sym,enemy_x,enemy_y`). This script sets a unique log path per
match, then reads it.

Usage:
    python run_rush_detection_test.py [-j N] [--maps-dir maps]
"""

import argparse
import os
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import cambc
from cambc.cambc_engine import run_game

ENGINE_ROOT = str(Path(cambc.__file__).parent.resolve())

_SYM_NAME = {1: "rotation", 2: "vertical", 3: "horizontal"}


def run_single_match(map_path, player_a, player_b, seed, tle_ms, replay_path, detect_log):
    """Run one match. RU writes detection to detect_log. Returns (map_name, info)."""
    map_name = os.path.basename(map_path)
    # Clean any stale detection log.
    try:
        if os.path.exists(detect_log):
            os.unlink(detect_log)
    except OSError:
        pass
    os.environ["RU_DETECT_LOG"] = detect_log

    try:
        # Suppress engine stdout/stderr noise.
        old_stdout_fd = os.dup(1)
        old_stderr_fd = os.dup(2)
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull_fd, 1)
        os.dup2(devnull_fd, 2)
        try:
            result = run_game(
                player_a, player_b, ENGINE_ROOT, map_path,
                replay=replay_path, seed=seed, turn_timeout_ms=tle_ms,
            )
        finally:
            os.dup2(old_stdout_fd, 1)
            os.dup2(old_stderr_fd, 2)
            os.close(devnull_fd)
            os.close(old_stdout_fd)
            os.close(old_stderr_fd)

        detect = None
        if os.path.exists(detect_log):
            with open(detect_log, "r", encoding="utf-8") as fh:
                line = fh.read().strip()
            if line:
                parts = line.split(",")
                if len(parts) >= 4:
                    detect = {
                        "round": int(parts[0]),
                        "sym": int(parts[1]),
                        "enemy_core": f"{parts[2]},{parts[3]}",
                    }

        return (map_name, {
            "detect": detect,
            "turns": result.get("turns"),
            "winner": result.get("winner"),
        })
    except Exception as e:
        return (map_name, {"error": f"{type(e).__name__}: {e}"})
    finally:
        try:
            if os.path.exists(detect_log):
                os.unlink(detect_log)
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser(description="Rush attacker detection test")
    parser.add_argument("--bot", default="bots/botv18", help="Rush attacker bot")
    parser.add_argument("--opponent", default="bots/starter", help="Opponent bot")
    parser.add_argument("--maps-dir", default="maps")
    parser.add_argument("-j", "--parallel", type=int, default=4)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--tle", type=int, default=0)
    args = parser.parse_args()

    root = Path(__file__).parent.resolve()
    player_b = str((root / args.bot / "main.py").resolve())       # our bot on side B
    player_a = str((root / args.opponent / "main.py").resolve())
    maps_dir = root / args.maps_dir

    maps = sorted(maps_dir.glob("*.map26"))
    if not maps:
        print(f"No .map26 files in {maps_dir}", file=sys.stderr)
        sys.exit(1)

    total = len(maps)
    print(f"Running rush detection on {total} maps ({args.parallel} workers)...",
          file=sys.stderr)
    print("=" * 60, file=sys.stderr)

    tmp_replay_dir = tempfile.mkdtemp(prefix="ru_replays_")
    tmp_detect_dir = tempfile.mkdtemp(prefix="ru_detect_")
    results = {}
    completed = 0

    with ProcessPoolExecutor(max_workers=args.parallel) as executor:
        futures = {}
        for m in maps:
            replay_path = str(Path(tmp_replay_dir) / f"{m.stem}.replay26")
            detect_log = str(Path(tmp_detect_dir) / f"{m.stem}.detect")
            fut = executor.submit(
                run_single_match, str(m.resolve()), player_a, player_b,
                args.seed, args.tle, replay_path, detect_log,
            )
            futures[fut] = m.name

        for fut in as_completed(futures):
            completed += 1
            map_name, info = fut.result()
            results[map_name] = info
            if "error" in info:
                tag = f"ERROR: {info['error']}"
            elif info["detect"] is not None:
                d = info["detect"]
                sym = _SYM_NAME.get(d["sym"], f"sym{d['sym']}")
                tag = f"DETECTED r{d['round']:<4} sym={sym} core={d['enemy_core']}"
            else:
                tag = f"NOT DETECTED (game ran {info['turns']} turns)"
            print(f"[{completed}/{total}] {map_name:<40} {tag}", file=sys.stderr)

    # Summary table
    print()
    print("=" * 60)
    print("RUSH DETECTION SUMMARY")
    print("=" * 60)
    hdr = f"{'Map':<42} | {'Round':>5} | {'Symmetry':<10} | {'Enemy core':<12}"
    print(hdr)
    print("-" * len(hdr))

    detected = 0
    not_detected = 0
    errors = 0
    rounds = []
    for map_name in sorted(results):
        info = results[map_name]
        if "error" in info:
            errors += 1
            print(f"{map_name:<42} | {'ERR':>5} | {info['error']}")
            continue
        d = info["detect"]
        if d is None:
            not_detected += 1
            print(f"{map_name:<42} | {'-':>5} | {'-':<10} | {'-':<12}")
        else:
            detected += 1
            rounds.append(d["round"])
            sym = _SYM_NAME.get(d["sym"], str(d["sym"]))
            print(f"{map_name:<42} | {d['round']:>5} | {sym:<10} | {d['enemy_core']:<12}")

    print()
    print("=" * 60)
    print(f"Total maps:    {total}")
    print(f"Detected:      {detected}  ({detected * 100 / total:.1f}%)")
    print(f"Not detected:  {not_detected}")
    if errors:
        print(f"Errors:        {errors}")
    if rounds:
        rounds.sort()
        avg = sum(rounds) / len(rounds)
        median = rounds[len(rounds) // 2]
        print(f"Round stats:   min={rounds[0]}  avg={avg:.1f}  median={median}  max={rounds[-1]}")

    shutil.rmtree(tmp_replay_dir, ignore_errors=True)
    shutil.rmtree(tmp_detect_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
