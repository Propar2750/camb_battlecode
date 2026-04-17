# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v11 — Bulletin-board tile selection and reading."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cambc import Controller, EntityType, Environment, Position

from constants import VALID_ROLES, ROLE_HARVESTER, ROLE_FOUNDRY_BUILDER


def encode_marker(role: int, symmetry: int = 0, task: int = 0, ring_index: int = 0) -> int:
    """Pack a bulletin marker value.
    bits 0-3: role, bits 4-5: symmetry, bit 6: task mode, bits 7-10: ring index."""
    return (role & 0b1111) | ((symmetry & 0b11) << 4) | ((task & 0b1) << 6) | ((ring_index & 0b1111) << 7)


def decode_marker(value: int):
    """Return (role, symmetry, task, ring_index) from a bulletin marker value."""
    role = value & 0b1111
    sym = (value >> 4) & 0b11
    task = (value >> 6) & 0b1
    ring_index = (value >> 7) & 0b1111
    return role, sym, task, ring_index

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
        env = ct.get_tile_env(pos)
        if env != Environment.EMPTY:
            continue
        # Skip tiles occupied by enemy buildings (e.g., road built over our marker)
        bid = ct.get_tile_building_id(pos)
        if bid is not None and ct.get_team(bid) != my_team:
            continue
        if is_core and not ct.can_place_marker(pos):
            continue
        return pos
    # fallback: first in-bounds candidate that core can place on (even on ore)
    for pos in all_candidates:
        if not (0 <= pos.x < map_w and 0 <= pos.y < map_h):
            continue
        bid = ct.get_tile_building_id(pos)
        if bid is not None and ct.get_team(bid) != my_team:
            continue
        if is_core and not ct.can_place_marker(pos):
            continue
        return pos
    return corner_candidates[0]


class BulletinMixin:
    """Mixin for reading the bulletin-board marker."""

    bulletin_tile: Optional[Position]
    known_symmetry: int
    enemy_core_pos: Optional[tuple]
    role: int
    _fb_task_mode: int
    _fb_ring_index: int

    def _read_bulletin(self, ct: Controller):
        """Read the bulletin-board marker to learn role, symmetry, and (for
        foundry-builders) task mode + ring-tile index.
        Encoding: see encode_marker()."""
        import sys
        rnd = ct.get_current_round()
        if self.bulletin_tile is None:
            self.role = ROLE_HARVESTER
            return
        if not ct.is_in_vision(self.bulletin_tile):
            self.role = ROLE_HARVESTER
            return
        bid = ct.get_tile_building_id(self.bulletin_tile)
        if bid is None:
            self.role = ROLE_HARVESTER
            return
        etype = ct.get_entity_type(bid)
        team_match = ct.get_team(bid) == ct.get_team()
        if etype != EntityType.MARKER:
            self.role = ROLE_HARVESTER
            return
        if not team_match:
            self.role = ROLE_HARVESTER
            return
        value = ct.get_marker_value(bid)
        role, sym, task, ring_index = decode_marker(value)
        if sym != 0:
            self.known_symmetry = sym
            self._ensure_enemy_core(ct)
        if role in VALID_ROLES:
            self.role = role
            if role == ROLE_FOUNDRY_BUILDER:
                self._fb_task_mode = task
                self._fb_ring_index = ring_index
            return

        # Fallback — no readable bulletin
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
        sym = (value >> 4) & 0b11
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
        if (value >> 4) & 0b11 != 0:
            return  # already has symmetry
        # Preserve all other bits (role + foundry task/ring) — only fill symmetry bits 4-5.
        new_value = (value & ~0b110000) | ((self.known_symmetry & 0b11) << 4)
        if ct.can_place_marker(self.bulletin_tile):
            ct.place_marker(self.bulletin_tile, new_value)
