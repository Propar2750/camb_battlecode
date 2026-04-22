# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false

"""Bot v18 — Main entry point. Player class with mixin-based role architecture.

This is the single entry point the Battlecode engine instantiates per unit. Each
unit (core, builder bot, gunner, sentinel, launcher) gets its own Player instance;
there is NO shared state between units — inter-unit communication happens entirely
through markers on the bulletin tile (see bulletin.py).

Architecture:
    Player composes ~22 mixins via MRO (see class definition below). Later mixins
    win on method conflicts — DO NOT reorder lightly. Each role is implemented in
    its own mixin file (role_*.py); a mixin provides the `_run_<role>(ct)` method
    plus private helpers prefixed with a role-specific tag (`_atk_*`, `_afol_*`,
    `_odef_*`, `_ra_*`, `_ob_*`, `_fb_*`, `_mg_*`, `_ca_*`, `_oatk_*`, etc.).

Dispatch flow (run() method):
    1. On first call, read entity type; route to `_init_core()` or `_init_bot()`.
    2. Every call, refresh the local map (terrain/entity/temp_entity layers).
    3. Route by EntityType to `_run_core`, `_run_bot`, `_run_gunner`,
       `_run_sentinel`, or `_run_launcher`.
    4. `_run_bot()` reads the bulletin marker once (in `_init_bot`) to learn its
       role code, then branches to the corresponding `_run_<role>` method. It
       also drives self-heal (HP<=18), symmetry refresh, and debug overlays.

State layout in __init__:
    The __init__ groups state fields by role owner. See the inline `# ---` section
    comments for the per-role breakdown. Globally-read state (core_pos, my_team,
    entity_map, bulletin_tile, role, known_symmetry, enemy_core_pos) is mutated
    by multiple mixins; role-specific state is prefixed with the role tag and
    only touched by that role's mixin.

Debug:
    - Per-role colored dot on bot position each round.
    - Colored line from bot to self.goal (or self._debug_goal set by the role).
    - Debug prints go to stderr via `from pathfinding import dbg`.
"""

from cambc import Controller, EntityType, Position

from constants import (
    ROLE_HARVESTER, ROLE_ATTACKER, ROLE_DEFENDER, ROLE_SCOUT,
    ROLE_HARVESTER_AX, ROLE_FOUNDRY_BUILDER, ROLE_MARKER_GUARD,
    ROLE_OFFENSIVE_DEFENSE, ROLE_RANDOM_ATTACK,
    ROLE_ATTACK_AMBUSH, ROLE_ATTACK_SUPPORT, ROLE_CONVEYOR_ATTACK, ROLE_ATTACK_OUTER,
    ROLE_ORE_BLOCKER, ROLE_AX_CONVEYOR, ROLE_AX_ATTACK, ROLE_CONVEYOR_PATROL,
    ROLE_RUSH_ATTACKER,
    SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL,
    AXC_EXPLORE_INITIAL_RADIUS,
)
from bulletin import _pick_bulletin_tile, BulletinMixin
from local_map import LocalMapMixin
from navigation import NavigationMixin
from shared import SharedBotMixin
from role_core import CoreMixin
from role_harvester import HarvesterMixin
from role_harvester_ax import HarvesterAxMixin
from role_attacker import AttackerMixin
from role_scout import ScoutMixin
from role_foundry import FoundryBuilderMixin
from role_guard import MarkerGuardMixin
from role_gunner import GunnerMixin
from role_defender import DefenderMixin
from role_offensive_defense import OffensiveDefenseMixin
from role_sentinel import SentinelMixin
from role_random_attack import RandomAttackMixin
from role_attack_follower import AttackFollowerMixin
from role_conveyor_attack import ConveyorAttackMixin
from role_outer_attacker import OuterAttackerMixin
from role_ore_blocker import OreBlockerMixin
from role_ax_conveyor import AxConveyorMixin
from role_ax_attack import AxAttackMixin
from role_conveyor_patrol import ConveyorPatrolMixin
from role_rush_attacker import RushAttackerMixin
from role_launcher import LauncherMixin
from role_breach import BreachMixin
from flow_measure import FlowMeasureMixin


