# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Conveyor patrol mixin: STUB.

Planned responsibility: patrol friendly conveyor chains, heal damaged
conveyors, and attack enemy bots harassing the chain. Dispatched when
self.role == ROLE_CONVEYOR_PATROL.

Spawn gating (see constants.py):
    MAX_CONVEYOR_PATROL, CONVEYOR_PATROL_TI_THRESHOLD, CONVEYOR_PATROL_ROUND_THRESHOLD.
    MAX_CONVEYOR_PATROL is 0 by default — role is feature-flagged off until
    implementation lands. Flip it up in constants.py to enable.
"""

from __future__ import annotations

import math
import random
import sys

from cambc import Controller

from constants import (
    E_CORE, E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_BRIDGE,
    E_HARVESTER, E_FOUNDRY, E_BARRIER, E_GUNNER, E_SENTINEL, E_BREACH,
    E_LAUNCHER, E_MARKER, ENEMY_OFFSET, T_WALL, T_UNKNOWN,
)

_CP_PULL_SRC_CODES = frozenset((E_HARVESTER, E_FOUNDRY))

# Friendly entity codes that block a cardinal (impassable friendly + marker +
# friendly conveyor-like). Friendly road and friendly builder bots do NOT block.
_CP_BLOCKING_FRIENDLY = frozenset((
    E_CORE, E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_BRIDGE,
    E_HARVESTER, E_FOUNDRY, E_BARRIER, E_GUNNER, E_SENTINEL, E_BREACH,
    E_LAUNCHER, E_MARKER,
))

_CP_CONV_CODES = frozenset((E_CONVEYOR, E_SPLITTER, E_ARMOURED_CONVEYOR, E_BRIDGE))
_CP_VISION_RSQ = 20
_CP_CARDINALS = ((1, 0), (-1, 0), (0, 1), (0, -1))


class ConveyorPatrolMixin:
    """Mixin for the conveyor-patrol role. Stub — no behaviour yet."""

    entity_map: dict
    temp_entity_map: dict
    conv_reverse: dict
    conv_forward: dict
    _cp_phase: "str | None"
    _cp_move_target: "tuple[int, int] | None"
    _cp_barrier_target: "tuple[int, int] | None"
    _cp_barrier_blacklist: set
    _def_phase: "str | None"
    _def_heal_target: "tuple[int, int] | None"

    def _cp_empty_cardinals(
        self, ct: Controller, x: int, y: int
    ) -> list[tuple[int, int]]:
        """Return cardinals of (x,y) that are 'empty' for a harvester/foundry.

        A cardinal is NOT empty if it has: an enemy building/unit, a friendly
        conveyor/splitter/armoured conveyor/bridge, any friendly impassable
        entity (core, harvester, foundry, barrier, gunner, sentinel, breach,
        launcher) or a friendly marker, or wall terrain, or is out of bounds.
        Friendly roads and friendly builder bots do NOT block.
        Unknown tiles (no terrain info) are logged and skipped.
        """
        mw = ct.get_map_width()
        mh = ct.get_map_height()
        tmap = self.terrain_map
        emap = self.entity_map
        out: list[tuple[int, int]] = []
        for dx, dy in _CP_CARDINALS:
            nx, ny = x + dx, y + dy
            if nx < 0 or ny < 0 or nx >= mw or ny >= mh:
                continue
            key = (nx, ny)
            terrain = tmap.get(key, T_UNKNOWN)
            if terrain == T_UNKNOWN:
                print(
                    f"[cp] unknown terrain at {key} adjacent to ({x},{y}) "
                    "— skipping")
                continue
            if terrain == T_WALL:
                continue
            code = emap.get(key)
            if code is not None:
                if code >= ENEMY_OFFSET:
                    continue
                if code in _CP_BLOCKING_FRIENDLY:
                    continue
            out.append(key)
        return out

    def _cp_build_barrier(self, ct: Controller, tx: int, ty: int):
        """Build a barrier at (tx, ty) via shared _execute_build.

        Returns the _execute_build result: True on success, False if still
        navigating/stepping off, None on failure.
        """
        return self._execute_build(ct, "barrier", tx, ty)

    def _cp_has_empty_cardinal(
        self, ct: Controller, x: int, y: int
    ) -> bool:
        """True iff harvester/foundry at (x,y) has at least one empty cardinal."""
        return bool(self._cp_empty_cardinals(ct, x, y))

    def _cp_adjacent_flow_tiles(self, ct: Controller) -> list[tuple[int, int]] | None:
        """Tiles that feed into, or are fed by, the conveyor/bridge under the bot.

        Returns None if the bot is not standing on a friendly conveyor, splitter,
        armoured conveyor, or bridge. Otherwise returns a deduplicated list of
        upstream + downstream neighbors tracked in conv_forward/conv_reverse.
        """
        pos = ct.get_position()
        key = (pos.x, pos.y)
        if self.entity_map.get(key) not in _CP_CONV_CODES:
            return None
        out: list[tuple[int, int]] = []
        seen: set[tuple[int, int]] = set()
        downstream = self.conv_forward.get(key)
        if downstream is not None and downstream not in seen:
            seen.add(downstream)
            out.append(downstream)
        for src in self.conv_reverse.get(key, ()):
            if src in seen:
                continue
            seen.add(src)
            out.append(src)
        return out

    def _cp_nearby_conveyor_tiles(self, ct: Controller) -> list[tuple[int, int]]:
        pos = ct.get_position()
        px, py = pos.x, pos.y
        out: list[tuple[int, int]] = []
        for (x, y), code in self.entity_map.items():
            if code not in _CP_CONV_CODES:
                continue
            dx = x - px
            dy = y - py
            if dx * dx + dy * dy <= _CP_VISION_RSQ:
                out.append((x, y))
        return out

    def _cp_check_unkown_feeders(self, ct: Controller) -> list[tuple[int, int]]:
        emap = self.entity_map
        reverse = self.conv_reverse
        unkown: list[tuple[int, int]] = []
        for (x, y) in self._cp_nearby_conveyor_tiles(ct):
            if reverse.get((x, y)):
                continue
            fed_or_unknown = False
            for (dx, dy) in _CP_CARDINALS:
                n = (x + dx, y + dy)
                if n not in emap:
                    fed_or_unknown = True
                    unkown.append((x, y))
                    break
                if emap[n] == E_HARVESTER:
                    fed_or_unknown = True
                    break
            if not fed_or_unknown:
                print(f"Detected Broken conveyor at {x},{y}")

        return unkown

    def _cp_force_vector(self, ct: Controller) -> tuple[float, float]:
        """Unit vector summed from weighted forces on nearby tiles.

        Pulls (toward): each friendly conveyor-like tile within vision (w=1),
        each harvester/foundry within vision (w=4), each broken-feeder
        conveyor (w=3, estimated feeder = tile itself).
        Pushes (away): each builder bot within vision, weight varies linearly
        with distance: w=10 at d=1, w=5 at d=4 (only when bot stands on a
        conveyor tile); non-conveyor bots push with w=2.
        A small random jitter (magnitude up to 0.5) is added before
        normalization to avoid getting stuck.
        Returns (0.0, 0.0) if no net force.
        """
        pos = ct.get_position()
        px, py = pos.x, pos.y
        fx = 0.0
        fy = 0.0

        for (x, y) in self._cp_nearby_conveyor_tiles(ct):
            if x == px and y == py:
                continue
            dx = x - px
            dy = y - py
            dist = math.sqrt(dx * dx + dy * dy)
            fx += dx / dist
            fy += dy / dist

        for (x, y), code in self.entity_map.items():
            if code not in _CP_PULL_SRC_CODES:
                continue
            if x == px and y == py:
                continue
            dx = x - px
            dy = y - py
            if dx * dx + dy * dy > _CP_VISION_RSQ:
                continue
            dist = math.sqrt(dx * dx + dy * dy)
            fx += 4.0 * dx / dist
            fy += 4.0 * dy / dist

        for (x, y) in self.temp_entity_map:
            if x == px and y == py:
                continue
            dx = x - px
            dy = y - py
            if dx * dx + dy * dy > _CP_VISION_RSQ:
                continue
            dist = math.sqrt(dx * dx + dy * dy)
            if self.entity_map.get((x, y)) in _CP_CONV_CODES:
                # Linear in distance: d=1 -> 10, d=4 -> 5.
                weight = 10.0 - (5.0 / 3.0) * (dist - 1.0)
            else:
                weight = 2.0
            fx -= weight * dx / dist
            fy -= weight * dy / dist

        for (x, y) in self._cp_check_unkown_feeders(ct):
            if x == px and y == py:
                continue
            dx = x - px
            dy = y - py
            dist = math.sqrt(dx * dx + dy * dy)
            fx += 3.0 * dx / dist
            fy += 3.0 * dy / dist

        noise_mag = random.random() * 0.5
        noise_angle = random.random() * 2.0 * math.pi
        fx += noise_mag * math.cos(noise_angle)
        fy += noise_mag * math.sin(noise_angle)

        mag = math.sqrt(fx * fx + fy * fy)
        if mag == 0.0:
            return (0.0, 0.0)
        return (fx / mag, fy / mag)

    def _cp_best_flow_tile(
        self, ct: Controller, direction: tuple[float, float]
    ) -> tuple[int, int] | None:
        """Adjacent flow tile whose bearing best matches `direction`.

        Returns None if the bot is not on a conveyor/bridge or has no tracked
        flow neighbors. If `direction` is the zero vector, returns the first
        neighbor as a deterministic fallback.
        """
        flow = self._cp_adjacent_flow_tiles(ct)
        if flow is None or not flow:
            return None
        dx_t, dy_t = direction
        if dx_t == 0.0 and dy_t == 0.0:
            return flow[0]
        pos = ct.get_position()
        px, py = pos.x, pos.y
        best: tuple[int, int] | None = None
        best_score = -float("inf")
        for (x, y) in flow:
            vx = x - px
            vy = y - py
            mag = math.sqrt(vx * vx + vy * vy)
            if mag == 0.0:
                continue
            score = (vx / mag) * dx_t + (vy / mag) * dy_t
            if score > best_score:
                best_score = score
                best = (x, y)
        return best

    def _cp_pick_barrier_target(
        self, ct: Controller
    ) -> tuple[int, int] | None:
        """Scan friendly harvesters/foundries in entity_map for an empty
        cardinal tile we haven't blacklisted. Returns the cardinal tile
        (where a barrier should be placed), or None."""
        blacklist = self._cp_barrier_blacklist
        pos = ct.get_position()
        px, py = pos.x, pos.y
        best: tuple[int, int] | None = None
        best_d = 10 ** 9
        for (hx, hy), code in self.entity_map.items():
            if code != E_HARVESTER and code != E_FOUNDRY:
                continue
            for (cx, cy) in self._cp_empty_cardinals(ct, hx, hy):
                if (cx, cy) in blacklist:
                    continue
                d = (cx - px) ** 2 + (cy - py) ** 2
                if d < best_d:
                    best_d = d
                    best = (cx, cy)
        return best

    def _cp_walk_to(self, ct: Controller, tx: int, ty: int) -> None:
        """A* walk to (tx, ty) via shared `walk_toward`."""
        self.walk_toward(ct, tx, ty, clear_visited=True)

    def _cp_find_damaged(self, ct: Controller):
        """Closest damaged friendly building/unit in vision, or None.
        Delegates to DefenderMixin._find_damaged_friendly."""
        return self._find_damaged_friendly(ct)

    def _run_conveyor_patrol(self, ct: Controller):
        """Per-round loop: heal damaged friendlies, else drift along conveyor
        chains following the force field produced by _cp_force_vector."""
        pos = ct.get_position()
        r = ct.get_current_round()

        damaged = self._cp_find_damaged(ct)
        if damaged is not None:
            self._cp_phase = "defending"
            self._cp_move_target = None
            print(f"[CP r{r} ({pos.x},{pos.y})] phase=*->defending damaged={damaged}")
            self._run_defender(ct)
            return

        if self._cp_phase == "defending":
            self._cp_phase = None
            self._def_phase = None
            self._def_heal_target = None

        # ── Barrier placement around friendly harvesters/foundries ──
        # Drop a stale target if the cardinal is no longer "empty" (something
        # got built there already, enemy arrived, etc.) — don't blacklist in
        # that case, the spot simply doesn't need a barrier anymore.
        if self._cp_barrier_target is not None:
            btx, bty = self._cp_barrier_target
            host_ok = False
            for (hx, hy), code in self.entity_map.items():
                if code != E_HARVESTER and code != E_FOUNDRY:
                    continue
                if abs(hx - btx) + abs(hy - bty) == 1:
                    if (btx, bty) in self._cp_empty_cardinals(ct, hx, hy):
                        host_ok = True
                        break
            if not host_ok:
                self._cp_barrier_target = None

        if self._cp_barrier_target is None:
            pick = self._cp_pick_barrier_target(ct)
            if pick is not None:
                self._cp_barrier_target = pick
                self._cp_move_target = None
                print(f"[CP r{r} ({pos.x},{pos.y})] phase=barricading new_target={pick}")

        if self._cp_barrier_target is not None:
            self._cp_phase = "barricading"
            btx, bty = self._cp_barrier_target
            result = self._cp_build_barrier(ct, btx, bty)
            if result is True:
                print(f"[CP r{r} ({pos.x},{pos.y})] phase=barricading BUILD=True barrier @({btx},{bty})")
                self._cp_barrier_target = None
                self._cp_phase = None
                return
            if result is False:
                # Still navigating / firing / stepping off — keep the target.
                return
            # result is None — _execute_build failed (unreachable, etc.).
            print(f"[CP r{r} ({pos.x},{pos.y})] phase=barricading BUILD=None barrier @({btx},{bty}) -> blacklist")
            self._cp_barrier_blacklist.add((btx, bty))
            self._cp_barrier_target = None
            self._cp_phase = None
            # Fall through to conveyor drift this round.

        if self._cp_move_target is not None:
            tx, ty = self._cp_move_target
            if pos.x == tx and pos.y == ty:
                self._cp_move_target = None
                self._cp_phase = None

        if self._cp_move_target is None:
            self._cp_phase = "calculating"
            vec = self._cp_force_vector(ct)
            best = self._cp_best_flow_tile(ct, vec)
            if best is None:
                nearby = self._cp_nearby_conveyor_tiles(ct)
                if nearby:
                    best = min(
                        nearby,
                        key=lambda t: (t[0] - pos.x) ** 2 + (t[1] - pos.y) ** 2,
                    )
            if best is None:
                print(f"[CP r{r} ({pos.x},{pos.y})] phase=calculating target=None idle")
                return
            self._cp_move_target = best

        self._cp_phase = "moving"
        tx, ty = self._cp_move_target
        print(f"[CP r{r} ({pos.x},{pos.y})] phase=moving target=({tx},{ty})")
        self._cp_walk_to(ct, tx, ty)
