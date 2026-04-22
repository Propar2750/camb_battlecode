# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Launcher mixin: grab adjacent enemy builder bots and throw them away.

Launcher properties:
    - No facing direction (unlike gunner/sentinel/breach).
    - No ammo needed — free throws.
    - Picks up adjacent builder bots (dist²<=2) and throws them to dist²<=26.
    - Target tile must be bot-passable.
    - Vision r² = 26, action r² = 2.
    - Base cost: 20 Ti, +10% scaling. HP: 30. Fire cooldown: 1.

Strategy:
    - Only picks up ENEMY builder bots (never friendly — never throw teammates).
    - Throws AWAY from the nearest core we've seen (maximize enemy displacement).
    - Scoring weights: +10·dist_from_core², +3·throw_dist², −20·friendly_nearby
      (≤dist²=8 around landing). Chooses highest-scoring legal tile.

Public API (LauncherMixin):
    _run_launcher(ct) — main dispatch from main.run() for EntityType.LAUNCHER.

State:
    self._launcher_core_pos — (x,y) of nearest core seen; used as "throw away
                              from here" anchor. Persists across rounds once set.

cambc APIs used:
    ct.launch(bot_pos, target_pos), ct.can_launch(...), ct.get_attackable_tiles().

Interactions:
    - Does not read the local entity/terrain map (launchers don't need it).
    - Called from main.Player._run_launcher dispatch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType

if TYPE_CHECKING:
    from typing import Optional

class LauncherMixin:
    """Mixin for launcher unit: pick up enemy builder bots and throw them away."""

    _launcher_core_pos: Optional[tuple]

    def _run_launcher(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()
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

        # --- 4. Get all throwable tiles ---
        attackable = ct.get_attackable_tiles()

        # --- 5. For each enemy bot, find best throw target ---
        for bot_pos in enemy_bots:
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
                print(f"[LCH r{r} ({px},{py})] phase=launch bot=({bot_pos.x},{bot_pos.y}) target=({best_target.x},{best_target.y}) score={best_score}")
                ct.launch(bot_pos, best_target)
                return
