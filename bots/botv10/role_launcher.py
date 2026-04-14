# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v10 — Launcher mixin.

Launcher properties:
    - No facing direction (unlike other turrets)
    - No ammo needed
    - Picks up adjacent builder bots and throws them to dist² ≤ 26
    - Target tile must be bot-passable
    - Vision r² = 26, action r² = 2 (pickup)
    - Base cost: 20 Ti, +10% scaling
    - HP: 30, fire cooldown: 1

Strategy:
    - Only picks up ENEMY builder bots (never friendly)
    - Throws them away from the nearest core (maximize distance)
    - Prefers landing zones with fewer friendly bots
    - Throws as far as possible
    - If a friendly launcher is visible, far away, and has empty adjacent
      tiles, throws toward it so the relay launcher can re-throw

API:
    ct.launch(bot_pos, target_pos)   — pick up bot at bot_pos, throw to target_pos
    ct.can_launch(bot_pos, target_pos) — check if launch is legal
    ct.get_attackable_tiles()        — tiles within throw range
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Position

if TYPE_CHECKING:
    from typing import Optional

# Minimum dist² between this launcher and a relay launcher to consider relay
_RELAY_MIN_DIST_SQ = 13


class LauncherMixin:
    """Mixin for launcher unit: pick up enemy builder bots and throw them away."""

    _launcher_core_pos: Optional[tuple]

    def _run_launcher(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        my_team = ct.get_team()

        # --- 1. Scan for cores in vision, store the nearest one ---
        best_core_dist = float('inf')
        for eid in ct.get_nearby_buildings():
            if ct.get_entity_type(eid) == EntityType.CORE:
                cpos = ct.get_position(eid)
                d = (px - cpos.x) ** 2 + (py - cpos.y) ** 2
                if d < best_core_dist:
                    best_core_dist = d
                    self._launcher_core_pos = (cpos.x, cpos.y)

        # --- 2. Find adjacent enemy builder bots (pickup range dist² ≤ 2) ---
        enemy_bots = []
        for eid in ct.get_nearby_units():
            if (ct.get_entity_type(eid) == EntityType.BUILDER_BOT
                    and ct.get_team(eid) != my_team):
                epos = ct.get_position(eid)
                d = (px - epos.x) ** 2 + (py - epos.y) ** 2
                if d <= 2:
                    enemy_bots.append(epos)

        if not enemy_bots:
            return

        # --- 3. Pre-compute friendly bot positions in vision for density check ---
        friendly_positions = []
        for eid in ct.get_nearby_units():
            if ct.get_team(eid) == my_team:
                fpos = ct.get_position(eid)
                friendly_positions.append((fpos.x, fpos.y))

        # --- 4. Find friendly launchers for relay ---
        relay_target = None  # (tx, ty) adjacent tile of a far friendly launcher
        for eid in ct.get_nearby_buildings():
            if (ct.get_entity_type(eid) == EntityType.LAUNCHER
                    and ct.get_team(eid) == my_team):
                lpos = ct.get_position(eid)
                lx, ly = lpos.x, lpos.y
                if lx == px and ly == py:
                    continue  # skip self
                dist_sq = (px - lx) ** 2 + (py - ly) ** 2
                if dist_sq < _RELAY_MIN_DIST_SQ:
                    continue  # too close, relay not useful
                # Check if this launcher has an empty adjacent tile we can throw to
                for dx in range(-1, 2):
                    for dy in range(-1, 2):
                        if dx == 0 and dy == 0:
                            continue
                        ax, ay = lx + dx, ly + dy
                        adj_pos = Position(ax, ay)
                        # Check throw range from us
                        throw_dist = (px - ax) ** 2 + (py - ay) ** 2
                        if throw_dist == 0 or throw_dist > 26:
                            continue
                        # We'll verify with can_launch later; just record candidate
                        if relay_target is None or throw_dist > relay_target[2]:
                            relay_target = (ax, ay, throw_dist)

        # --- 5. Get all throwable tiles ---
        attackable = ct.get_attackable_tiles()

        # --- 6. For each enemy bot, find best throw target ---
        for bot_pos in enemy_bots:
            # Try relay first — only if the relay launcher is on far tiles
            if relay_target is not None:
                rtx, rty, _ = relay_target
                relay_pos = Position(rtx, rty)
                if ct.can_launch(bot_pos, relay_pos):
                    ct.launch(bot_pos, relay_pos)
                    return

            # Score all attackable tiles
            best_target = None
            best_score = -1

            for target in attackable:
                tx, ty = target.x, target.y

                # Must be a legal throw
                if not ct.can_launch(bot_pos, target):
                    continue

                score = 0

                # Priority 1: away from core (highest weight)
                if self._launcher_core_pos is not None:
                    cx, cy = self._launcher_core_pos
                    dist_from_core = (tx - cx) ** 2 + (ty - cy) ** 2
                    score += dist_from_core * 10

                # Priority 2: as far from launcher as possible
                throw_dist = (tx - px) ** 2 + (ty - py) ** 2
                score += throw_dist * 3

                # Priority 3: fewer friendly bots nearby (count within dist² ≤ 8)
                friendly_nearby = 0
                for fx, fy in friendly_positions:
                    if (tx - fx) ** 2 + (ty - fy) ** 2 <= 8:
                        friendly_nearby += 1
                score -= friendly_nearby * 20

                if score > best_score:
                    best_score = score
                    best_target = target

            if best_target is not None:
                ct.launch(bot_pos, best_target)
                return
