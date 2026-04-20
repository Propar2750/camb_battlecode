# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — RushAttacker mixin: stub role spawned at match start.

Role tag: `RU`. Spawned before initial harvesters (see role_core.py's
_refresh_spawn_queue). Intended to rush the enemy half early to disrupt
opening economy before the enemy has turrets/defenders.

Currently a LOGIC STUB — just logs and idles. Fill in behavior in
`_run_rush_attacker`.
"""

from __future__ import annotations

from cambc import Controller


class RushAttackerMixin:
    """Rush attacker role — stub."""

    def _run_rush_attacker(self, ct: Controller):
        pos = ct.get_position()
        r = ct.get_current_round()
        if not getattr(self, "_ru_logged_init", False):
            print(f"[RU r{r} ({pos.x},{pos.y})] rush attacker spawned (stub)")
            self._ru_logged_init = True
        # TODO: implement rush attack behavior.
