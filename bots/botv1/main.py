"""Bot v1 — role-based bot with marker communication.

Core spawns builder bots and assigns roles via markers.
Each bot reads its role marker on its first turn, cleans it up, and exits the core.

Roles: 1 = harvester builder, 2 = attacker, 3 = defender (future).
"""

import random

from cambc import Controller, Direction, EntityType, Environment, Position

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DIRECTIONS = [d for d in Direction if d != Direction.CENTRE]
CARDINALS = [Direction.NORTH, Direction.EAST, Direction.SOUTH, Direction.WEST]
DIAGONALS = [
    Direction.NORTHEAST,
    Direction.SOUTHEAST,
    Direction.SOUTHWEST,
    Direction.NORTHWEST,
]

ROLE_HARVESTER = 1
ROLE_ATTACKER = 2
ROLE_DEFENDER = 3
VALID_ROLES = (ROLE_HARVESTER, ROLE_ATTACKER, ROLE_DEFENDER)


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------

class Player:
    def __init__(self):
        # Set once on first run()
        self.entity_type = None
        self.core_pos = None  # center tile of allied core

        # --- Core-only state ---
        self.spawn_order = []   # pre-built list of 8 directions
        self.num_spawned = 0

        # --- Bot-only state ---
        self.role = None            # int: 1, 2, or 3
        self.marker_pos = None      # tile of the role marker (until cleaned up)
        self.exiting_core = True    # True until the bot has left the core footprint

    # ------------------------------------------------------------------
    # Initialization helpers (called once, on first run)
    # ------------------------------------------------------------------

    def _init_core(self, ct: Controller):
        self.core_pos = ct.get_position()  # center of 3×3

        # Spawn order per strategy: random cardinal, its opposite, then the
        # other two cardinals shuffled, followed by shuffled diagonals.
        first = random.choice(CARDINALS)
        second = first.opposite()
        rest = [d for d in CARDINALS if d not in (first, second)]
        random.shuffle(rest)

        diags = list(DIAGONALS)
        random.shuffle(diags)

        self.spawn_order = [first, second] + rest + diags  # length 8

    def _init_bot(self, ct: Controller):
        # Bot spawns on a core tile.  Locate the allied core so we can
        # record its center (needed for outward-direction calculations).
        my_team = ct.get_team()
        for eid in ct.get_nearby_units():
            if (ct.get_entity_type(eid) == EntityType.CORE
                    and ct.get_team(eid) == my_team):
                self.core_pos = ct.get_position(eid)
                return

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    def run(self, ct: Controller) -> None:
        # One-time init on first call
        if self.entity_type is None:
            self.entity_type = ct.get_entity_type()
            if self.entity_type == EntityType.CORE:
                self._init_core(ct)
            elif self.entity_type == EntityType.BUILDER_BOT:
                self._init_bot(ct)

        if self.entity_type == EntityType.CORE:
            self._run_core(ct)
        elif self.entity_type == EntityType.BUILDER_BOT:
            self._run_bot(ct)

    # ==================================================================
    #  CORE LOGIC
    # ==================================================================

    def _decide_role(self, ct: Controller) -> int:
        ti, _ax = ct.get_global_resources()
        if ti < 2000:
            return ROLE_HARVESTER
        return ROLE_ATTACKER

    def _pick_spawn_direction(self, ct: Controller):
        """Return the best available spawn direction, or None."""
        # Preferred: next in the pre-built order (wraps around after 8)
        idx = self.num_spawned % len(self.spawn_order)
        preferred = self.spawn_order[idx]
        if ct.can_spawn(self.core_pos.add(preferred)):
            return preferred

        # Fallback: first available in spawn_order
        for d in self.spawn_order:
            if ct.can_spawn(self.core_pos.add(d)):
                return d
        return None

    def _run_core(self, ct: Controller):
        if ct.get_action_cooldown() > 0:
            return

        # --- Pick spawn direction & tile ---
        spawn_dir = self._pick_spawn_direction(ct)
        if spawn_dir is None:
            return  # every tile blocked

        spawn_tile = self.core_pos.add(spawn_dir)
        role = self._decide_role(ct)

        # --- Place role marker on the "mailbox" tile ---
        # Primary mailbox: one step further in spawn_dir (just outside core).
        # This is the tile the bot will road-over and step onto to exit.
        mailbox = spawn_tile.add(spawn_dir)
        placed = ct.can_place_marker(mailbox)
        if placed:
            ct.place_marker(mailbox, role)
        else:
            # Mailbox occupied (road from a previous bot).  Try other tiles
            # adjacent to the spawn tile that sit outside the core footprint
            # (distance² > 2 from core center).
            for d in DIRECTIONS:
                alt = spawn_tile.add(d)
                if (alt.distance_squared(self.core_pos) > 2
                        and ct.can_place_marker(alt)):
                    ct.place_marker(alt, role)
                    placed = True
                    break
            # If still not placed the bot will default to ROLE_HARVESTER.

        # --- Spawn the bot ---
        ct.spawn_builder(spawn_tile)
        self.num_spawned += 1

    # ==================================================================
    #  BOT LOGIC
    # ==================================================================

    def _run_bot(self, ct: Controller):
        # Phase 1: read role marker and leave the core
        if self.exiting_core:
            self._phase_exit_core(ct)
            return

        # Phase 2: role-specific behaviour
        if self.role == ROLE_HARVESTER:
            self._run_harvester(ct)
        elif self.role == ROLE_ATTACKER:
            self._run_attacker(ct)
        elif self.role == ROLE_DEFENDER:
            self._run_defender(ct)

    # ------------------------------------------------------------------
    # Phase 1 — Read marker → clean up → walk off the core
    # ------------------------------------------------------------------

    def _phase_exit_core(self, ct: Controller):
        my_pos = ct.get_position()

        # --- A: Read the role marker (once) ---
        if self.role is None:
            self._read_role_marker(ct)
            # Role is now set (or defaulted to HARVESTER).

        # --- B: Destroy marker by building a road over it ---
        if self.marker_pos is not None:
            if ct.can_build_road(self.marker_pos):
                ct.build_road(self.marker_pos)  # overwrites marker
                self.marker_pos = None
            else:
                # Can't build yet (action cooldown or insufficient Ti).
                # Role is already stored — just wait for next turn.
                return

        # --- C: Move outward off the core ---
        if ct.get_move_cooldown() > 0:
            return

        outward = self._outward_from_core(my_pos)
        target = my_pos.add(outward)

        # Ensure the target tile is walkable
        if not ct.is_tile_passable(target):
            if ct.get_action_cooldown() == 0 and ct.can_build_road(target):
                ct.build_road(target)
            else:
                return  # wait for next turn

        if ct.can_move(outward):
            ct.move(outward)
            my_pos = ct.get_position()

        # --- D: Check if we've cleared the core footprint ---
        if my_pos.distance_squared(self.core_pos) > 2:
            self.exiting_core = False

    def _outward_from_core(self, my_pos: Position) -> Direction:
        """Cardinal/diagonal direction from core center through my_pos."""
        d = self.core_pos.direction_to(my_pos)
        if d == Direction.CENTRE:
            # Bot is exactly on the core center — pick a random cardinal
            d = random.choice(CARDINALS)
        return d

    def _read_role_marker(self, ct: Controller):
        """Scan adjacent tiles for a friendly role marker and store the role."""
        my_pos = ct.get_position()
        my_team = ct.get_team()

        for d in DIRECTIONS:
            adj = my_pos.add(d)
            bid = ct.get_tile_building_id(adj)
            if bid is None:
                continue
            if ct.get_entity_type(bid) != EntityType.MARKER:
                continue
            if ct.get_team(bid) != my_team:
                continue
            value = ct.get_marker_value(bid)
            if value in VALID_ROLES:
                self.role = value
                self.marker_pos = adj
                return

        # No valid marker found — safe default
        self.role = ROLE_HARVESTER

    # ------------------------------------------------------------------
    # Phase 2 — Role behaviours (stubs for now)
    # ------------------------------------------------------------------

    def _run_harvester(self, ct: Controller):
        pass  # TODO: Problem 2 — explore, seek ore, build harvester, conveyors

    def _run_attacker(self, ct: Controller):
        pass  # TODO: Problem 3 — seek and disrupt enemy

    def _run_defender(self, ct: Controller):
        pass  # TODO: future role
