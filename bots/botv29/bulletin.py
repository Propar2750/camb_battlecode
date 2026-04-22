# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — Bulletin-board tile selection and marker decode.

The "bulletin" is a single tile near our core where the core places a MARKER
entity encoding the role and symmetry for each newly spawned bot. Since each
Player instance has no shared memory, this is the only communication channel
from core -> spawned bot, and from scout -> rest of the team.

Public API:
    _pick_bulletin_tile(core_pos, ct) — standalone function (NOT a mixin method)
        called by both core (`_init_core`) and bots (`_init_bot`). Both pass the
        same core_pos so they deterministically agree on which tile is the
        bulletin. Prefers far-diagonal backside tiles (dist²=8, edge of core
        action radius, away from enemy), with fallbacks through cardinal dist-2,
        close diagonals, and knight-offset positions. When called by the core,
        also validates `ct.can_place_marker()`; bots skip that check.

    BulletinMixin — provides three methods used by bots:
        _read_bulletin(ct)      — one-shot role+symmetry decode on spawn; falls
                                  back to ROLE_HARVESTER if marker absent/invalid.
        _refresh_symmetry(ct)   — called each round from main._run_bot until
                                  known_symmetry != 0; picks up updates from scout.
        _try_propagate_symmetry(ct) — if this bot knows symmetry but the marker
                                  still has symmetry=0, rewrite the marker with
                                  the symmetry bits ORed in (keeping the role
                                  bits intact) so future spawns learn it too.

