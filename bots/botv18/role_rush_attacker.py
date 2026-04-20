# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — RushAttacker mixin: scouts until enemy core is identified, then attacks.

Role tag: `RU`. Spawned first at match start (see role_core.py's _refresh_spawn_queue).

Phases (self._ru_phase):
    "scouting"  — Reuses ScoutMixin helpers (scan + validate symmetry, travel
                  toward predicted enemy core). Unlike the real scout, it does
                  NOT return to the bulletin to report; it just notes the
                  enemy core position and transitions.
    "attacking" — TODO stub. Real rush-attack behavior will be filled in later.

We pre-run `_scout_scan_for_enemy_core` + `_scout_validate_symmetry` *before*
delegating to `_run_scout` so we catch the "symmetry found" transition before
the scout's own branch runs `_scout_return_and_report` (which would overwrite
the bulletin marker — not our job).
"""

from __future__ import annotations

from cambc import Controller


class RushAttackerMixin:
    """Rush attacker role — scout-first, then attack (attack phase TODO)."""

    def _run_rush_attacker(self, ct: Controller):
        pos = ct.get_position()
        px, py = pos.x, pos.y
        r = ct.get_current_round()

        if not getattr(self, "_ru_logged_init", False):
            print(f"[RU r{r} ({px},{py})] rush attacker spawned, phase={self._ru_phase}")
            self._ru_logged_init = True

        if self._ru_phase == "scouting":
            # Seed predicted enemy core on first run.
            if self._scout_enemy_core is None:
                self._scout_compute_enemy_core(ct)

            # Scan + validate ourselves so we intercept the symmetry-found
            # transition before _run_scout can enter its return-and-report branch.
            if self._scout_found_symmetry is None:
                self._scout_scan_for_enemy_core(ct)
            if self._scout_found_symmetry is None:
                self._scout_validate_symmetry(ct)

            if self._scout_found_symmetry is not None:
                self._ru_phase = "attacking"
                self.known_symmetry = self._scout_found_symmetry
                self._ensure_enemy_core(ct)
                ecx, ecy = self.enemy_core_pos if self.enemy_core_pos is not None else (None, None)
                print(f"[RU r{r} ({px},{py})] phase=scouting->attacking "
                      f"sym={self._scout_found_symmetry} enemy_core=({ecx},{ecy})")
                return

            print(f"[RU r{r} ({px},{py})] phase=scouting sym_assumed={self._scout_assumed_sym} "
                  f"remaining={self._scout_sym_attempts} predicted_core={self._scout_enemy_core}")
            # Still scouting — delegate movement/goal logic to the scout mixin.
            self._run_scout(ct)
            return

        if self._ru_phase == "attacking":
            # TODO: real rush-attack behavior.
            print(f"[RU r{r} ({px},{py})] phase=attacking (stub)")
            return
