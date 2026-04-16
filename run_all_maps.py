#!/usr/bin/env python3
"""Run bot matches across all maps using cambc engine directly."""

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


def run_single_match(map_path, player_a, player_b, seed, tle_ms, replay_path):
    """Run one match. Returns (map_name, result_dict_or_error_string)."""
    map_name = os.path.basename(map_path)
    try:
        # Suppress engine stdout noise ("Completed turn N") and bot stderr debug output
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
        return (map_name, result)
    except Exception as e:
        return (map_name, f"ERROR: {e}")


def main():
    parser = argparse.ArgumentParser(description="Run bot matches across all maps")
    parser.add_argument("--bot-a", default="bots/downloadedbotv15", help="Bot A directory")
    parser.add_argument("--bot-b", default="bots/botv18", help="Bot B directory")
    parser.add_argument("--maps-dir", default="maps", help="Maps directory")
    parser.add_argument("-j", "--parallel", type=int, default=4, help="Parallel workers")
    parser.add_argument("--seed", type=int, default=1, help="Random seed")
    parser.add_argument("--tle", type=int, default=0, help="Turn timeout (ms), 0=disabled")
    parser.add_argument("--replays-dir", default=None, help="Save replays here (temp if omitted)")
    args = parser.parse_args()

    root = Path(__file__).parent.resolve()
    player_a = str((root / args.bot_a / "main.py").resolve())
    player_b = str((root / args.bot_b / "main.py").resolve())
    maps_dir = root / args.maps_dir
    bot_a_name = Path(args.bot_a).name
    bot_b_name = Path(args.bot_b).name

    maps = sorted(maps_dir.glob("*.map26"))
    if not maps:
        print(f"No .map26 files found in {maps_dir}")
        sys.exit(1)

    # Replay directory
    tmp_replay_dir = None
    if args.replays_dir:
        replay_dir = Path(args.replays_dir).resolve()
        replay_dir.mkdir(parents=True, exist_ok=True)
    else:
        tmp_replay_dir = tempfile.mkdtemp(prefix="cambc_replays_")
        replay_dir = Path(tmp_replay_dir)

    total = len(maps)
    print(f"Running {bot_a_name} vs {bot_b_name} on {total} maps ({args.parallel} workers)...",
          file=sys.stderr)
    print("=" * 60, file=sys.stderr)

    # Submit all matches
    results = {}
    completed = 0
    with ProcessPoolExecutor(max_workers=args.parallel) as executor:
        future_to_map = {}
        for m in maps:
            map_path = str(m.resolve())
            replay_path = str(replay_dir / f"{m.stem}.replay26")
            fut = executor.submit(
                run_single_match, map_path, player_a, player_b,
                args.seed, args.tle, replay_path,
            )
            future_to_map[fut] = m.name

        for fut in as_completed(future_to_map):
            completed += 1
            map_name, result = fut.result()
            results[map_name] = result

            if isinstance(result, str):
                tag = "ERROR"
                detail = result
            else:
                winner = result["winner"]
                if winner == "A":
                    tag = f"{bot_a_name} WIN"
                elif winner == "B":
                    tag = f"{bot_b_name} WIN"
                else:
                    tag = "DRAW"
                detail = f"{result['win_condition']} in {result['turns']} turns"

            print(f"[{completed}/{total}] {map_name}: {tag} ({detail})", file=sys.stderr)

    # Detailed results table
    print()
    print("=" * 60)
    print("DETAILED RESULTS")
    print("=" * 60)

    hdr = (
        f"{'Map':<40} | {'Winner':<10} | {'Condition':<22} | {'Turns':>5} | "
        f"{'Ti(A)':>7} {'Ti(B)':>7} | {'Ax(A)':>7} {'Ax(B)':>7} | "
        f"{'Units':>7} | {'Bldg':>7}"
    )
    print(hdr)
    print("-" * len(hdr))

    wins_a = wins_b = draws = errors = 0

    for map_name in sorted(results):
        r = results[map_name]
        if isinstance(r, str):
            errors += 1
            print(f"{map_name:<40} | {'ERROR':<10} | {r:<22} |")
            continue

        winner = r["winner"]
        if winner == "A":
            wins_a += 1
            wtag = bot_a_name
        elif winner == "B":
            wins_b += 1
            wtag = bot_b_name
        else:
            draws += 1
            wtag = "DRAW"

        print(
            f"{map_name:<40} | {wtag:<10} | {r['win_condition']:<22} | {r['turns']:>5} | "
            f"{r['a_titanium']:>7} {r['b_titanium']:>7} | "
            f"{r['a_axionite']:>7} {r['b_axionite']:>7} | "
            f"{r['a_units']:>3}/{r['b_units']:<3} | "
            f"{r['a_buildings']:>3}/{r['b_buildings']:<3}"
        )

    # Summary
    decided = wins_a + wins_b + draws
    print()
    print("=" * 60)
    print("RESULTS SUMMARY")
    print("=" * 60)
    print(f"Total maps:       {total}")
    print(f"{bot_a_name} wins: {wins_a}", end="")
    if decided > 0:
        print(f"  ({wins_a * 100 / decided:.1f}%)")
    else:
        print()
    print(f"{bot_b_name} wins: {wins_b}", end="")
    if decided > 0:
        print(f"  ({wins_b * 100 / decided:.1f}%)")
    else:
        print()
    if draws:
        print(f"Draws:            {draws}")
    if errors:
        print(f"Errors:           {errors}")

    # Cleanup temp replay dir
    if tmp_replay_dir:
        shutil.rmtree(tmp_replay_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
