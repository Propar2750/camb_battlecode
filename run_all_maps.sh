#!/bin/bash
# Run downloadedbotv15 vs botv14 on all maps in parallel and tally results

BOT1="bots/botv18"
BOT2="bots/botv18_uploaded"
MAPS_DIR="maps"
RESULTS_DIR="/tmp/cambc_results_$$"
PARALLEL=${1:-4}  # number of parallel jobs, default 4

mkdir -p "$RESULTS_DIR"

maps=("$MAPS_DIR"/*.map26)
total=${#maps[@]}

echo "Running $BOT1 vs $BOT2 on $total maps ($PARALLEL parallel jobs)..."
echo "=========================================="

run_match() {
    local idx=$1
    local map=$2
    local mapname=$(basename "$map")
    local outfile="$RESULTS_DIR/$(printf '%03d' "$idx").txt"

    output=$(cambc run "$BOT1" "$BOT2" "$map" 2>/dev/null)
    exit_code=$?

    if [ $exit_code -ne 0 ]; then
        echo "RESULT:ERROR" > "$outfile"
        echo "[$idx/$total] $mapname: ERROR" >&2
        return
    fi

    winner=$(echo "$output" | grep -oP 'Winner:\s+\K\S+')
    reason=$(echo "$output" | grep -oP 'Winner:.*?\(\K[^)]+')
    # Extract stats lines
    ti_line=$(echo "$output" | grep "Titanium")
    ax_line=$(echo "$output" | grep "Axionite")
    units_line=$(echo "$output" | grep "Units")
    buildings_line=$(echo "$output" | grep "Buildings")

    {
        echo "RESULT:$winner"
        echo "REASON:$reason"
        echo "MAP:$mapname"
        echo "$ti_line"
        echo "$ax_line"
        echo "$units_line"
        echo "$buildings_line"
    } > "$outfile"

    # Print live progress
    if [ "$winner" = "botv18" ]; then
        tag="v18 WIN"
    elif [ "$winner" = "botv18_uploaded" ]; then
        tag="v18_uploaded WIN"
    else
        tag="UNKNOWN"
    fi
    echo "[$idx/$total] $mapname: $tag ($reason)" >&2
}

export -f run_match
export BOT1 BOT2 RESULTS_DIR total

# Run in parallel using background jobs
running=0
idx=0
for map in "${maps[@]}"; do
    idx=$((idx + 1))
    run_match "$idx" "$map" &
    running=$((running + 1))
    if [ $running -ge $PARALLEL ]; then
        wait -n 2>/dev/null || wait
        running=$((running - 1))
    fi
done
wait

echo ""
echo ""

# Collect and display results
wins_bot1=0
wins_bot2=0
errors=0

echo "=========================================="
echo "DETAILED RESULTS"
echo "=========================================="
printf "%-40s | %-10s | %-30s | %-35s | %-35s | %-15s | %-15s\n" \
    "Map" "Winner" "Reason" "Titanium" "Axionite" "Units" "Buildings"
echo "------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------"

for f in $(ls "$RESULTS_DIR"/*.txt 2>/dev/null | sort); do
    result=$(grep "^RESULT:" "$f" | cut -d: -f2)
    reason=$(grep "^REASON:" "$f" | cut -d: -f2-)
    mapname=$(grep "^MAP:" "$f" | cut -d: -f2)

    # Parse stats - trim whitespace
    ti_raw=$(grep "Titanium" "$f" | sed 's/^  Titanium//' | tr -s ' ')
    ax_raw=$(grep "Axionite" "$f" | sed 's/^  Axionite//' | tr -s ' ')
    units_raw=$(grep "Units" "$f" | sed 's/^  Units//' | tr -s ' ')
    buildings_raw=$(grep "Buildings" "$f" | sed 's/^  Buildings//' | tr -s ' ')

    if [ "$result" = "botv18" ]; then
        wins_bot1=$((wins_bot1 + 1))
        wtag="v18"
    elif [ "$result" = "botv18_uploaded" ]; then
        wins_bot2=$((wins_bot2 + 1))
        wtag="v18_up"
    else
        errors=$((errors + 1))
        wtag="???"
    fi

    printf "%-40s | %-10s | %-30s | %-35s | %-35s | %-15s | %-15s\n" \
        "$mapname" "$wtag" "$reason" "$ti_raw" "$ax_raw" "$units_raw" "$buildings_raw"
done

echo ""
echo "=========================================="
echo "RESULTS SUMMARY"
echo "=========================================="
echo "Total maps:            $total"
echo "botv18 wins:           $wins_bot1"
echo "botv18_uploaded wins:  $wins_bot2"
echo "Errors/Unknown:        $errors"
if [ $((wins_bot1 + wins_bot2)) -gt 0 ]; then
    pct=$(( wins_bot1 * 100 / (wins_bot1 + wins_bot2) ))
    echo ""
    echo "botv18 win rate:           ${pct}% ($wins_bot1/$((wins_bot1 + wins_bot2)))"
    echo "botv18_uploaded win rate:  $((100 - pct))% ($wins_bot2/$((wins_bot1 + wins_bot2)))"
fi

# Cleanup
rm -rf "$RESULTS_DIR"
