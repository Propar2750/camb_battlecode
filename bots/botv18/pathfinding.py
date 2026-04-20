# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — A* pathfinding primitives.

Two pure functions implementing the low-level search; both are budget-limited
and resumable across rounds (the per-unit 2ms CPU budget makes multi-round
searches unavoidable on larger maps).

Public functions:
    astar(sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h,
          temp_entity_map=None, saved_state=None)
        Next-step A* for builder bot movement. 8-directional. Chebyshev
        distance heuristic. Treats T_WALL and all codes in _IMPASSABLE_ENTITIES
        (barriers, harvesters, turrets, enemy cores, etc.) as impassable;
        temp_entity_map blocks transient builder bots.
        Returns:
          (x, y) tuple                         — next step (one tile toward goal)
          1                                    — already at goal
          2                                    — goal tile is impassable
          3                                    — total expansion cap reached
          4                                    — goal unreachable (walled off)
          (5, heap, g_score, came_from, counter, total_expansions)
                                               — budget exhausted; resume next
                                                 round by passing this back via
                                                 saved_state
          6                                    — goal blocked by temp entity
                                                 but bot is already adjacent
                                                 (dist²<=2) — caller should wait
        Budgets: ASTAR_BUDGET_PER_ROUND (350) per call, ASTAR_TOTAL_EXPANSION_CAP
        (2000) cumulative before giving up.

    conveyor_astar(sx, sy, goals, terrain_map, entity_map, map_w, map_h,
                   forbidden, cx=0, cy=0, merge_tiles=None, saved_state=None,
                   bad_merge_edges=None)
        Full-path A* for conveyor chain building. Cardinal movement + bridge
        edges (dist²<=9 over walls/ore/harvesters). Weighted costs per tile
        (empty=1, unknown=2, ore_ti=4, ore_ax=8, bridge=7, merge=30,
        enemy_conv=12, enemy_armoured=30). Heuristic: manhattan to core centre
        (cx, cy) — never overestimates.
        Returns (path, is_merge):
          path = list of steps (x, y, EDGE_CONVEYOR)
                              or (x, y, EDGE_BRIDGE, target_x, target_y);
                              path[0] is the first tile after start.
          path can also be ("resume", ...) tuple when budget exhausted — caller
            should save and retry next round.
          (None, False) on failure.
        Budgets: CONV_ASTAR_BUDGET_PER_ROUND (120), CONV_ASTAR_TOTAL_CAP (3000).

    _get_core_adjacent_goals(cx, cy, ...) — helper returning tiles cardinally
        adjacent to the 3x3 core box that can legally receive a conveyor.
    _has_wall_between(x1,y1,x2,y2,...) — for bridge edge validity (must actually
        skip over at least one wall/ore/harvester tile).

    dbg(*args) — quick stderr print helper used across the codebase.