Encoding (repeated here because it's load-bearing):
    value = (symmetry << 5) | role
    bits 0-4: role code 1-31 (VALID_ROLES) or 0 for scout symmetry report
    bits 5-6: symmetry 0=unknown, 1=SYM_ROTATION, 2=SYM_VERTICAL, 3=SYM_HORIZONTAL

State touched: self.bulletin_tile (set once in _init_bot), self.role,
    self.known_symmetry, self.enemy_core_pos (set via _ensure_enemy_core from
    SharedBotMixin when symmetry is first read).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Environment, Position

from constants import VALID_ROLES, ROLE_HARVESTER, BULLETIN_ROLE_MASK, BULLETIN_SYM_SHIFT, BULLETIN_SYM_MASK

if TYPE_CHECKING:
    from typing import Optional


def _pick_bulletin_tile(core_pos: Position, ct: Controller) -> Position:
    """Pick the bulletin tile — far diagonal backside of core (away from enemy).

    Both core and bots call this with the same core_pos so they always agree.
    Uses distance-2 diagonals (dist_sq=8, edge of core action radius) to keep
    the marker far from the frontline. When called by core, also validates
    can_place_marker; bots skip that check since their action radius differs.
    """
    map_w = ct.get_map_width()
    map_h = ct.get_map_height()
    cx, cy = core_pos.x, core_pos.y
    is_core = ct.get_entity_type() == EntityType.CORE

    # Direction away from enemy (toward our corner)
    dx = -1 if cx <= (map_w - 1) / 2 else 1
    dy = -1 if cy <= (map_h - 1) / 2 else 1

    # Far diagonals (distance 2 on each axis, dist_sq=8) — best backside first
    corner_candidates = [
        Position(cx + 2 * dx, cy + 2 * dy),   # backside corner (best)
        Position(cx + 2 * dx, cy - 2 * dy),   # same x-side, wrong y
        Position(cx - 2 * dx, cy + 2 * dy),   # same y-side, wrong x
        Position(cx - 2 * dx, cy - 2 * dy),   # opposite corner (worst)
    ]

    # Edge candidates — cardinal distance-2, then close diagonals (dist_sq≤5)
    edge_candidates = [
        Position(cx + 2 * dx, cy),             # cardinal along x
        Position(cx, cy + 2 * dy),             # cardinal along y
        Position(cx - 2 * dx, cy),             # cardinal opposite x
        Position(cx, cy - 2 * dy),             # cardinal opposite y
        Position(cx + dx, cy + dy),            # close diagonal backside
        Position(cx + dx, cy - dy),
        Position(cx - dx, cy + dy),
        Position(cx - dx, cy - dy),
        Position(cx + 2 * dx, cy + dy),        # knight-like positions
        Position(cx + dx, cy + 2 * dy),
        Position(cx - 2 * dx, cy + dy),
        Position(cx - dx, cy + 2 * dy),
        Position(cx + 2 * dx, cy - dy),
        Position(cx + dx, cy - 2 * dy),
        Position(cx - 2 * dx, cy - dy),
        Position(cx - dx, cy - 2 * dy),
    ]

    all_candidates = corner_candidates + edge_candidates

    my_team = ct.get_team()
    for pos in all_candidates:
        if pos.x < 0 or pos.x >= map_w or pos.y < 0 or pos.y >= map_h:
            continue
        # Bots may be spawned far enough from the core that some candidate
        # tiles are outside their r²=20 vision. Trust the core's deterministic
        # choice for out-of-vision tiles rather than probing (which would raise).
        in_vis = ct.is_in_vision(pos)
        if in_vis:
            env = ct.get_tile_env(pos)
            if env != Environment.EMPTY:
                continue
            # Skip tiles occupied by enemy buildings (e.g., road built over our marker)
            bid = ct.get_tile_building_id(pos)
            if bid is not None and ct.get_team(bid) != my_team:
                continue
        if is_core and not ct.can_place_marker(pos):
            continue
        _cur = ct.get_position()
        print(f"[BUL r{ct.get_current_round()} ({_cur.x},{_cur.y})] bulletin_tile picked=({pos.x},{pos.y}) core=({cx},{cy}) is_core={is_core}")
        return pos
    # fallback: first in-bounds candidate that core can place on (even on ore)
    for pos in all_candidates:
        if not (0 <= pos.x < map_w and 0 <= pos.y < map_h):
            continue
        if ct.is_in_vision(pos):
            bid = ct.get_tile_building_id(pos)
            if bid is not None and ct.get_team(bid) != my_team:
                continue
        if is_core and not ct.can_place_marker(pos):
            continue
        return pos
    return corner_candidates[0]


class BulletinMixin:
    """Mixin for reading/updating the bulletin-board marker.

    State used:
        self.bulletin_tile (Position | None) — set once in _init_bot/_init_core.
        self.role (int | None) — written on first successful read.
        self.known_symmetry (int) — written when symmetry bits are non-zero.
        self.enemy_core_pos — set via _ensure_enemy_core() when symmetry is learned.

    Interactions:
        - Called from main.Player._init_bot (once) and main.Player._run_bot
          (every round) to refresh symmetry and propagate it into the marker.
        - Core (role_core.py) writes the marker via ct.place_marker() right
          before spawning each bot.
    """

    bulletin_tile: Optional[Position]
    known_symmetry: int
    enemy_core_pos: Optional[tuple]
    role: int

    def _read_bulletin(self, ct: Controller):
        """Read the bulletin-board marker to learn role and symmetry.
        Encoding: (symmetry << 5) | role.  Bits 0-4 = role, bits 5-6 = symmetry."""
        import sys
        rnd = ct.get_current_round()
        if self.bulletin_tile is None:
            #print(f"BULLETIN [R{rnd}] FAIL: bulletin_tile is None", file=sys.stderr)
            self.role = ROLE_HARVESTER
            return
        if not ct.is_in_vision(self.bulletin_tile):
            #print(f"BULLETIN [R{rnd}] FAIL: bulletin ({self.bulletin_tile.x},{self.bulletin_tile.y}) not in vision", file=sys.stderr)
            self.role = ROLE_HARVESTER
            return
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is None:
            #print(f"BULLETIN [R{rnd}] FAIL: no building on bulletin tile ({self.bulletin_tile.x},{self.bulletin_tile.y})", file=sys.stderr)
            self.role = ROLE_HARVESTER
            return
        etype = ct.get_entity_type(bid)
        team_match = ct.get_team(bid) == ct.get_team()
        if etype != EntityType.MARKER:
            #print(f"BULLETIN [R{rnd}] FAIL: building on bulletin is {etype}, not MARKER", file=sys.stderr)
            self.role = ROLE_HARVESTER
            return
        if not team_match:
            #print(f"BULLETIN [R{rnd}] FAIL: marker on bulletin is enemy team", file=sys.stderr)
            self.role = ROLE_HARVESTER
            return
        value = ct.get_marker_value(bid)
        role = value & BULLETIN_ROLE_MASK
        sym = (value >> BULLETIN_SYM_SHIFT) & BULLETIN_SYM_MASK
        #print(f"BULLETIN [R{rnd}] READ: value={value} role={role} sym={sym}", file=sys.stderr)
        if sym != 0:
            self.known_symmetry = sym
            self._ensure_enemy_core(ct)
        if role in VALID_ROLES:
            if not getattr(self, '_bulletin_read_logged', False):
                _pos = ct.get_position()
                print(f"[BUL r{ct.get_current_round()} ({_pos.x},{_pos.y})] decoded role={role} sym={sym} val={value}")
                self._bulletin_read_logged = True
            self.role = role
            return

        # Fallback — no readable bulletin
        #print(f"BULLETIN [R{rnd}] FAIL: role={role} not in VALID_ROLES, defaulting to HARVESTER", file=sys.stderr)
        self.role = ROLE_HARVESTER

    def _refresh_symmetry(self, ct: Controller):
        """Re-read bulletin to pick up symmetry updates from scouts."""
        if self.known_symmetry != 0:
            return
        if self.bulletin_tile is None or not ct.is_in_vision(self.bulletin_tile):
            return
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is None:
            return
        if ct.get_entity_type(bid) != EntityType.MARKER or ct.get_team(bid) != ct.get_team():
            return
        value = ct.get_marker_value(bid)
        sym = (value >> BULLETIN_SYM_SHIFT) & BULLETIN_SYM_MASK
        if sym != 0:
            self.known_symmetry = sym
            self._ensure_enemy_core(ct)

    def _try_propagate_symmetry(self, ct: Controller):
        """If we know symmetry and the bulletin marker doesn't, rewrite it with symmetry bits."""
        if self.known_symmetry == 0 or self.bulletin_tile is None:
            return
        if not ct.is_in_vision(self.bulletin_tile):
            return
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is None:
            return
        if ct.get_entity_type(bid) != EntityType.MARKER or ct.get_team(bid) != ct.get_team():
            return
        value = ct.get_marker_value(bid)
        if (value >> BULLETIN_SYM_SHIFT) & BULLETIN_SYM_MASK != 0:
            return  # already has symmetry
        new_value = (self.known_symmetry << BULLETIN_SYM_SHIFT) | (value & BULLETIN_ROLE_MASK)
        if ct.can_place_marker(self.bulletin_tile):
            ct.place_marker(self.bulletin_tile, new_value)
