# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Breach mixin: priority-based targeting and firing.

The breach is a directional turret with vision r²=13, attack r²=5, 180° cone.
It deals 40 direct + 20 splash damage to the 8 surrounding tiles.
Direction is fixed at build time (no rotation).
Fires only with refined axionite (5 per shot).

Targeting priority:
    1. Enemy builder bots   (closest fireable).
    2. Enemy core            (try all 9 tiles of the 3x3).
    3. Enemy turrets         (gunner/sentinel/breach).
    4. Enemy conveyors.
    5. Enemy barriers.

Splash safety is intentionally disabled — fire on any visible enemy target.

Public API (BreachMixin):
    _run_breach(ct) — main dispatch from main.run() for EntityType.BREACH.
"""

from cambc import Controller, EntityType, Position


_ENEMY_TURRET_ETYPES = frozenset((
    EntityType.GUNNER, EntityType.SENTINEL, EntityType.BREACH,
))

_ENEMY_CONVEYOR_ETYPES = frozenset((
    EntityType.CONVEYOR, EntityType.SPLITTER,
    EntityType.ARMOURED_CONVEYOR, EntityType.BRIDGE,
))


class BreachMixin:
    """Mixin for breach turret: priority-based targeting and firing."""

    def _run_breach(self, ct: Controller):
        """Breach: scan for enemies, fire at highest-priority target.
        Cannot rotate; direction is fixed at build time."""
        my_team = ct.get_team()
        pos = ct.get_position()
        rnd = ct.get_current_round()
        print(f"BREACH [R{rnd}] at ({pos.x},{pos.y}) running, target_id={self._breach_target_id} ammo={ct.get_ammo_amount()}")

        # Stick to current target if still fireable
        if self._breach_target_id is not None:
            try:
                tp = ct.get_position(self._breach_target_id)
                print(f"BREACH [R{rnd}] locked target at ({tp.x},{tp.y}) can_fire={ct.can_fire(tp)}")
                if ct.can_fire(tp):
                    ct.fire(tp)
                    print(f"BREACH [R{rnd}] FIRED at locked ({tp.x},{tp.y})")
                    return
            except Exception as e:
                print(f"BREACH [R{rnd}] locked target lookup failed: {e}")
            self._breach_target_id = None

        # Priority 1: enemy builder bots (closest first)
        best_bot = None
        best_bot_id = None
        best_bot_dist = float('inf')
        enemy_bot_count = 0
        for uid in ct.get_nearby_units():
            if ct.get_team(uid) != my_team:
                enemy_bot_count += 1
                epos = ct.get_position(uid)
                d = pos.distance_squared(epos)
                cf = ct.can_fire(epos)
                print(f"BREACH [R{rnd}] enemy bot uid={uid} at ({epos.x},{epos.y}) d2={d} can_fire={cf}")
                if d < best_bot_dist and cf:
                    best_bot_dist = d
                    best_bot = epos
                    best_bot_id = uid
        print(f"BREACH [R{rnd}] saw {enemy_bot_count} enemy bots, best_fireable={best_bot}")

        if best_bot is not None:
            self._breach_target_id = best_bot_id
            ct.fire(best_bot)
            print(f"BREACH [R{rnd}] FIRED at bot ({best_bot.x},{best_bot.y})")
            return

        # Classify buildings: core, turrets, conveyors, barriers
        best_core = None
        best_core_id = None
        best_core_dist = float('inf')
        best_turret = None
        best_turret_id = None
        best_turret_dist = float('inf')
        best_conveyor = None
        best_conveyor_id = None
        best_conveyor_dist = float('inf')
        best_barrier = None
        best_barrier_id = None
        best_barrier_dist = float('inf')
        for bid in ct.get_nearby_buildings():
            if ct.get_team(bid) != my_team:
                etype = ct.get_entity_type(bid)
                epos = ct.get_position(bid)
                d = pos.distance_squared(epos)
                if etype == EntityType.CORE:
                    if d < best_core_dist:
                        best_core_dist = d
                        best_core = epos
                        best_core_id = bid
                elif etype in _ENEMY_TURRET_ETYPES:
                    if d < best_turret_dist:
                        best_turret_dist = d
                        best_turret = epos
                        best_turret_id = bid
                elif etype in _ENEMY_CONVEYOR_ETYPES:
                    if d < best_conveyor_dist:
                        best_conveyor_dist = d
                        best_conveyor = epos
                        best_conveyor_id = bid
                elif etype == EntityType.BARRIER:
                    if d < best_barrier_dist:
                        best_barrier_dist = d
                        best_barrier = epos
                        best_barrier_id = bid

        print(f"BREACH [R{rnd}] buildings: core={best_core} turret={best_turret} conv={best_conveyor} barrier={best_barrier}")

        # Priority 2: enemy core (try all 9 tiles of 3x3)
        if best_core is not None:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    tile = Position(best_core.x + dx, best_core.y + dy)
                    if ct.can_fire(tile):
                        self._breach_target_id = best_core_id
                        ct.fire(tile)
                        print(f"BREACH [R{rnd}] FIRED at core tile ({tile.x},{tile.y})")
                        return

        # Priority 3: enemy turrets
        if best_turret is not None and ct.can_fire(best_turret):
            self._breach_target_id = best_turret_id
            ct.fire(best_turret)
            print(f"BREACH [R{rnd}] FIRED at turret ({best_turret.x},{best_turret.y})")
            return

        # Priority 4: enemy conveyors
        if best_conveyor is not None and ct.can_fire(best_conveyor):
            self._breach_target_id = best_conveyor_id
            ct.fire(best_conveyor)
            print(f"BREACH [R{rnd}] FIRED at conveyor ({best_conveyor.x},{best_conveyor.y})")
            return

        # Priority 5: enemy barriers
        if best_barrier is not None and ct.can_fire(best_barrier):
            self._breach_target_id = best_barrier_id
            ct.fire(best_barrier)
            print(f"BREACH [R{rnd}] FIRED at barrier ({best_barrier.x},{best_barrier.y})")
            return

        print(f"BREACH [R{rnd}] NO FIRE - no valid target")