See navigation.py for the higher-level harness that uses these.
"""

import heapq
import math
import sys

from constants import (
    ASTAR_TOTAL_EXPANSION_CAP, ASTAR_BARRIER_STEP_COST,
    ASTAR_DANGER_STEP_COST,
    ASTAR_TIME_LIMIT_US, ASTAR_TIME_CHECK_INTERVAL,
    CONV_ASTAR_TIME_CHECK_INTERVAL,
    CONV_ASTAR_TOTAL_CAP,
    _DELTAS, _IMPASSABLE_TERRAIN, _IMPASSABLE_ENTITIES,
    _CARDINAL_DELTAS, _CONV_IMPASSABLE,
    EDGE_CONVEYOR, EDGE_BRIDGE,
    CONV_COST_EMPTY, CONV_COST_UNKNOWN, CONV_COST_ROAD,
    CONV_COST_ORE_TI, CONV_COST_ORE_AX, CONV_COST_BRIDGE,
    CONV_COST_MERGE_PENALTY, CONV_COST_ENEMY_CONV,
    CONV_COST_ENEMY_BRIDGE, CONV_COST_ENEMY_ARMOURED, CONV_COST_BARRIER,
    T_UNKNOWN, T_WALL, T_ORE_TI, T_ORE_AX,
    E_NONE, E_CORE, E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR,
    E_BRIDGE, E_HARVESTER, E_FOUNDRY, E_ROAD, E_BARRIER,
    ENEMY_OFFSET,
)


def dbg(*args):
    print(*args, file=sys.stderr)


def astar(sx, sy, gx, gy, terrain_map, entity_map, map_w, map_h,
          temp_entity_map=None, saved_state=None, dangerous_tiles=None, ct=None):
    """A* from (sx,sy) to (gx,gy). Returns:
    - (x, y) tuple: next step toward goal
    - 1: already at goal
    - 2: goal tile is impassable
    - 3: total expansion cap reached (path too complex)
    - 4: goal is unreachable (walled off)
    - (5, heap, g_score, came_from, counter, total_expansions): budget exhausted,
      resume next round by passing this as saved_state
    - 6: goal tile blocked by temp_entity but bot is adjacent (dist² ≤ 2) — wait"""
    if sx == gx and sy == gy:
        return 1

    t_get = terrain_map.get
    e_get = entity_map.get
    te_get = temp_entity_map.get if temp_entity_map else None
    impass_t = _IMPASSABLE_TERRAIN
    impass_e = _IMPASSABLE_ENTITIES
    deltas = _DELTAS

    # --- Early check: if goal is impassable ---
    goal_key = (gx, gy)
    goal_perm_blocked = (t_get(goal_key, 0) in impass_t
                         or e_get(goal_key, 0) in impass_e)
    if goal_perm_blocked:
        return 2
    # Temp entity on goal — if adjacent, signal "wait"; otherwise path toward it
    goal_temp_blocked = (te_get is not None and te_get(goal_key, 0) in impass_e)
    if goal_temp_blocked:
        dist_sq = (sx - gx) ** 2 + (sy - gy) ** 2
        if dist_sq <= 2:
            return 6

    push = heapq.heappush
    pop = heapq.heappop

    if saved_state is not None:
        # Resume from saved state
        _, heap, g_score, came_from, counter, total_expansions = saved_state
    else:
        # Fresh start
        heap = []
        h = max(abs(gx - sx), abs(gy - sy))
        push(heap, (h, 0, sx, sy))
        g_score = {(sx, sy): 0}
        came_from = {}
        counter = 1
        total_expansions = 0

    expansions = 0
    check_iv = ASTAR_TIME_CHECK_INTERVAL
    time_limit = ASTAR_TIME_LIMIT_US

    while heap:
        if ct is not None and expansions > 0 and expansions % check_iv == 0:
            if ct.get_cpu_time_elapsed() > time_limit:
                return (5, heap, g_score, came_from, counter, total_expansions)
        if total_expansions >= ASTAR_TOTAL_EXPANSION_CAP:
            return 3
        f, _, cx, cy = pop(heap)
        expansions += 1
        total_expansions += 1

        if cx == gx and cy == gy:
            # Walk came_from back — validate each tile is still passable
            nx, ny = gx, gy
            is_goal = True
            while True:
                pk = (nx, ny)
                if t_get(pk, 0) in impass_t or e_get(pk, 0) in impass_e:
                    break  # path is stale — a tile became blocked
                if not is_goal and te_get is not None and te_get(pk, 0) in impass_e:
                    break
                is_goal = False
                px, py = came_from[(nx, ny)]
                if px == sx and py == sy:
                    return (nx, ny)
                nx, ny = px, py
            # Path blocked — treat as unreachable so harness retries
            return 4

        cg = g_score.get((cx, cy))
        if cg is None or f > cg + max(abs(gx - cx), abs(gy - cy)):
            continue  # stale heap entry

        for dx, dy in deltas:
            nx, ny = cx + dx, cy + dy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            key = (nx, ny)
            if t_get(key, 0) in impass_t:
                continue
            ne = e_get(key, 0)
            if ne in impass_e:
                continue
            if te_get is not None and te_get(key, 0) in impass_e:
                if nx != gx or ny != gy:
                    continue
            # Friendly barrier is passable but costs extra (destroy round + 2 Ti)
            step_cost = ASTAR_BARRIER_STEP_COST if ne == E_BARRIER else 1
            if dangerous_tiles is not None and key in dangerous_tiles:
                step_cost += ASTAR_DANGER_STEP_COST
            ng = cg + step_cost
            old = g_score.get(key)
            if old is not None and ng >= old:
                continue
            g_score[key] = ng
            came_from[key] = (cx, cy)
            h = max(abs(gx - nx), abs(gy - ny))
            push(heap, (ng + h, counter, nx, ny))
            counter += 1

    return 4


# ---------------------------------------------------------------------------
# Conveyor A* pathfinding (cardinal + bridge edges, full path)
# ---------------------------------------------------------------------------

# TODO: problem making A* complex , time limit exceeding , to shorten the path
def _get_core_adjacent_goals(cx, cy, terrain_map, entity_map, map_w, map_h, forbidden):
    """Return set of (x, y) tiles cardinally adjacent to the core 3x3 that can receive conveyors."""
    core_tiles = set()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            core_tiles.add((cx + dx, cy + dy))

    goals = set()
    for (tx, ty) in core_tiles:
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = tx + ddx, ty + ddy
            if (nx, ny) in core_tiles:
                continue
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in forbidden:
                continue
            t = terrain_map.get((nx, ny), T_UNKNOWN)
            if t == T_WALL:
                continue
            e = entity_map.get((nx, ny), E_NONE)
            if e in _CONV_IMPASSABLE:
                continue
            goals.add((nx, ny))
    return goals


def _has_wall_between(x1, y1, x2, y2, terrain_map, entity_map):
    """Return True if at least one tile on the line between endpoints is a wall, titanium ore, or harvester."""
    dx = x2 - x1
    dy = y2 - y1
    steps = max(abs(dx), abs(dy))
    if steps <= 1:
        return False
    for i in range(1, steps):
        t = i / steps
        ix = round(x1 + dx * t)
        iy = round(y1 + dy * t)
        mid_t = terrain_map.get((ix, iy), T_UNKNOWN)
        if mid_t == T_WALL or mid_t == T_ORE_TI:
            return True
        mid_e = entity_map.get((ix, iy), E_NONE)
        if mid_e == E_HARVESTER:
            return True
    return False


def conveyor_astar(sx, sy, goals, terrain_map, entity_map, map_w, map_h, forbidden, cx=0, cy=0, merge_tiles=None, saved_state=None, bad_merge_edges=None, bridge_dest_tiles=None, ct=None):
    """Cardinal + bridge A* from (sx, sy) to any tile in goals, merge_tiles, or
    bridge_dest_tiles.

    bridge_dest_tiles: optional set of tiles that bridges are allowed to land on
        even if `tile_cost` would otherwise reject them (e.g., foundry, core).
        These tiles terminate the chain when reached via a bridge edge — the
        resource stack is deposited directly into the delivery building.
        Conveyor edges never route through these tiles (they remain impassable
        for conveyors).

    Returns (path, is_merge) tuple:
      path: list of tuples — (x, y, EDGE_CONVEYOR) or (x, y, EDGE_BRIDGE, tx, ty)
            OR ("resume", ...) tuple when budget exhausted (caller should save & retry)
      is_merge: True if path terminates at a merge tile (existing conveyor)
    Returns (None, False) if no path found.  Path[0] is the first tile after start.
    cx, cy = core center for O(1) heuristic (manhattan to core underestimates by ≤2).
    Uses flat arrays for g_score/came_from instead of dicts for speed.
    """
    if merge_tiles is None:
        merge_tiles = set()
    if bad_merge_edges is None:
        bad_merge_edges = set()
    if bridge_dest_tiles is None:
        bridge_dest_tiles = set()
    if not goals and not merge_tiles and not bridge_dest_tiles:
        return None, False
    if (sx, sy) in goals:
        return [], False

    t_get = terrain_map.get
    e_get = entity_map.get
    impass = _CONV_IMPASSABLE

    def tile_cost(nx, ny):
        if (nx, ny) in forbidden:
            return -1
        t = t_get((nx, ny), T_UNKNOWN)
        if t == T_WALL:
            return -1
        # Check entities BEFORE ore terrain — a harvester/foundry on ore is impassable
        e = e_get((nx, ny), E_NONE)
        if e in impass:
            return -1
        if e == E_CONVEYOR + ENEMY_OFFSET or e == E_SPLITTER + ENEMY_OFFSET:
            return CONV_COST_ENEMY_CONV
        if e == E_BRIDGE + ENEMY_OFFSET:
            return CONV_COST_ENEMY_BRIDGE
        if e == E_ARMOURED_CONVEYOR + ENEMY_OFFSET:
            return CONV_COST_ENEMY_ARMOURED
        if e == E_CONVEYOR:
            return -1  # never route through existing friendly conveyors
        if e == E_BARRIER:
            return CONV_COST_BARRIER  # friendly barrier: destroyed before conveyor build
        if t == T_ORE_TI:
            return CONV_COST_ORE_TI
        if t == T_ORE_AX:
            return CONV_COST_ORE_AX
        if t == T_UNKNOWN:
            return CONV_COST_UNKNOWN
        if e == E_ROAD:
            return CONV_COST_ROAD
        return CONV_COST_EMPTY

    push = heapq.heappush
    pop = heapq.heappop
    h_cx, h_cy = cx, cy  # heuristic target (core center)

    _merge_D = math.sqrt(map_w * map_w + map_h * map_h) / 2.0
    _merge_denom = _merge_D - 1.0 if _merge_D > 1.0 else 1.0

    def _merge_cost(nx, ny):
        d = math.sqrt((nx - cx) * (nx - cx) + (ny - cy) * (ny - cy))
        if d <= 1.0:
            return 45
        if d >= _merge_D:
            return 1
        return int(45 - 44 * (d - 1.0) / _merge_denom)

    if saved_state is not None:
        # Resume from saved state
        _, heap, g_score, cf_parent, cf_is_bridge, counter, total_expansions, all_goals, si = saved_state
    else:
        # Fresh start. bridge_dest_tiles count as goals (only reachable via bridge).
        all_goals = set(goals)
        if merge_tiles:
            all_goals |= merge_tiles
        if bridge_dest_tiles:
            all_goals |= bridge_dest_tiles
        size = map_w * map_h
        g_score = [999999] * size
        cf_parent = [-1] * size
        cf_is_bridge = bytearray(size)
        si = sy * map_w + sx
        g_score[si] = 0
        heap = [(abs(sx - h_cx) + abs(sy - h_cy), 0, sx, sy)]
        counter = 1
        total_expansions = 0

    expansions = 0
    check_iv = CONV_ASTAR_TIME_CHECK_INTERVAL
    time_limit = ASTAR_TIME_LIMIT_US

    while heap:
        expansions += 1
        total_expansions += 1
        if ct is not None and expansions % check_iv == 0:
            if ct.get_cpu_time_elapsed() > time_limit:
                return ("resume", heap, g_score, cf_parent, cf_is_bridge, counter, total_expansions, all_goals, si), False
        if total_expansions > CONV_ASTAR_TOTAL_CAP:
            return None, False
        f, _, cur_x, cur_y = pop(heap)
        ci = cur_y * map_w + cur_x

        if (cur_x, cur_y) in all_goals:
            is_merge = (cur_x, cur_y) in merge_tiles and (cur_x, cur_y) not in goals
            # --- Reconstruct path from flat arrays ---
            path = []
            ni = ci
            while ni != si:
                pi = cf_parent[ni]
                if cf_is_bridge[ni]:
                    # Bridge: source is parent (pi), target is this node (ni)
                    bx, by = pi % map_w, pi // map_w
                    tx, ty = ni % map_w, ni // map_w
                    path.append((bx, by, EDGE_BRIDGE, tx, ty))
                    if pi == si:
                        break
                    # Jump to grandparent — node before bridge source
                    gp = cf_parent[pi]
                    if cf_is_bridge[pi]:
                        # Consecutive bridge — let next iteration handle it
                        ni = pi
                    else:
                        ni = gp
                else:
                    nx, ny = ni % map_w, ni // map_w
                    path.append((nx, ny, EDGE_CONVEYOR))
                    ni = pi
            path.reverse()
            return path, is_merge

        cg = g_score[ci]
        if f > cg + abs(cur_x - h_cx) + abs(cur_y - h_cy):
            continue  # stale heap entry

        # --- Cardinal conveyor edges ---
        for ddx, ddy in _CARDINAL_DELTAS:
            nx, ny = cur_x + ddx, cur_y + ddy
            if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                continue
            if (nx, ny) in merge_tiles:
                if (cur_x, cur_y, nx, ny) in bad_merge_edges:
                    continue
                tc = _merge_cost(nx, ny)
            else:
                tc = tile_cost(nx, ny)
                if tc < 0:
                    continue
            ng = cg + tc
            ni = ny * map_w + nx
            if ng < g_score[ni]:
                g_score[ni] = ng
                cf_parent[ni] = ci
                cf_is_bridge[ni] = 0
                push(heap, (ng + abs(nx - h_cx) + abs(ny - h_cy), counter, nx, ny))
                counter += 1

        '''        
        # --- Bridge edges (skip from start tile — may be unbuildable) ---
        if ci == si:
            continue
        '''
        has_adj_wall = False
        for ddx, ddy in _CARDINAL_DELTAS:
            ax, ay = cur_x + ddx, cur_y + ddy
            adj_t = t_get((ax, ay), T_UNKNOWN)
            if adj_t == T_WALL or adj_t == T_ORE_TI or adj_t == T_ORE_AX:
                has_adj_wall = True
                break
            adj_e = e_get((ax, ay), E_NONE)
            if adj_e == E_HARVESTER or adj_e == E_FOUNDRY:
                has_adj_wall = True
                break
        if has_adj_wall:
            for ddx in range(-3, 4):
                for ddy in range(-3, 4):
                    if ddx == 0 and ddy == 0:
                        continue
                    if ddx * ddx + ddy * ddy > 9:
                        continue
                    if (ddx == 0 or ddy == 0) and abs(ddx) + abs(ddy) == 1:
                        continue
                    nx, ny = cur_x + ddx, cur_y + ddy
                    if nx < 0 or nx >= map_w or ny < 0 or ny >= map_h:
                        continue
                    if (nx, ny) in merge_tiles:
                        if (cur_x, cur_y, nx, ny) in bad_merge_edges:
                            continue
                        tc = _merge_cost(nx, ny)
                    elif (nx, ny) in bridge_dest_tiles:
                        # Delivery building (foundry/core) — impassable to
                        # conveyors but a valid bridge target; resource stack
                        # lands directly in the building and terminates chain.
                        tc = CONV_COST_BRIDGE
                    else:
                        tc = tile_cost(nx, ny)
                        if tc < 0:
                            continue
                    if not _has_wall_between(cur_x, cur_y, nx, ny, terrain_map, entity_map):
                        continue
                    ng = cg + CONV_COST_BRIDGE
                    ni = ny * map_w + nx
                    if ng < g_score[ni]:
                        g_score[ni] = ng
                        cf_parent[ni] = ci
                        cf_is_bridge[ni] = 1
                        push(heap, (ng + abs(nx - h_cx) + abs(ny - h_cy), counter, nx, ny))
                        counter += 1

    return None, False