class Player(
    CoreMixin,
    BulletinMixin,
    LocalMapMixin,
    NavigationMixin,
    SharedBotMixin,
    HarvesterMixin,
    HarvesterAxMixin,
    AttackerMixin,
    ScoutMixin,
    FoundryBuilderMixin,
    MarkerGuardMixin,
    GunnerMixin,
    DefenderMixin,
    OffensiveDefenseMixin,
    SentinelMixin,
    RandomAttackMixin,
    AttackFollowerMixin,
    ConveyorAttackMixin,
    OuterAttackerMixin,
    OreBlockerMixin,
    AxConveyorMixin,
    AxAttackMixin,
    ConveyorPatrolMixin,
    RushAttackerMixin,
    LauncherMixin,
    BreachMixin,
    FlowMeasureMixin,
):
    def __init__(self):
        self.entity_type = None
        self.core_pos = None
        self.bulletin_tile = None
        self._current_ct = None  # set each round by run(); used by astar time checks

        # --- Core-only ---
        self.spawn_order = []
        self.num_spawned = 0
        self.num_harvesters_spawned = 0
        self.num_attackers_spawned = 0
        self.num_scouts_spawned = 0
        self.num_harvesters_ax_spawned = 0
        self.num_foundry_builders_spawned = 0
        self.num_defenders_spawned = 0
        self.num_offensive_defenders_spawned = 0
        self.num_random_attackers_spawned = 0
        self._last_random_attack_round = -200  # allow first spawn as soon as round threshold is met
        self.num_attack_ambush_spawned = 0
        self.num_attack_support_spawned = 0
        self.num_attack_outer_spawned = 0
        self.num_ax_conveyor_spawned = 0
        self.num_conveyor_patrol_spawned = 0
        self.num_rush_attackers_spawned = 0
        self._cp_bots_sent_per_line = {}  # (x,y) final-block -> count of patrol bots dispatched
        self.enemy_core_pos = None    # (x, y) shared enemy core position (set by vision or symmetry)
        self._marker_guard_spawned = False
        self._detected_enemy_pos = None   # Position of enemy detected by core (for defender spawn direction)
        self._raw_ax_detected = False  # True when core sees raw axionite on nearby conveyors
        self.spawn_queue = []
        self._wait_turns = 0           # >0 = skip N turns after spawn so bot can read bulletin
        self._known_symmetry = 0       # 0 = unknown, 1-3 = SYM_* (learned from scout)
        self._last_marker_value = None # last marker value placed on bulletin tile (for restoration)

        # --- Local map ---
        self.my_team = None
        self.entity_map = {}   # dict[(x,y)] -> entity code (E_* or E_*+ENEMY_OFFSET)
        self.temp_entity_map = {}  # transient units (builder bots etc.) — rebuilt each turn
        self.terrain_map = {}  # dict[(x,y)] -> terrain code (T_*)
        # Ore tile caches — write-once alongside terrain_map. Consumers still
        # filter by forbidden_tiles / unreachable_tiles / entity_map at use time;
        # these sets only avoid the O(|terrain_map|) scan each lookup.
        self._ore_ti_tiles = set()  # (x,y) tiles with T_ORE_TI terrain
        self._ore_ax_tiles = set()  # (x,y) tiles with T_ORE_AX terrain
        self._terrain_mirrored = False  # True once terrain_map has been bulk-mirrored under definitive symmetry
        self.conv_forward = {}   # (x,y) -> (nx,ny) conveyor output tile
        self.conv_reverse = {}   # (x,y) -> {(sx,sy), ...} what feeds into each tile
        self.conv_flow_rates = {}  # (x,y) -> (flow_rate, turn_no)
        self.missing_entities = {}  # (x,y) -> (x, y, EntityType, direction_or_None, bridge_target_or_None)
        self.dangerous_tiles = {}   # (x,y) -> round_last_seen; populated by _mark_*_danger helpers
        self._restore_target = None  # (x, y, etype, dir, bridge_target) currently being restored, or None
        self._hv_restoring = False   # True while harvester is in restoring_conveyor phase

        # --- Bot-only state ---
        self.role = None              # ROLE_HARVESTER / ROLE_ATTACKER / ROLE_DEFENDER / ROLE_SCOUT
        self.known_symmetry = 0       # 0 = unknown, 1-3 = SYM_* (decoded from bulletin)
        self.init_dir = (0, 0)        # exploration direction (away from core at spawn)
        self.forbidden_tiles = set()  # tiles we must never build on (e.g., bulletin tile)
        self.unreachable_tiles = set()  # tiles A* failed to reach — skipped in goal selection
        self._temp_unreachable_until = {}  # (x,y) -> round it unblocks (friendly bot on ore)
        self._visited_tiles = set()   # tiles bot has been on, prevents intermediate oscillation
        self.goal = None              # (x, y) current navigation target
        self._debug_goal = None       # (x, y) set by any role for debug line drawing
        self._recalc_goal = False     # flag: recalculate goal next tick
        self._stuck_pos = None        # last recorded position for stuck detection
        self._stuck_count = 0         # rounds spent at the same position
        self._goal_is_ore = False     # True when goal is a titanium tile (not just exploring)
        self._goal_is_steal = False   # True when goal is an enemy harvester to steal from
        # Conveyor chain state (active when _conveyor_mode is True)
        self._conveyor_mode = False   # True while building conveyor chain back to core
        self._conveyor_path = None    # cached conveyor A* path (list of step tuples)
        self._conveyor_cache_pos = None  # position when path was last computed (cache key)
        self._using_intermediate = False  # True if targeting an intermediate waypoint (long paths)
        self._intermediate_goal = None    # (x, y) intermediate waypoint for long A* paths
        self._astar_saved = None          # saved A* state for resuming across rounds
        self._broken_barrier_pos = None   # (x, y) of last friendly barrier this bot destroyed; rebuilt via walk_toward
        self._conv_astar_saved = None     # saved conveyor A* state for resuming across rounds
        self._is_merge_chain = False  # True if chain will merge into an existing conveyor
        self._my_chain_tiles = set()  # tiles THIS bot built in current chain (avoid self-merge)
        self._my_bridge_tiles = set() # bridge tiles THIS bot built (for auto-merge detection only)
        self._forbidden_merge_tiles = set()  # tiles the caller forbids merging into (e.g. axc Ti chain)
        self._conv_stuck_count = 0    # rounds with no path found in conveyor mode
        self._bad_merge_edges = set() # rejected (from_x, from_y, merge_x, merge_y) approach edges
        self._walk_waypoint = None    # (x, y) walk target after building a bridge
        self._walk_phase = None           # None | "walk" | "retreat" | "destroy" | "place_sentinel"
        self._bridge_retreat_pos = None   # (x, y) bridge tile to fall back to on walk failure
        self._walk_stuck_pos = None       # last (px, py) seen during walk/retreat
        self._walk_stuck_count = 0        # rounds at same _walk_stuck_pos
        self._walk_sentinel_stepoff = None  # (x, y) bot position when entering sentinel phase
        self._ca_turret_target = None    # (tx, ty, btype, bdir) pending turret placement
        self._ca_placed_turret = None    # (tx, ty, btype, bdir) durable record of turret we built
        self._ca_idle_turns = 0          # consecutive rounds placed turret had no reachable enemy
        self._ca_guardian = False        # True after sentinel placed, enters heal patrol (Ti legacy, unused)
        self._ca_heal_target = None      # (x, y) current heal target in guardian mode
        self._ca_heal_phase = None       # None, "heal_walk", or "heal"
        self._breach_attack = False      # True when ax-attack wants a BREACH at chain end instead of SENTINEL
        self._harvester_pos = None    # (x, y) harvester just built (for initial conveyor_astar)
        self._conv_start_tile = None  # (x, y) optimal first conveyor tile from harvester
        # --- Barrier protection phase (before harvester placement) ---
        # Sub-phases: False (inactive), "walk_to_ore", "place", "build"
        self._barrier_phase = False
        self._barrier_ore_pos = None      # (x, y) ore tile to protect
        self._barrier_conv_tile = None    # (x, y) cardinal neighbor reserved for conveyor chain
        self._barrier_remaining = []      # list of (x, y) cardinal neighbors still needing barriers
        self._barrier_bot_wait = {}       # (x,y) -> rounds waited for a friendly bot to vacate
        self._barrier_launcher_tile = None  # (x,y) cardinal neighbor reserved for launcher (closest to core)

        # --- Ax conveyor state ---
        self._axc_ti_pos = None       # (x, y) selected Ti ore tile for this chain
        self._axc_foundry_pos = None  # (x, y) selected foundry tile (cardinal to ax ore)
        self._axc_ax_pos = None       # (x, y) ax ore the foundry is attached to (excluded from goals)
        self._axc_phase = "select"    # "select"|"approach_ti"|"build_harvester"|"chain"|"done"
        self._axc_ti_chain_tiles = set()  # cumulative Ti-chain tiles across all pairs; forbidden as merge targets during chain_back
        self._axc_conveyors_completed = 0  # count of chain_back conveyors completed; switches to ax_attack once >1
        self._axc_explore_radius = AXC_EXPLORE_INITIAL_RADIUS  # Chebyshev box half-width around core; set to map size after first chain_back
        self._axc_chain_ax_guard = set()  # tiles added to forbidden_tiles during Ti chain to keep it away from the planned Ax harvester

        # --- Attack follower state ---
        self._afol_phase = 1               # 1 = detect leader, 2 = follow leader, 3 = attack
        self._afol_leader_id = None        # unit ID of the leader (attacker) once detected
        self._afol_leader_spawning = False  # True once bulletin shows ROLE_ATTACKER (leader about to spawn)
        self._afol_known_bots = set()       # friendly builder bot IDs seen so far (to detect new spawns)
        self._afol_known_bots_snapshot = set()  # snapshot of known bots taken before bulletin detection
        self._afol_last_leader_pos = None  # (x, y) last seen leader position (for when leader leaves vision)
        self._afol_circle_idx = None       # index into circle waypoints when searching for lost leader
        self._afol_leader_still_count = 0  # rounds leader has been stationary on a conveyor
        self._afol_tracked_conv_id = None  # building ID of conveyor leader is standing on
        self._afol_tracked_conv_hp = None  # last known HP of that conveyor
        self._afol_ambush_target = None    # (x, y) tile currently trying to barrier
        self._afol_ambush_destroying = False  # True while standing on target tile destroying building
        self._afol_ambush_build_type = None  # "launcher" or "barrier", decided per target
        self._afol_leader_unseen = 0   # rounds leader not seen in phase 3
        self._afol_leader_dead = False # True once leader confirmed dead
        self._afol_launcher_target = None  # (x, y) chosen tile for launcher placement
        self._afol_launcher_locked = False # True once target is picked, don't re-pick unless invalid
        self._afol_no_launcher_tiles = None  # set of upstream tiles to avoid

        # --- Outer attacker state ---
        self._oatk_phase = "wait"           # "wait" -> then uses _atk_phase for travel/attack
        self._oatk_leader_spawning = False  # True once bulletin shows ROLE_ATTACKER
        self._oatk_known_bots = set()       # friendly builder bot IDs seen (to detect leader spawn)
        self._oatk_known_bots_snapshot = set()  # snapshot before bulletin detection
        self._oatk_upstream_dirs = set()     # Set of Directions from which upstream feeders approach this tile
        self._oatk_res_seen = {}            # (x,y) -> last round resources were seen on this tile

        # --- Attacker-only state ---
        self._atk_wait_turn = True        # True = skip first round so followers can identify us
        self._atk_phase = "travel"        # "travel" -> "attack" -> "attacking"
        self._atk_travel_goal = None      # (x, y) staging tile near enemy core (used by outer attacker)
        self._atk_target = None           # (x, y) enemy conveyor/bridge to reach
        self._atk_destroyed = False       # True once we destroyed the conveyor ourselves
        self._atk_stepoff_pos = None      # (x, y) tile we stepped off to after destroying
        self._atk_protected_tiles = set() # (x,y) upstream conveyors feeding our gunners
        self._atk_circle_idx = None       # index into circle waypoints when no conveyor found
        self._atk_target_blocked_count = 0  # rounds target has been blocked by a temp entity
        self._atk_travel_steps = 0        # steps moved during travel phase (for follower wait)

        # --- Scout-only state ---
        self._scout_assumed_sym = SYM_ROTATION    # current symmetry guess
        self._scout_sym_attempts = [SYM_ROTATION, SYM_VERTICAL, SYM_HORIZONTAL]
        self._scout_enemy_core = None     # (x, y) predicted enemy core
        self._scout_travel_goal = None    # (x, y) passable tile near enemy core
        self._scout_found_symmetry = None # symmetry code once confirmed
        self._scout_reported = False      # True after marker placed
        self._scout_returning = False     # True once symmetry found and returning to bulletin
        self._scout_spawn_round = None    # first-run round; used for total-rounds give-up
        self._scout_stall_pos = None      # (x,y) last seen during search phase
        self._scout_stall_count = 0       # consecutive rounds at _scout_stall_pos

        # --- Ax harvester state ---
        self._ax_goal_is_ore = False      # True when goal is an axionite tile
        # Opportunistic Ti->Ax conversion (only relevant to ROLE_HARVESTER): when
        # True, _run_harvester delegates to _run_harvester_ax for the current
        # ax-chain cycle, then flips back to Ti harvesting.
        self._hv_opp_ax_phase = False

        # --- Foundry builder state ---
        self._fb_target_pos = None        # (x, y) conveyor tile carrying raw ax to destroy
        self._fb_target_dir = None        # Direction the target conveyor was pointing
        self._fb_target_kind = None       # 'conveyor' | 'bridge' | None — how terminus feeds core
        self._fb_phase = 1                # 1 = find & replace with splitter, 2 = place foundry, 3 = connect (legacy), 4 = done, 5 = reconnect supply chain
        self._fb_foundry_target = None    # (x, y) tile chosen for foundry placement (saved once)
        self._fb_stepped_off = False      # True after bot walked onto target and stepped off
        self._fb_ax_chain = set()         # tiles belonging to the current incoming ax supply chain
        self._fb_all_processed_chains = set()  # union of all ax chains we've already set up foundries for
        self._fb_foundry_replaced_conveyor = False  # True if phase 2 demolished a conveyor — phase 5 needed
        self._fb_p5_step = None           # 'find' | 'place' | 'check_connect' | 'connect' | None
        self._fb_p5_splitter_pos = None   # (x, y) where the 2nd splitter goes (= upstream conveyor of foundry)
        self._fb_p5_splitter_dir = None   # primary Direction for the 2nd splitter
        self._fb_p5_connect_pos = None    # perpendicular output tile we route to core

        # --- Marker guard state ---
        self._mg_phase = None  # "attack" when on tile firing, "retreat" when stepping off
        self._mg_heal_target = None  # (x, y) position of damaged friendly entity to heal

        # --- Offensive defense state ---
        self._odef_phase = None        # None, "navigate", "destroy_and_build"
        self._odef_target = None       # (x, y) target conveyor tile
        self._odef_destroyed_info = None  # (x, y, EntityType, direction_or_None, bridge_target_or_None)
        self._odef_idle_turns = 0      # consecutive turns with no enemy in sentinel range
        self._odef_reorient_enemy = None  # (x, y) enemy pos when sentinel needs reorientation
        self._odef_nav_stuck = 0       # rounds spent in navigate phase (timeout counter)
        self._odef_roam_target = None  # (x, y) current idle roam destination
        self._odef_roam_stuck = 0      # rounds at same position during roam
        self._odef_roam_last_pos = None  # last position for roam stuck detection
        self._odef_turret_type = None  # "gunner" or "sentinel" — which turret was placed

        # --- Sentinel state ---
        self._sentinel_target_id = None  # entity ID of locked-on target

        # --- Gunner state ---
        self._gunner_target_id = None  # entity ID of locked-on target

        # --- Random attacker state ---
        self._ra_phase = "travel_mid"      # "travel_mid", "visit_targets", "attack_harvester", "attack_conv", "placing_sentinel", "random_walk"
        self._ra_assumed_sym = 1           # 1=rotation, 2=vertical, 3=horizontal (current assumption)
        self._ra_sym_validated = False     # True once symmetry confirmed from bulletin
        self._ra_cached_ti = []            # [(x, y), ...] Ti ore tiles seen on the way
        self._ra_cached_harvesters = []    # [(x, y), ...] friendly harvester positions seen
        self._ra_mirrored_targets = []     # [(x, y), ...] mirrored positions to visit
        self._ra_current_target = None     # (x, y) current target position
        self._ra_midpoint = None           # (x, y) computed midpoint
        self._ra_move_count = 0            # total moves since spawn
        self._ra_sentinel_dir = None       # Direction for sentinel placement (pre-computed)
        self._ra_conv_target = None        # (x, y) enemy conveyor being attacked
        self._ra_conv_output_dir = None    # Direction the conv was pointing (for sentinel placement)
        self._ra_destroyed = False         # True once conveyor destroyed
        self._ra_stepoff_pos = None        # (x, y) tile after stepping off destroyed conv
        self._ra_sym_attempts = [1, 2, 3]  # remaining symmetry assumptions to try
        self._ra_walk_target = None        # (x, y) least-explored target for random_walk phase

        # --- Ore blocker state ---
        self._ob_phase = "init"            # "init", "block_targets", "block", "travel_core", "block_all", "explore", "done"
        self._ob_assumed_sym = 1           # 1=rotation, 2=vertical, 3=horizontal
        self._ob_sym_validated = False     # True when enemy core seen or confirmed by elimination
        self._ob_sym_attempts = [1, 2, 3] # remaining symmetry assumptions to try
        self._ob_cached_ores = []          # [(x, y), ...] ore tiles seen
        self._ob_mirrored_targets = []     # [(mx, my, ore_type), ...] enemy half targets
        self._ob_blocked_tiles = set()     # (x, y) tiles we already placed barriers on
        self._ob_current_target = None     # (x, y) ore tile we're heading to
        self._ob_enemy_core = None         # (x, y) predicted enemy core position
        self._ob_explore_target = None     # (x, y) nearest unexplored enemy tile
        self.num_ore_blockers_spawned = 0  # core spawn counter

        # --- Defender state ---
        self._def_phase = None         # None, "heal_walk", "heal", "chase"
        self._def_heal_target = None   # (x, y) position of damaged friendly to heal
        self._def_last_enemy_pos = None  # (x, y) last seen enemy tile — persists across rounds
        self._def_patrol_target = None   # (x, y) last chosen ring patrol tile

        # --- Conveyor patrol state ---
        self._cp_phase = None           # None, "defending", "barricading", "calculating", "moving"
        self._cp_move_target = None     # (x, y) persistent patrol destination
        self._cp_barrier_target = None  # (x, y) cardinal tile we are trying to barrier
        self._cp_barrier_blacklist = set()  # tiles we've failed to barrier

        # --- Launcher state ---
        self._launcher_core_pos = None  # (x, y) nearest core seen from launcher vision

        # --- Rush attacker state ---
        self._ru_phase = "scouting"         # "scouting" -> "walking_to_enemy_core"
        self._ru_atk_target_bid = None      # building id currently being attacked
        self._ru_atk_target_hp = None       # last observed target HP
        self._ru_atk_stalled = False        # latched True once "Attack failed" is detected
        self._ru_bld_target = None          # (tx, ty) tile we're trying to plant a sentinel on
        self._ru_bld_dir = None             # Direction chosen at latch time, cached
        self._ru_bld_stalled = False        # latched True once "Attack failed" is detected
        self._ru_bld_fail_count = 0         # consecutive can_build_sentinel failures
        self._ru_goal_history = {}          # {(x,y) -> ("success", None) | ("failed", round)}
        self._ru_last_goal = None           # (x, y) most recent pick from _ru_pick_best_target
        self._ru_last_goal_result = None    # "success" | "failed" | None (pending)
        self._ru_bld_attacking = False      # True while build helper is destroying tile's occupant
        self._ru_current_goal = None        # (x, y) latched target from picker
        self._ru_current_tier = None        # "harvester" | "fed" | "staging"
        self._ru_current_etype = None       # EntityType we're building for this goal
        self._ru_build_started = False      # has _execute_build_on_tile been called for this goal?
        self._ru_explore_goal = None        # (gx, gy) current exploration waypoint, or None
        self._ru_target_pos = None          # Position of the currently-latched goal, mirrors _ru_current_goal
        self._ru_unreachable = set()        # {(x,y)} tiles A* has failed on — excluded from picker
        self._ru_last_hp = None             # last-seen hp across all phases, global attack detection
        self._ru_retreating = False         # sticky: True while retreating + healing back to max
        self._ru_retreat_goal = None        # (x,y) nearest safe tile for retreat, cached

        # --- Flow measurement state ---
        self._flow_target = None       # (x,y) conveyor tile to measure
        self._flow_state = 0           # 0=idle, 1=pathfinding, 2=scanning, 3=tracking
        self._flow_result = None       # final result once measurement done
        self._flow_meas_tiles = []     # measurement tile positions (up to 4)
        self._flow_track_id = None     # resource stack ID being tracked
        self._flow_track_round = 0     # round when tracking started
        self._flow_track_moves = 0     # 0=waiting for initial departure, 1=measuring gap
        self._flow_last_had_res = False  # whether (x,y) had a resource last round

    # ------------------------------------------------------------------
    # One-time init
    # ------------------------------------------------------------------

    def _init_bot(self, ct: Controller):
        """One-time bot setup: find our core, compute initial exploration direction,
        locate the bulletin tile, and mark it as forbidden for building."""
        import sys
        self.my_team = ct.get_team()
        rnd = ct.get_current_round()
        bot_pos = ct.get_position()
        # Scan nearby units to find our core
        for eid in ct.get_nearby_units():
            if (ct.get_entity_type(eid) == EntityType.CORE
                    and ct.get_team(eid) == self.my_team):
                self.core_pos = ct.get_position(eid)
                break

        if self.core_pos is not None:
            # Compute initial exploration direction: away from core
            dx = bot_pos.x - self.core_pos.x
            dy = bot_pos.y - self.core_pos.y
            self.init_dir = ((dx > 0) - (dx < 0), (dy > 0) - (dy < 0))
            if self.init_dir == (0, 0):
                self.init_dir = (1, 0)

            # Prefer locating the fresh marker by vision — core placed it this
            # round within its r²≤8 action radius, which the bot can see from
            # its spawn tile. Picking it deterministically via _pick_bulletin_tile
            # can throw "Position out of vision range" when the backside
            # candidate list includes tiles the bot (vision r²=20) cannot see
            # but the core (r²=36) could.
            self.bulletin_tile = None
            core_dsq = self.core_pos.distance_squared
            best_bid = None
            best_d = None
            for bid in ct.get_nearby_buildings():
                if ct.get_entity_type(bid) != EntityType.MARKER:
                    continue
                if ct.get_team(bid) != self.my_team:
                    continue
                bpos = ct.get_position(bid)
                d = core_dsq(bpos)
                if d == 0 or d > 8:
                    continue
                if best_d is None or d < best_d:
                    best_d = d
                    best_bid = bid
                    self.bulletin_tile = bpos
            if self.bulletin_tile is None:
                self.bulletin_tile = _pick_bulletin_tile(self.core_pos, ct)
            # Prevent building on the bulletin tile (would overwrite role marker)
            self.forbidden_tiles.add(
                (self.bulletin_tile.x, self.bulletin_tile.y)
            )

            # Read role immediately on spawn (before core can overwrite next round)
            self._read_bulletin(ct)
            #print(f"BOT [R{rnd}] spawned at ({bot_pos.x},{bot_pos.y}) core=({self.core_pos.x},{self.core_pos.y}) role={self.role} symmetry={self.known_symmetry} bulletin=({self.bulletin_tile.x},{self.bulletin_tile.y})", file=sys.stderr)

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def run(self, ct: Controller) -> None:
        self._current_ct = ct  # stashed for astar/conveyor_astar time-based pausing
        if self.entity_type is None:
            self.entity_type = ct.get_entity_type()
            if self.entity_type == EntityType.CORE:
                self._init_core(ct)
            elif self.entity_type == EntityType.BUILDER_BOT:
                self._init_bot(ct)

        if self.my_team is not None:
            self._update_local_map(ct)

        if self.entity_type == EntityType.CORE:
            self._run_core(ct)
        elif self.entity_type == EntityType.BUILDER_BOT:
            self._run_bot(ct)
        elif self.entity_type == EntityType.GUNNER:
            self._run_gunner(ct)
        elif self.entity_type == EntityType.SENTINEL:
            self._run_sentinel(ct)
        elif self.entity_type == EntityType.LAUNCHER:
            self._run_launcher(ct)
        elif self.entity_type == EntityType.BREACH:
            self._run_breach(ct)

    # ------------------------------------------------------------------
    # Bot dispatch
    # ------------------------------------------------------------------

    # Role -> (R, G, B) for debug dots
    _ROLE_COLORS = {
        ROLE_HARVESTER:         (255, 255, 0),    # yellow
        ROLE_ATTACKER:          (255, 0, 0),      # red
        ROLE_DEFENDER:          (0, 0, 255),      # blue
        ROLE_SCOUT:             (255, 255, 255),  # white
        ROLE_HARVESTER_AX:      (255, 165, 0),    # orange
        ROLE_FOUNDRY_BUILDER:   (128, 0, 128),    # purple
        ROLE_MARKER_GUARD:      (0, 255, 255),    # cyan
        ROLE_OFFENSIVE_DEFENSE: (0, 0, 128),      # dark blue
        ROLE_RANDOM_ATTACK:     (128, 128, 128),  # gray
        ROLE_ATTACK_AMBUSH:     (255, 50, 50),     # bright red
        ROLE_ATTACK_SUPPORT:    (50, 255, 50),    # bright green
        ROLE_CONVEYOR_ATTACK:   (255, 0, 255),    # magenta
        ROLE_ATTACK_OUTER:      (200, 100, 0),    # dark orange
        ROLE_ORE_BLOCKER:       (0, 128, 0),      # dark green
        ROLE_AX_CONVEYOR:       (255, 105, 180),  # pink
        ROLE_AX_ATTACK:         (139, 0, 0),      # dark red
        ROLE_CONVEYOR_PATROL:   (0, 200, 200),    # teal
        ROLE_RUSH_ATTACKER:     (127, 255, 0),    # chartreuse
    }

    def _run_bot(self, ct: Controller):
        # Fallback: if role wasn't read during init (e.g., bulletin not in vision)
        if self.role is None:
            self._read_bulletin(ct)

        if not getattr(self, '_dispatched_logged', False):
            _pos = ct.get_position()
            print(f"[DISP r{ct.get_current_round()} ({_pos.x},{_pos.y})] dispatch role={self.role} entity=BUILDER_BOT")
            self._dispatched_logged = True

        # Refresh symmetry + enemy core from bulletin if not yet known
        self._refresh_symmetry(ct)

        # Propagate symmetry to bulletin if we know it and the marker doesn't
        self._try_propagate_symmetry(ct)

        # Self-heal: if HP critically low, heal before doing anything else
        if ct.get_hp() <= 18:
            my_pos = ct.get_position()
            if ct.can_heal(my_pos):
                ct.heal(my_pos)

        # Debug: color dot per role
        if self.role is not None:
            r, g, b = self._ROLE_COLORS.get(self.role, (255, 255, 255))
            ct.draw_indicator_dot(ct.get_position(), r, g, b)

        if self.role == ROLE_HARVESTER:
            self._run_harvester(ct)
        elif self.role == ROLE_ATTACKER:
            self._run_attacker(ct)
        elif self.role == ROLE_DEFENDER:
            self._run_defender(ct)
        elif self.role == ROLE_SCOUT:
            self._run_scout(ct)
        elif self.role == ROLE_HARVESTER_AX:
            self._run_harvester_ax(ct)
        elif self.role == ROLE_FOUNDRY_BUILDER:
            self._run_foundry_builder(ct)
        elif self.role == ROLE_MARKER_GUARD:
            self._run_marker_guard(ct)
        elif self.role == ROLE_OFFENSIVE_DEFENSE:
            self._run_offensive_defense(ct)
        elif self.role == ROLE_RANDOM_ATTACK:
            self._run_random_attack(ct)
        elif self.role == ROLE_ATTACK_AMBUSH:
            self._run_attack_follower(ct)
        elif self.role == ROLE_ATTACK_SUPPORT:
            self._run_attack_follower(ct)
        elif self.role == ROLE_CONVEYOR_ATTACK:
            self._run_conveyor_attack(ct)
        elif self.role == ROLE_ATTACK_OUTER:
            self._run_outer_attacker(ct)
        elif self.role == ROLE_ORE_BLOCKER:
            self._run_ore_blocker(ct)
        elif self.role == ROLE_AX_CONVEYOR:
            self._run_ax_conveyor(ct)
        elif self.role == ROLE_AX_ATTACK:
            self._run_ax_attack(ct)
        elif self.role == ROLE_CONVEYOR_PATROL:
            self._run_conveyor_patrol(ct)
        elif self.role == ROLE_RUSH_ATTACKER:
            self._run_rush_attacker(ct)

        # Fallback: use self.goal if role didn't set _debug_goal explicitly
        if self._debug_goal is None and self.goal is not None:
            self._debug_goal = self.goal

        # Debug: draw line from bot to its current goal in role color
        if self._debug_goal is not None and self.role is not None:
            r, g, b = self._ROLE_COLORS.get(self.role, (255, 255, 255))
            gx, gy = self._debug_goal
            ct.draw_indicator_line(ct.get_position(), Position(gx, gy), r, g, b)
            ct.draw_indicator_dot(Position(gx, gy), r, g, b)
            self._debug_goal = None  # reset each round, role sets it fresh
