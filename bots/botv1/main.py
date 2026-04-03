"""Bot v1 — role-based bot with fixed bulletin-board marker.

The core reserves one tile ("bulletin board") to the WEST (left) of its
footprint.  Every spawn turn the core writes the new bot's ROLE to that
marker.  Bots read it on their first run() and store their role.

Marker encoding (2 bits of the u32 value):
  1 = harvester builder
  2 = attacker
  3 = defender
  0 = idle (no spawn this turn)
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
# Bulletin-board tile selection
# ---------------------------------------------------------------------------

def _pick_bulletin_tile(core_pos: Position, ct: Controller) -> Position:
    """Pick the bulletin tile — west of core, with fallbacks.

    Both core and bots call this with the same core_pos so they always agree.
    Prefers west; falls back east / north / south if tile is wall or ore.
    """
    candidates = [
        Position(core_pos.x - 2, core_pos.y),   # west  (primary — "left")
        Position(core_pos.x + 2, core_pos.y),   # east
        Position(core_pos.x, core_pos.y - 2),   # north
        Position(core_pos.x, core_pos.y + 2),   # south
    ]
    for pos in candidates:
        env = ct.get_tile_env(pos)
        if env == Environment.EMPTY:
            return pos
    return candidates[0]


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------

class Player:
    def __init__(self):
        self.entity_type = None
        self.core_pos = None
        self.bulletin_tile = None

        # --- Core-only ---
        self.spawn_order = []
        self.num_spawned = 0

        # --- Bot-only ---
        self.role = None
        self.forbidden_tiles = set()

    # ------------------------------------------------------------------
    # One-time init
    # ------------------------------------------------------------------

    def _init_core(self, ct: Controller):
        self.core_pos = ct.get_position()
        self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)

        # Spawn order: random cardinal first, its opposite, remaining two, then diags
        first = random.choice(CARDINALS)
        second = first.opposite()
        rest = [d for d in CARDINALS if d not in (first, second)]
        random.shuffle(rest)
        diags = list(DIAGONALS)
        random.shuffle(diags)
        self.spawn_order = [first, second] + rest + diags

    def _init_bot(self, ct: Controller):
        my_team = ct.get_team()
        for eid in ct.get_nearby_units():
            if (ct.get_entity_type(eid) == EntityType.CORE
                    and ct.get_team(eid) == my_team):
                self.core_pos = ct.get_position(eid)
                break

        if self.core_pos is not None:
            self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)
            self.forbidden_tiles.add(
                (self.bulletin_tile.x, self.bulletin_tile.y)
            )

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def run(self, ct: Controller) -> None:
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
    #  CORE
    # ==================================================================

    def _decide_role(self, ct: Controller) -> int:
        ti, _ax = ct.get_global_resources()
        if ti < 2000:
            return ROLE_HARVESTER
        return ROLE_ATTACKER

    def _pick_spawn_direction(self, ct: Controller):
        """Next available spawn direction, or None."""
        idx = self.num_spawned % len(self.spawn_order)
        preferred = self.spawn_order[idx]
        if ct.can_spawn(self.core_pos.add(preferred)):
            return preferred
        for d in self.spawn_order:
            if ct.can_spawn(self.core_pos.add(d)):
                return d
        return None

    def _run_core(self, ct: Controller):
        can_act = ct.get_action_cooldown() == 0
        spawn_dir = self._pick_spawn_direction(ct) if can_act else None

        if spawn_dir is not None:
            role = self._decide_role(ct)

            # Write role to bulletin BEFORE spawning so bot reads it same round
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, role)

            ct.spawn_builder(self.core_pos.add(spawn_dir))
            self.num_spawned += 1
        else:
            # Idle — clear bulletin
            if ct.can_place_marker(self.bulletin_tile):
                ct.place_marker(self.bulletin_tile, 0)

    # ==================================================================
    #  BOT
    # ==================================================================

    def _run_bot(self, ct: Controller):
        # Read bulletin once on first run
        if self.role is None:
            self._read_bulletin(ct)

        if self.role == ROLE_HARVESTER:
            self._run_harvester(ct)
        elif self.role == ROLE_ATTACKER:
            self._run_attacker(ct)
        elif self.role == ROLE_DEFENDER:
            self._run_defender(ct)

    # ------------------------------------------------------------------
    # Bulletin reading
    # ------------------------------------------------------------------

    def _read_bulletin(self, ct: Controller):
        """Read the bulletin-board marker to learn role."""
        if self.bulletin_tile is not None and ct.is_in_vision(self.bulletin_tile):
            bid = ct.get_tile_building_id(self.bulletin_tile)
            if bid is not None:
                if (ct.get_entity_type(bid) == EntityType.MARKER
                        and ct.get_team(bid) == ct.get_team()):
                    value = ct.get_marker_value(bid)
                    if value in VALID_ROLES:
                        self.role = value
                        return

        # Fallback — no readable bulletin
        self.role = ROLE_HARVESTER

    # ------------------------------------------------------------------
    # Role behaviors (stubs)
    # ------------------------------------------------------------------

    def _run_harvester(self, ct: Controller):
        move_dir = Direction.NORTH 
        move_pos = ct.get_position().add(move_dir)
        # we need to place a conveyor or road to stand on, before we can move onto a tile
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _run_attacker(self, ct: Controller):
        move_dir = Direction.SOUTH 
        move_pos = ct.get_position().add(move_dir)
        # we need to place a conveyor or road to stand on, before we can move onto a tile
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _run_defender(self, ct: Controller):
        move_dir = Direction.EAST 
        move_pos = ct.get_position().add(move_dir)
        # we need to place a conveyor or road to stand on, before we can move onto a tile
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)

    def _random_walk(self, ct: Controller):
        """Simple random walk — placeholder for real role logic."""
        move_dir = random.choice(DIRECTIONS)
        move_pos = ct.get_position().add(move_dir)
        if ct.can_build_road(move_pos):
            ct.build_road(move_pos)
        if ct.can_move(move_dir):
            ct.move(move_dir)
