"""
BatCoach AI Pro - Biomechanical Kinematics & Rule Engine (v2)

Pure algorithmic module (numpy only): lightweight, fast and testable without GPU
or ML weights.

Design principles
-----------------
* Measure what we claim to measure. Angles are computed in pixel space (never in
  aspect-distorted normalised coordinates), trunk lean is signed (leaning *away*
  from the bowler is not the same as leaning towards it), and a joint that is not
  visible yields ``None`` - never a fabricated default.
* Flexible but not gullible. Every check has two tiers:
    - ``warn``  : a soft, person-dependent band (body proportions, mobility,
                  camera angle, pose noise). Produces advice, never a "fault".
    - ``error`` : a hard limit for *obvious* faults only. Never relaxed per user.
  Body size is handled by using scale-invariant quantities (angles, ratios of the
  user's own segment lengths); mobility is handled by a bounded per-user baseline
  that can widen the ``warn`` tier only.
* Judge the swing, not one frame. ``SwingTracker`` buffers frames, judges the
  region around peak wrist speed using medians, and only reports an error that
  persists over several frames.

About the numbers
-----------------
The published cricket literature does not give single-camera joint-angle limits
for these shots. What it does support (and what the rules are built on):
  * Taliep, Galal & Vaughan (2007), J. Sports Sci. - skilled batters keep the
    head further forward over the front-foot base than less-skilled batters.
  * Stuelcken, Portus & Mason (2005), Sports Biomechanics - front-foot off-drives:
    front-limb segments act as a unit, front foot lands just before impact.
  * Coaching consensus (head over/ahead of the front knee, high front elbow,
    soft hands in defence, low back knee on the sweep).
Every threshold below is therefore a *tuned heuristic*, deliberately wide because
single-camera BlazePose has ~10-15 degree joint-angle error that depends on the
camera view. Tune them against your own labelled clips (see tests/ for the
behaviours they must keep).
"""

import math
import random
import uuid
from collections import Counter, deque
from enum import IntEnum
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# ──────────────────────────────────────────────────────────────────────────────
# Check specification
#   warn / err : thresholds (err=None -> advisory only, can never be a "fault")
#   dir        : "min" (worse when lower) or "max" (worse when higher)
#   slack      : extra tolerance on the *warn* tier in shadow (no-bat) practice,
#                where pose is noisier and there is no bat to reinforce the call.
#                The error tier is never relaxed.
# ──────────────────────────────────────────────────────────────────────────────

CHECK_SPECS: Dict[str, Dict[str, Any]] = {
    # Lead-elbow joint angle (shoulder-elbow-wrist). 180 = straight arm.
    "elbow":        dict(metric="elbow_angle",     dir="min", warn=115.0, err=95.0,  slack=6.0,
                         codes=("LOW_ELBOW", "LOW_ELBOW")),
    # Elbow height relative to the shoulder in units of upper-arm length:
    # +1 straight up, 0 level with shoulder, -1 hanging straight down.
    "elbow_height": dict(metric="elbow_elevation", dir="min", warn=-0.75, err=None, slack=0.15,
                         codes=("LOW_ELBOW_HEIGHT", "LOW_ELBOW_HEIGHT")),
    # Head position relative to the lead knee along the direction of the bowler,
    # in torso lengths. Positive = head ahead of the knee, negative = behind it.
    "head_gap":     dict(metric="head_knee_gap",   dir="min", warn=-0.25, err=-0.45, slack=0.08,
                         codes=("HEAD_BEHIND_KNEE", "HEAD_BEHIND_KNEE")),
    # Lead-knee joint angle (180 = locked straight).
    "knee":         dict(metric="knee_angle",      dir="max", warn=165.0, err=174.0, slack=5.0,
                         codes=("STRAIGHT_KNEE", "STRAIGHT_KNEE")),
    "knee_defense": dict(metric="knee_angle",      dir="max", warn=168.0, err=176.0, slack=5.0,
                         codes=("STRAIGHT_KNEE_DEFENSE", "STRAIGHT_KNEE_DEFENSE")),
    # Signed trunk lean towards the bowler, degrees (negative = leaning away).
    "lean_fwd":     dict(metric="spine_angle",     dir="min", warn=3.0,  err=-8.0,  slack=3.0,
                         codes=("UPRIGHT_SPINE", "LEANING_BACK")),
    # Lean towards the bowler on back-foot cross-bat shots (over-committing forward).
    "lean_cap":     dict(metric="spine_angle",     dir="max", warn=28.0, err=40.0,  slack=4.0,
                         codes=("FRONT_FOOT_ON_PULL", "FRONT_FOOT_ON_PULL")),
    "arm_ext_pull": dict(metric="arm_extension",   dir="min", warn=0.80, err=0.62,  slack=0.06,
                         codes=("LOW_ARM_EXTENSION", "LOW_ARM_EXTENSION")),
    "arm_ext_cut":  dict(metric="arm_extension",   dir="min", warn=0.78, err=0.60,  slack=0.06,
                         codes=("CRAMPED_ARMS_CUT", "CRAMPED_ARMS_CUT")),
    "hands_defense": dict(metric="elbow_angle",    dir="max", warn=158.0, err=172.0, slack=6.0,
                          codes=("HARD_HANDS_DEFENSE", "HARD_HANDS_DEFENSE")),
    "hands_late_cut": dict(metric="elbow_angle",   dir="max", warn=150.0, err=168.0, slack=6.0,
                           codes=("HARD_HANDS_LATE_CUT", "HARD_HANDS_LATE_CUT")),
    "back_knee":    dict(metric="trail_knee_angle", dir="max", warn=135.0, err=155.0, slack=8.0,
                         codes=("HIGH_BACK_KNEE_SWEEP", "HIGH_BACK_KNEE_SWEEP")),
    "pad_gap":      dict(metric="bat_pad_gap",     dir="max", warn=0.42, err=0.70,  slack=0.0,
                         codes=("BAT_PAD_GAP", "BAT_PAD_GAP")),
    # Head roll (degrees from level), from the ear line.
    "head_tilt":    dict(metric="head_tilt",       dir="max", warn=12.0, err=25.0,  slack=5.0,
                         codes=("HEAD_TILT", "HEAD_TILT")),
    # Boolean bat-orientation checks (with-bat mode only).
    "bat_vertical": dict(metric="bat_is_vertical", kind="bat_must_be", must=True,
                         codes=("CROSS_BAT_ON_DRIVE", "CROSS_BAT_ON_DRIVE")),
    "bat_horizontal": dict(metric="bat_is_vertical", kind="bat_must_be", must=False,
                           codes=("VERTICAL_BAT_ON_PULL", "VERTICAL_BAT_ON_PULL")),
}

# Which checks apply to which shot, in priority order (first error wins the headline).
SHOT_PLAN: Dict[str, List[str]] = {
    "cover":      ["elbow", "head_gap", "knee", "lean_fwd", "bat_vertical", "elbow_height", "head_tilt"],
    "straight":   ["elbow", "head_gap", "knee", "lean_fwd", "bat_vertical", "elbow_height", "head_tilt"],
    "lofted":     ["elbow", "head_gap", "knee", "lean_fwd", "bat_vertical", "elbow_height", "head_tilt"],
    "flick":      ["head_gap", "lean_fwd", "head_tilt"],
    "defense":    ["pad_gap", "hands_defense", "knee_defense", "head_gap", "lean_fwd", "head_tilt"],
    "pull":       ["arm_ext_pull", "lean_cap", "bat_horizontal", "head_tilt"],
    "hook":       ["arm_ext_pull", "lean_cap", "bat_horizontal", "head_tilt"],
    "square_cut": ["arm_ext_cut", "head_tilt"],
    "late_cut":   ["hands_late_cut", "head_tilt"],
    "sweep":      ["back_knee", "head_tilt"],
}

# Per-shot adjustments to a spec (a lofted drive legitimately uses a straighter
# knee and a more upright / slightly-back trunk; defence needs little lean).
SHOT_OVERRIDES: Dict[Tuple[str, str], Dict[str, Any]] = {
    ("lofted", "knee"):     dict(warn=168.0, err=176.0),
    ("lofted", "lean_fwd"): dict(warn=0.0, err=-12.0),
    ("defense", "lean_fwd"): dict(warn=-4.0, err=-10.0),
    ("flick", "lean_fwd"):  dict(warn=0.0, err=-10.0),
}

# Prefer (and report) these in the live HUD checklist.
CHECKLIST_GROUPS = {
    "elbow_ok": ("elbow",),
    "knee_ok": ("knee", "knee_defense"),
    "head_ok": ("head_gap",),
    "spine_ok": ("lean_fwd",),
}

FINDING_TEXT: Dict[str, Tuple[str, str]] = {
    "LOW_ELBOW": (
        "Keep your lead elbow high and open - a tightly folded front arm closes the bat face and cramps the swing.",
        "Lift the front elbow and let the arm extend through the line of the ball.",
    ),
    "LOW_ELBOW_HEIGHT": (
        "Let the lead elbow lead the swing - keep it up near shoulder height rather than hanging by your side.",
        "Point the front elbow towards the bowler and finish with it high.",
    ),
    "HEAD_BEHIND_KNEE": (
        "Lean your head over your lead knee to get over the line of the ball.",
        "Step forward and drop your nose directly over your lead knee.",
    ),
    "STRAIGHT_KNEE": (
        "Bend your front knee into the shot to lower your centre of gravity.",
        "Flex your lead knee into a firm lunge into the pitch of the ball.",
    ),
    "UPRIGHT_SPINE": (
        "Transfer weight forward into the drive; avoid standing too upright.",
        "Tilt your torso a little towards the bowler as you step in.",
    ),
    "LEANING_BACK": (
        "You are leaning away from the ball - get your weight and head moving towards the bowler.",
        "Drive your chest and head forward over the front foot.",
    ),
    "CROSS_BAT_ON_DRIVE": (
        "Keep the bat blade vertical down the line - avoid cross-bat swinging on drives.",
        "Present the full vertical face of the blade down the ground.",
    ),
    "BAT_PAD_GAP": (
        "Keep the bat blade close beside your front pad to avoid inside edges.",
        "Tuck the bat blade against your lead pad with no gap.",
    ),
    "HARD_HANDS_DEFENSE": (
        "Keep soft hands with the elbows relaxed and close to the body for defensive control.",
        "Relax your bottom hand grip and keep the elbows soft.",
    ),
    "STRAIGHT_KNEE_DEFENSE": (
        "Get onto a bent front knee to smother the bounce.",
        "Get your head and front knee over the ball to deaden the strike.",
    ),
    "LOW_ARM_EXTENSION": (
        "Extend your arms through the swing arc for leverage and power.",
        "Reach full arm extension through the impact zone.",
    ),
    "FRONT_FOOT_ON_PULL": (
        "Anchor your weight onto the back foot and clear the front hip - you are falling forward.",
        "Shift your centre of mass back over the rear leg and pivot.",
    ),
    "VERTICAL_BAT_ON_PULL": (
        "Swing horizontally across the line with the wrists rolled over the ball.",
        "Swing in a horizontal arc and roll your wrists over the top.",
    ),
    "CRAMPED_ARMS_CUT": (
        "Extend your hands away from your body to slice through the point region.",
        "Free your arms and slice high-to-low through point.",
    ),
    "HARD_HANDS_LATE_CUT": (
        "Keep the hands soft and close to the body to guide the ball fine.",
        "Wait for the ball and open the blade with soft wrists late.",
    ),
    "HIGH_BACK_KNEE_SWEEP": (
        "Drop your back knee low to the ground to stabilise the sweep base.",
        "Kneel down on your back knee before sweeping across.",
    ),
    "HEAD_TILT": (
        "Keep your eyes and head level with the point of impact throughout the stroke.",
        "Level your eyes horizontally with the delivery path.",
    ),
}

# Hard cap on how much a user's personal baseline may relax a *warn* band (degrees).
BASELINE_MAX_RELAX_DEG = 8.0
# Reference resting lead-knee angle; users whose natural stance is straighter get a
# (bounded) wider knee warn band. The error limit is never moved.
KNEE_REFERENCE_REST_DEG = 160.0

# Shoulder-width / torso-length ratio thresholds used to judge what the camera sees.
VIEW_SIDE_MAX_RATIO = 0.40     # below: shoulders overlap (camera along the pitch)
VIEW_FRONT_MIN_RATIO = 0.75    # above: chest faces the camera

# Swing detection (wrist speed in torso-lengths per second - scale and fps independent).
SWING_START_TORSO_PER_S = 2.0
SWING_END_TORSO_PER_S = 1.0
SWING_MIN_DURATION_S = 0.15
SWING_MAX_DURATION_S = 3.0
SWING_COOLDOWN_S = 2.0
SWING_SMOOTH_WINDOW_S = 0.25
# A frame belongs to the "impact region" if its speed is at least this share of the peak.
IMPACT_REGION_SPEED_SHARE = 0.5
# An error must be present in at least this share of impact-region frames (and >= 2).
ERROR_PERSISTENCE_SHARE = 0.34
MIN_SWING_FRAMES = 3

# Standard 33-point MediaPipe Pose Landmark Indices Fallback
class PoseLandmark(IntEnum):
    NOSE = 0
    LEFT_EYE_INNER = 1
    LEFT_EYE = 2
    LEFT_EYE_OUTER = 3
    RIGHT_EYE_INNER = 4
    RIGHT_EYE = 5
    RIGHT_EYE_OUTER = 6
    LEFT_EAR = 7
    RIGHT_EAR = 8
    MOUTH_LEFT = 9
    MOUTH_RIGHT = 10
    LEFT_SHOULDER = 11
    RIGHT_SHOULDER = 12
    LEFT_ELBOW = 13
    RIGHT_ELBOW = 14
    LEFT_WRIST = 15
    RIGHT_WRIST = 16
    LEFT_PINKY = 17
    RIGHT_PINKY = 18
    LEFT_INDEX = 19
    RIGHT_INDEX = 20
    LEFT_THUMB = 21
    RIGHT_THUMB = 22
    LEFT_HIP = 23
    RIGHT_HIP = 24
    LEFT_KNEE = 25
    RIGHT_KNEE = 26
    LEFT_ANKLE = 27
    RIGHT_ANKLE = 28
    LEFT_HEEL = 29
    RIGHT_HEEL = 30
    LEFT_FOOT_INDEX = 31
    RIGHT_FOOT_INDEX = 32

COACHING_TIPS = {
    "cover": [
        "FOUNDATIONAL: Lean forward with your head over the front knee.",
        "FOUNDATIONAL: Step firmly into the line of the shot.",
        "TECHNICAL: Keep your front elbow high and the arm extending through the swing.",
        "TECHNICAL: Maintain a stable base with your back foot anchored.",
        "TECHNICAL: Transfer weight smoothly during the pivot.",
        "TECHNICAL: Focus on driving through the line, not across it.",
        "ELITE: Follow through vertically with the bat face finishing high.",
        "ELITE: Ensure your eyes are level with the point of impact.",
        "ELITE: Relax your bottom hand to allow for better wrist flow.",
        "ELITE: Lean your head slightly in front of your lead knee."
    ],
    "defense": [
        "FOUNDATIONAL: Keep the bat close to your front pad.",
        "FOUNDATIONAL: Maintain soft hands at impact for control.",
        "TECHNICAL: Ensure your head is still and positioned forward.",
        "TECHNICAL: Tuck your elbows in to stay compact and balanced.",
        "TECHNICAL: Present the full face of the bat while angling it down.",
        "TECHNICAL: Focus on making the bat a solid wall with no follow-through.",
        "ELITE: Relax your bottom hand to 'deaden' the strike effectively.",
        "ELITE: Keep your weight balanced evenly across both feet.",
        "ELITE: Ensure your front shoulder is pointing toward the bowler.",
        "ELITE: Retract the bat slightly at impact to absorb energy."
    ],
    "flick": [
        "FOUNDATIONAL: Use your wrists to guide the bat toward the leg side.",
        "FOUNDATIONAL: Keep your front foot slightly across the stumps.",
        "TECHNICAL: Leaning forward helps in maintaining balance.",
        "TECHNICAL: Ensure a smooth rotation of the wrists at impact.",
        "TECHNICAL: Keep your head over the front knee for direction.",
        "TECHNICAL: Maintain a fluid follow-through towards mid-wicket.",
        "ELITE: Avoid over-hitting; let the pace do the work.",
        "ELITE: Keep your shoulders side-on as long as possible.",
        "ELITE: Focus on the 'snap' of the wrists for precision.",
        "ELITE: Ensure your hands finish high and across your shoulder."
    ],
    "hook": [
        "FOUNDATIONAL: Transfer weight quickly to your back foot.",
        "FOUNDATIONAL: Pivot on your front foot to clear your hips.",
        "TECHNICAL: Roll your wrists downward to keep the shot low.",
        "TECHNICAL: Fully extend your arms for a wide swing arc.",
        "TECHNICAL: Maintain balance on the balls of your feet.",
        "TECHNICAL: Swing in a horizontal arc from high to low.",
        "ELITE: Keep your eyes focused on the target even as you rotate.",
        "ELITE: Avoid leaning back too far; stay over the line.",
        "ELITE: Ensure your hands finish high above your opposite shoulder.",
        "ELITE: Focus on timing the rotation with the swing height."
    ],
    "late_cut": [
        "FOUNDATIONAL: Wait for the delivery to come close to your body.",
        "FOUNDATIONAL: Maintain a stable base on your back foot.",
        "TECHNICAL: Slice behind square with a sharp wrist movement.",
        "TECHNICAL: Avoid over-extending; keep the action tidy.",
        "TECHNICAL: Guide the pace rather than hitting hard.",
        "TECHNICAL: Use a high-to-low blade movement.",
        "ELITE: Open the face of the bat at the last possible micro-second.",
        "ELITE: Keep your weight primarily on the back foot.",
        "ELITE: Keep your eyes focused on the bat's edge at impact.",
        "ELITE: Your top hand should lead the direction."
    ],
    "lofted": [
        "FOUNDATIONAL: Full extension of your arms provides power.",
        "FOUNDATIONAL: Keep your head still to maintain sight.",
        "TECHNICAL: Ensure a smooth, high follow-through.",
        "TECHNICAL: Hold your shape even after the swing.",
        "TECHNICAL: Pivot on your front foot for shoulder rotation.",
        "TECHNICAL: Focus on timing and a clean swing arc.",
        "ELITE: Clear your front leg to create a wider swing path.",
        "ELITE: The power should come from a vertical swing plane.",
        "ELITE: Keep your eyes on the target until the follow-through.",
        "ELITE: Maintain a firm grip to resist the strike force."
    ],
    "pull": [
        "FOUNDATIONAL: Get your weight onto the back foot early.",
        "FOUNDATIONAL: Step back and across to stabilize gravity.",
        "TECHNICAL: Extend your arms fully for a wider swing arc.",
        "TECHNICAL: Pivot your front foot to open up the hips.",
        "TECHNICAL: Roll your wrists over the impact to keep it flat.",
        "TECHNICAL: Ensure your head stays over the back foot.",
        "ELITE: Your shoulders should rotate as a single unit.",
        "ELITE: The swing should follow a high-to-low path.",
        "ELITE: Focus on hitting in front of square leg for safety.",
        "ELITE: Keep your front elbow pointing toward the target."
    ],
    "square_cut": [
        "FOUNDATIONAL: Step back and across to create room.",
        "FOUNDATIONAL: Transfer weight onto the back foot.",
        "TECHNICAL: Swing vertically from high to low.",
        "TECHNICAL: Roll your wrists at impact to suppress bounce.",
        "TECHNICAL: Keep your arms fully extended away from the body.",
        "TECHNICAL: Point your front shoulder toward the point region.",
        "ELITE: Focus on a clean lateral movement of the bat.",
        "ELITE: Avoid chasing deliveries that are too wide.",
        "ELITE: Your hands should move from high to low for placement.",
        "ELITE: Ensure your back foot is parallel to the crease."
    ],
    "straight": [
        "FOUNDATIONAL: Present the full face of the bat to the front.",
        "FOUNDATIONAL: Stay balanced on your front foot.",
        "TECHNICAL: Follow through vertically with a high elbow.",
        "TECHNICAL: Keep your head forward and over the impact.",
        "TECHNICAL: Ensure your shoulders are level and aligned.",
        "TECHNICAL: Avoid leaning across the line; stay centered.",
        "ELITE: Focus on pushing the bat through the line.",
        "ELITE: Maintain a relaxed top-hand grip for better touch.",
        "ELITE: Your hands should finish high toward the bowler.",
        "ELITE: Keep your knees flexed for minor adjustments."
    ],
    "sweep": [
        "FOUNDATIONAL: Get low on your back knee early.",
        "FOUNDATIONAL: Reach forward and sweep horizontally.",
        "TECHNICAL: Keep your head forward over the front knee.",
        "TECHNICAL: Roll your wrists at impact to keep it grounded.",
        "TECHNICAL: Ensure your front foot points to square leg.",
        "TECHNICAL: Focus on contacting well in front of the pad.",
        "ELITE: Keep your eyes level even while crouching.",
        "ELITE: Ensure your arms are fully extended.",
        "ELITE: Maintain soft wrists to control the placement.",
        "ELITE: Focus on torso and arm rotation for power."
    ]
}

def calculate_3d_angle(a, b, c) -> float:
    """Calculates the true 3D Euclidean angle at joint b in degrees (landmarks with x, y, z)."""
    az = getattr(a, 'z', 0.0)
    bz = getattr(b, 'z', 0.0)
    cz = getattr(c, 'z', 0.0)

    ba = np.array([a.x - b.x, a.y - b.y, az - bz], dtype=np.float32)
    bc = np.array([c.x - b.x, c.y - b.y, cz - bz], dtype=np.float32)

    norm_ba = np.linalg.norm(ba)
    norm_bc = np.linalg.norm(bc)

    if norm_ba < 1e-5 or norm_bc < 1e-5:
        return 0.0

    cos_angle = np.dot(ba, bc) / (norm_ba * norm_bc)
    cos_angle = np.clip(cos_angle, -1.0, 1.0)

    angle = np.arccos(cos_angle) * (180.0 / np.pi)
    return float(angle)


def _angle_pts(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> float:
    """Angle at b (degrees) between points a and c, for numpy 2D/3D points."""
    ba, bc = a - b, c - b
    nba, nbc = float(np.linalg.norm(ba)), float(np.linalg.norm(bc))
    if nba < 1e-9 or nbc < 1e-9:
        return 0.0
    cos_angle = float(np.clip(np.dot(ba, bc) / (nba * nbc), -1.0, 1.0))
    return float(math.degrees(math.acos(cos_angle)))


# ──────────────────────────────────────────────────────────────────────────────
# Measurement (what the body is doing) - no judgement here
# ──────────────────────────────────────────────────────────────────────────────

# Keys that describe the verdict, not the measurement (stripped when re-judging).
_VERDICT_KEYS = (
    "error_detected", "error_code", "priority_tip", "correction_cue",
    "errors", "warnings", "checks", "live_checklist", "head_over_knee",
)
# Numeric metrics that are median-aggregated across a swing.
_NUMERIC_KEYS = (
    "elbow_angle", "elbow_elevation", "knee_angle", "trail_knee_angle", "spine_angle",
    "head_knee_gap", "head_tilt", "arm_extension", "bat_pad_gap", "stride_ratio",
)


def _round(value: Optional[float], digits: int = 1) -> Optional[float]:
    return None if value is None else round(float(value), digits)


def _resolve_left_is_lead(stance: Optional[str], mirrored: bool) -> Optional[bool]:
    """Right-hand batters lead with the LEFT side, left-hand batters with the RIGHT.

    ``mirrored`` is True if the image fed to the pose model was horizontally flipped
    (MediaPipe then swaps anatomical left/right). Returns None if stance is unknown.
    """
    s = (stance or "").strip().lower()
    if "left" in s:
        left_lead = False
    elif "right" in s:
        left_lead = True
    else:
        return None
    return (not left_lead) if mirrored else left_lead


def measure_pose(
    landmarks_2d,
    world_landmarks=None,
    frame_size: Optional[Tuple[float, float]] = None,
    stance: Optional[str] = None,
    mirrored: bool = False,
    bat_data: Optional[Dict] = None,
    practice_mode: str = "no_bat",
) -> Optional[Dict[str, Any]]:
    """Measure body geometry for one frame. Returns None if the body is not usable.

    Geometry is computed in *pixel* space using ``frame_size=(width, height)`` so the
    4:3 (or portrait) aspect of the image cannot distort angles and ratios. Joints that
    are not visible are reported as ``None`` - never as a default value.
    """
    lm = landmarks_2d
    w, h = (float(frame_size[0]), float(frame_size[1])) if frame_size else (1.0, 1.0)
    use_world = world_landmarks is not None

    def P(i) -> np.ndarray:
        l = lm[i]
        return np.array([l.x * w, l.y * h, getattr(l, "z", 0.0) * w], dtype=float)

    def V(i) -> float:
        return float(getattr(lm[i], "visibility", 1.0))

    def WP(i) -> np.ndarray:
        l = world_landmarks[i]
        return np.array([l.x, l.y, l.z], dtype=float)

    def pt3(i) -> np.ndarray:
        return WP(i) if use_world else P(i)

    L, R = PoseLandmark, PoseLandmark
    sh_vis = (V(L.LEFT_SHOULDER), V(R.RIGHT_SHOULDER))
    hip_vis = (V(L.LEFT_HIP), V(R.RIGHT_HIP))
    # Near shoulder must be clear; the far one may be partly hidden in a side view.
    if max(sh_vis) < 0.60 or min(sh_vis) < 0.30 or max(hip_vis) < 0.40:
        return None

    mid_sh = (P(L.LEFT_SHOULDER) + P(R.RIGHT_SHOULDER)) / 2.0
    mid_hip = (P(L.LEFT_HIP) + P(R.RIGHT_HIP)) / 2.0
    torso_vec = mid_sh - mid_hip
    torso_px = float(np.hypot(torso_vec[0], torso_vec[1]))
    if torso_px / h < 0.10:        # too small / not standing
        return None

    shoulder_w_px = abs(P(L.LEFT_SHOULDER)[0] - P(R.RIGHT_SHOULDER)[0])
    shoulder_ratio = shoulder_w_px / max(torso_px, 1e-6)
    if shoulder_ratio < VIEW_SIDE_MAX_RATIO:
        view = "side"       # shoulders overlap: the bowler direction is mostly depth
    elif shoulder_ratio > VIEW_FRONT_MIN_RATIO:
        view = "front"
    else:
        view = "oblique"

    # 1. Lead side: from the stance if known, otherwise (legacy) from visibility.
    left_lead = _resolve_left_is_lead(stance, mirrored)
    if left_lead is None:
        vis_diff = (V(L.LEFT_ELBOW) + V(L.LEFT_WRIST)) - (V(R.RIGHT_ELBOW) + V(R.RIGHT_WRIST))
        if abs(vis_diff) > 0.05:
            left_lead = vis_diff > 0
        else:
            left_lead = P(L.LEFT_SHOULDER)[0] <= P(R.RIGHT_SHOULDER)[0]
    pick = (lambda l_idx, r_idx: l_idx if left_lead else r_idx)
    pick_trail = (lambda l_idx, r_idx: r_idx if left_lead else l_idx)

    lead_sh, lead_el, lead_wr = (pick(L.LEFT_SHOULDER, R.RIGHT_SHOULDER),
                                 pick(L.LEFT_ELBOW, R.RIGHT_ELBOW),
                                 pick(L.LEFT_WRIST, R.RIGHT_WRIST))
    lead_hip, lead_knee, lead_ankle = (pick(L.LEFT_HIP, R.RIGHT_HIP),
                                       pick(L.LEFT_KNEE, R.RIGHT_KNEE),
                                       pick(L.LEFT_ANKLE, R.RIGHT_ANKLE))
    trail_sh = pick_trail(L.LEFT_SHOULDER, R.RIGHT_SHOULDER)
    trail_hip, trail_knee, trail_ankle = (pick_trail(L.LEFT_HIP, R.RIGHT_HIP),
                                          pick_trail(L.LEFT_KNEE, R.RIGHT_KNEE),
                                          pick_trail(L.LEFT_ANKLE, R.RIGHT_ANKLE))

    # 2. Signed trunk lean towards the bowler. "Towards the bowler" is the direction
    #    of the lead shoulder, which is only visible in-plane when the shoulders are
    #    separated in the image (not when the camera looks along the pitch).
    forward_sign = 0.0
    if view != "side":
        dx_sh = P(lead_sh)[0] - P(trail_sh)[0]
        forward_sign = 1.0 if dx_sh > 0 else (-1.0 if dx_sh < 0 else 0.0)
    lean_deg = None
    if forward_sign != 0.0:
        lean_deg = math.degrees(math.atan2((mid_sh[0] - mid_hip[0]) * forward_sign, -torso_vec[1]))

    # 3. Lead arm.
    elbow_angle = elbow_elevation = None
    arm_extension = 0.0
    arm_vis_ok = V(lead_el) >= 0.40 and V(lead_wr) >= 0.40 and V(lead_sh) >= 0.30
    if arm_vis_ok:
        elbow_angle = _angle_pts(pt3(lead_sh), pt3(lead_el), pt3(lead_wr))
        upper2d = P(lead_el)[:2] - P(lead_sh)[:2]
        n_upper = float(np.linalg.norm(upper2d))
        if n_upper > 1e-6:
            elbow_elevation = float(np.clip(-upper2d[1] / n_upper, -1.0, 1.0))
        s3, e3, w3 = pt3(lead_sh), pt3(lead_el), pt3(lead_wr)
        total_arm = max(float(np.linalg.norm(e3 - s3) + np.linalg.norm(w3 - e3)), 1e-9)
        arm_extension = float(np.clip(np.linalg.norm(w3 - s3) / total_arm, 0.0, 1.0))
    else:
        arm_extension = None

    # 4. Knees (each reported only if actually visible).
    lead_knee_angle = trail_knee_angle = None
    if V(lead_knee) > 0.40 and V(lead_ankle) > 0.35 and V(lead_hip) > 0.30:
        lead_knee_angle = _angle_pts(pt3(lead_hip), pt3(lead_knee), pt3(lead_ankle))
    if V(trail_knee) > 0.40 and V(trail_ankle) > 0.35 and V(trail_hip) > 0.30:
        trail_knee_angle = _angle_pts(pt3(trail_hip), pt3(trail_knee), pt3(trail_ankle))

    # 5. Head over the lead knee along the bowler direction (signed, torso lengths).
    head_knee_gap = None
    if forward_sign != 0.0 and lead_knee_angle is not None and V(L.NOSE) >= 0.50:
        head_knee_gap = float((P(L.NOSE)[0] - P(lead_knee)[0]) * forward_sign / max(torso_px, 1e-6))

    # 6. Head roll from the ear line (needs both ears visible and apart).
    head_tilt = None
    if V(L.LEFT_EAR) >= 0.50 and V(R.RIGHT_EAR) >= 0.50:
        d = P(R.RIGHT_EAR) - P(L.LEFT_EAR)
        if math.hypot(d[0], d[1]) >= 0.03 * h:
            ang = math.degrees(math.atan2(d[1], d[0]))
            head_tilt = abs(((ang + 90.0) % 180.0) - 90.0)

    # 7. Stride and (heuristic) weight distribution.
    stride_ratio = None
    if V(lead_ankle) > 0.35 and V(trail_ankle) > 0.35:
        stride_ratio = abs(P(lead_ankle)[0] - P(trail_ankle)[0]) / max(torso_px, 1e-6)
    weight_distribution = "Balanced Stance"
    if lead_knee_angle is not None:
        if lead_knee_angle < 155.0 and lean_deg is not None and lean_deg > 8.0:
            weight_distribution = "Front Foot Weighted"
        elif (trail_knee_angle is not None and trail_knee_angle < 150.0) or (lean_deg is not None and lean_deg < 3.0):
            weight_distribution = "Back Foot Anchored"

    # 8. Bat-to-body kinematics (with-bat mode only). bat_data is normalised over the
    #    SAME frame the pose model saw, so it shares this coordinate space.
    has_bat = (practice_mode == "with_bat") and bool(bat_data and bat_data.get("detected"))
    bat_pad_gap = bat_rel_spine_deg = bat_is_vertical = None
    if has_bat:
        center = bat_data.get("center")
        if center and V(lead_knee) > 0.30:
            bat_px = np.array([center[0] * w, center[1] * h])
            bat_pad_gap = float(np.linalg.norm(bat_px - P(lead_knee)[:2]) / max(torso_px, 1e-6))
        blade_angle = bat_data.get("blade_angle", 90.0)
        spine_dir_deg = math.degrees(math.atan2(-torso_vec[1], torso_vec[0])) % 180.0
        bat_rel_spine_deg = abs(blade_angle - spine_dir_deg)
        if "is_vertical" in bat_data:
            bat_is_vertical = bool(bat_data["is_vertical"])

    lw = lm[lead_wr]
    lead_wrist_px = P(lead_wr)
    return {
        "body_detected": True,
        "is_3d": use_world,
        "practice_mode": practice_mode,
        "lead_side": "left" if left_lead else "right",
        "view": view,
        "torso_px": round(torso_px, 2),
        "elbow_angle": _round(elbow_angle),
        "elbow_elevation": _round(elbow_elevation, 2),
        "knee_angle": _round(lead_knee_angle),
        "trail_knee_angle": _round(trail_knee_angle),
        "knee_visible": lead_knee_angle is not None,
        "trail_knee_visible": trail_knee_angle is not None,
        "spine_angle": _round(lean_deg),
        "head_tilt": _round(head_tilt),
        "head_knee_gap": _round(head_knee_gap, 2),
        "stride_ratio": _round(stride_ratio, 2),
        "arm_extension": _round(arm_extension, 2),
        "weight_distribution": weight_distribution,
        "bat_pad_gap": _round(bat_pad_gap, 2),
        "bat_rel_spine_deg": _round(bat_rel_spine_deg),
        "bat_is_vertical": bat_is_vertical,
        "bat_aligned": (bool(bat_data.get("alignment_match", True)) if has_bat else None),
        "wrist_pos": (float(lw.x), float(lw.y)),
        "wrist_pos_torso": (float(lead_wrist_px[0] / max(torso_px, 1e-6)),
                            float(lead_wrist_px[1] / max(torso_px, 1e-6))),
    }


# ──────────────────────────────────────────────────────────────────────────────
# Judgement (is that acceptable for this person and this shot?)
# ──────────────────────────────────────────────────────────────────────────────

def _spec_for(shot: str, check_id: str, practice_mode: str, baseline: Optional[Dict]) -> Tuple[Dict, float]:
    spec = dict(CHECK_SPECS[check_id])
    spec.update(SHOT_OVERRIDES.get((shot, check_id), {}))
    # Mobility baseline: a naturally straighter stance widens the knee *warn* band by a
    # bounded amount. The error limit is never moved.
    if check_id in ("knee", "knee_defense") and baseline and baseline.get("lead_knee_rest") is not None:
        relax = min(BASELINE_MAX_RELAX_DEG, max(0.0, float(baseline["lead_knee_rest"]) - KNEE_REFERENCE_REST_DEG))
        spec["warn"] = min(spec["warn"] + relax, spec["err"] - 1.0)
    slack = float(spec.get("slack", 0.0)) if practice_mode == "no_bat" else 0.0
    return spec, slack


def _status(value, spec: Dict, slack: float) -> Optional[str]:
    """ok / warn / error, or None when the metric could not be measured."""
    if value is None:
        return None
    if spec.get("kind") == "bat_must_be":
        return "ok" if bool(value) == spec["must"] else "error"
    warn, err = spec["warn"], spec["err"]
    if spec["dir"] == "min":
        if err is not None and value < err:
            return "error"
        return "warn" if value < warn - slack else "ok"
    if err is not None and value > err:
        return "error"
    return "warn" if value > warn + slack else "ok"


def evaluate_form(
    metrics: Dict[str, Any],
    target_shot: str,
    practice_mode: str = "no_bat",
    baseline: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Judge measured metrics for a shot. Returns per-check statuses and findings."""
    checks: Dict[str, Optional[str]] = {}
    findings: List[Dict[str, Any]] = []
    has_bat = practice_mode == "with_bat"
    for check_id in SHOT_PLAN.get(target_shot, ["head_tilt"]):
        spec, slack = _spec_for(target_shot, check_id, practice_mode, baseline)
        if spec.get("kind") == "bat_must_be" and not has_bat:
            checks[check_id] = None
            continue
        value = metrics.get(spec["metric"])
        status = _status(value, spec, slack)
        checks[check_id] = status
        if status in ("warn", "error"):
            code = spec["codes"][1 if status == "error" else 0]
            tip, cue = FINDING_TEXT[code]
            findings.append({
                "code": code, "severity": status, "check": check_id, "value": value,
                "tip": tip, "cue": cue, "codes": spec["codes"],
            })
    findings.sort(key=lambda f: 0 if f["severity"] == "error" else 1)   # stable: keeps plan order
    return {"checks": checks, "findings": findings}


def _compose(metrics: Dict[str, Any], verdict: Dict[str, Any], target_shot: str) -> Dict[str, Any]:
    """Merge measurements and the verdict into the public biometrics dict."""
    out = {k: v for k, v in metrics.items() if k not in _VERDICT_KEYS}
    checks = verdict["checks"]
    findings = verdict["findings"]
    errors = [f for f in findings if f["severity"] == "error"]
    warns = [f for f in findings if f["severity"] == "warn"]
    head = errors[0] if errors else (warns[0] if warns else None)

    def group_ok(group: Tuple[str, ...]) -> bool:
        return all(checks.get(c) in (None, "ok") for c in group)

    live_checklist = {key: group_ok(group) for key, group in CHECKLIST_GROUPS.items()}
    # Bat blade alignment is judged by the detector (with-bat mode only).
    live_checklist["blade_ok"] = True if metrics.get("bat_aligned") is None else bool(metrics["bat_aligned"])

    out.update({
        "head_over_knee": checks.get("head_gap") in (None, "ok"),
        "error_detected": bool(errors),
        "error_code": errors[0]["code"] if errors else "NONE",
        "priority_tip": head["tip"] if head else None,
        "correction_cue": head["cue"] if head else "Maintain this rhythm and balance!",
        "errors": [{"code": f["code"], "check": f["check"], "tip": f["tip"], "cue": f["cue"]} for f in errors],
        "warnings": [{"code": f["code"], "check": f["check"], "tip": f["tip"], "cue": f["cue"]} for f in warns],
        "checks": checks,
        "live_checklist": live_checklist,
    })
    return out


def extract_biometrics(
    landmarks_2d,
    target_shot: str,
    world_landmarks=None,
    bat_data: Optional[Dict] = None,
    practice_mode: str = "no_bat",
    *,
    stance: Optional[str] = None,
    frame_size: Optional[Tuple[float, float]] = None,
    baseline: Optional[Dict] = None,
    mirrored: bool = False,
) -> Optional[Dict]:
    """Measure and judge one frame.

    Args:
        landmarks_2d:    MediaPipe 33-point landmarks (normalised coordinates).
        target_shot:     Drill target (e.g. 'cover', 'pull', 'sweep').
        world_landmarks: MediaPipe 3D world landmarks (metres) for true joint angles.
        bat_data:        YOLO-OBB telemetry (with-bat mode only; same frame as the pose).
        practice_mode:   'with_bat' (bat checks active) or 'no_bat' (shadow practice:
                         bat checks off, *warn* bands widened - error limits unchanged).
        stance:          'Right-Hand Batter' / 'Left-Hand Batter'. Decides the lead side.
        frame_size:      (width, height) of the image the pose model saw. Required for
                         correct angles on non-square frames.
        baseline:        Optional per-user baseline (see BaselineCalibrator).
        mirrored:        True if the pose model saw a horizontally flipped image.

    Returns: biometrics dict, or None if the body is too occluded to measure.
    """
    m = measure_pose(landmarks_2d, world_landmarks, frame_size, stance, mirrored, bat_data, practice_mode)
    if m is None:
        return None
    return _compose(m, evaluate_form(m, target_shot, practice_mode, baseline), target_shot)


# ──────────────────────────────────────────────────────────────────────────────
# Per-user baseline and per-swing aggregation
# ──────────────────────────────────────────────────────────────────────────────

def _median(values: List[Optional[float]]) -> Optional[float]:
    vals = [float(v) for v in values if v is not None]
    return float(np.median(vals)) if vals else None


class BaselineCalibrator:
    """Learns a light personal baseline from calm (pre-swing) frames.

    Only the resting lead-knee angle is tracked: a user whose natural stance is
    straighter gets a bounded wider knee *warn* band. Body-size differences need no
    calibration because every metric is an angle or a ratio of the user's own segments.
    """

    def __init__(self, min_samples: int = 20, max_samples: int = 90):
        self.min_samples = min_samples
        self._knee: deque = deque(maxlen=max_samples)

    def add(self, bio: Optional[Dict]) -> None:
        if bio and bio.get("knee_angle") is not None:
            self._knee.append(float(bio["knee_angle"]))

    @property
    def baseline(self) -> Optional[Dict]:
        if len(self._knee) < self.min_samples:
            return None
        return {"lead_knee_rest": float(np.median(self._knee)), "samples": len(self._knee)}

    def reset(self) -> None:
        self._knee.clear()


class SwingAggregator:
    """Buffers per-frame biometrics through a swing and judges the impact region."""

    def __init__(self, max_frames: int = 180):
        self._frames: deque = deque(maxlen=max_frames)

    def reset(self) -> None:
        self._frames.clear()

    def add(self, bio: Optional[Dict], speed: float) -> None:
        if bio and bio.get("body_detected"):
            self._frames.append((float(speed), bio))

    def __len__(self) -> int:
        return len(self._frames)

    def summarise(self, target_shot: str, practice_mode: str = "no_bat",
                  baseline: Optional[Dict] = None) -> Optional[Dict]:
        frames = list(self._frames)
        if not frames:
            return None
        if len(frames) < MIN_SWING_FRAMES:
            return frames[-1][1]

        peak = max(s for s, _ in frames)
        region = [(s, b) for s, b in frames if s >= IMPACT_REGION_SPEED_SHARE * peak] or frames
        rep = max(region, key=lambda sb: sb[0])[1]

        metrics = {k: v for k, v in rep.items() if k not in _VERDICT_KEYS}
        for key in _NUMERIC_KEYS:
            metrics[key] = _round(_median([b.get(key) for _, b in region]), 2)
        bat_votes = [b.get("bat_is_vertical") for _, b in region if b.get("bat_is_vertical") is not None]
        if bat_votes:
            metrics["bat_is_vertical"] = Counter(bat_votes).most_common(1)[0][0]

        verdict = evaluate_form(metrics, target_shot, practice_mode, baseline)

        # An error counts only if it persists across the impact region; a single noisy
        # frame is demoted to advice.
        needed = max(2, math.ceil(ERROR_PERSISTENCE_SHARE * len(region)))
        for f in verdict["findings"]:
            if f["severity"] != "error":
                continue
            hits = sum(1 for _, b in region if (b.get("checks") or {}).get(f["check"]) == "error")
            if hits < needed:
                f["severity"] = "warn"
                f["code"] = f["codes"][0]
                f["tip"], f["cue"] = FINDING_TEXT[f["code"]]
                verdict["checks"][f["check"]] = "warn"
        verdict["findings"].sort(key=lambda f: 0 if f["severity"] == "error" else 1)
        out = _compose(metrics, verdict, target_shot)
        out["swing_frames"] = len(region)
        return out


class SwingTracker:
    """Swing detection + calibration + aggregation, driven by one call per frame.

    Wrist speed is measured in torso-lengths per second, so it does not depend on
    camera distance, resolution or frame rate.
    """

    def __init__(self):
        self.target_shot = "cover"
        self.practice_mode = "no_bat"
        self.calibrator = BaselineCalibrator()
        self._agg = SwingAggregator()
        self._reset_state()

    def _reset_state(self) -> None:
        self.state = "IDLE"
        self._prev_pos = None
        self._prev_side = None
        self._prev_t = None
        self._speeds: deque = deque()
        self._start_t = 0.0
        self._last_seen_t = 0.0
        self._cooldown_until = 0.0
        self._agg.reset()

    def configure(self, target_shot: str, practice_mode: str) -> None:
        """Call whenever the drill changes; abandons any swing in progress."""
        if target_shot != self.target_shot or practice_mode != self.practice_mode:
            self.target_shot, self.practice_mode = target_shot, practice_mode
            self._reset_state()

    @property
    def baseline(self) -> Optional[Dict]:
        return self.calibrator.baseline

    def update(self, bio: Optional[Dict], t: float) -> Optional[Dict]:
        """Feed one frame. Returns the judged swing summary when a swing completes."""
        if not bio or not bio.get("body_detected"):
            if self.state == "SWINGING" and t - self._last_seen_t > 1.0:
                self._reset_state()
            self._prev_pos = None
            return None
        self._last_seen_t = t

        pos, side = bio["wrist_pos_torso"], bio.get("lead_side")
        speed = 0.0
        if self._prev_pos is not None and self._prev_side == side and self._prev_t is not None and t > self._prev_t:
            dt = max(t - self._prev_t, 1.0 / 60.0)
            speed = math.hypot(pos[0] - self._prev_pos[0], pos[1] - self._prev_pos[1]) / dt
        self._prev_pos, self._prev_side, self._prev_t = pos, side, t

        self._speeds.append((t, speed))
        while self._speeds and t - self._speeds[0][0] > SWING_SMOOTH_WINDOW_S:
            self._speeds.popleft()
        smooth = sum(s for _, s in self._speeds) / len(self._speeds)

        if t < self._cooldown_until:
            return None

        if self.state == "IDLE":
            if smooth < SWING_START_TORSO_PER_S * 0.5:
                self.calibrator.add(bio)
            if smooth > SWING_START_TORSO_PER_S:
                self.state = "SWINGING"
                self._start_t = t
                self._agg.reset()
                self._agg.add(bio, speed)
            return None

        self._agg.add(bio, speed)
        duration = t - self._start_t
        if smooth < SWING_END_TORSO_PER_S and duration >= SWING_MIN_DURATION_S:
            summary = self._agg.summarise(self.target_shot, self.practice_mode, self.baseline)
            self._agg.reset()
            self.state = "IDLE"
            self._cooldown_until = t + SWING_COOLDOWN_S
            return summary
        if duration > SWING_MAX_DURATION_S:
            self._agg.reset()
            self.state = "IDLE"
        return None


# ──────────────────────────────────────────────────────────────────────────────
# Coaching feedback
# ──────────────────────────────────────────────────────────────────────────────

# In shadow practice the classifier often splits probability between neighbouring
# shots; accept the drill when the target is a genuine near-tie with the top class.
SHADOW_NEAR_TIE_MIN_TARGET_PROB = 0.22
SHADOW_NEAR_TIE_MIN_RATIO = 0.60
SUCCESS_MIN_CONFIDENCE = {"no_bat": 0.28, "with_bat": 0.35}


def get_coaching_feedback(
    detected_shot: str,
    target_shot: str,
    confidence: float,
    bio_data: Optional[Dict],
    bat_data: Optional[Dict] = None,
    practice_mode: str = "no_bat",
    top_confidence: Optional[float] = None,
) -> Dict:
    """
    Evaluates the detected stroke vs the target drill, prioritising:
      1. Stroke mismatch (wrong shot played)
      2. Biomechanical faults (hard-limit errors only)
      3. Bat blade alignment
      4. Success (with any soft advice attached)

    ``confidence`` is the classifier probability of the *target* shot. ``top_confidence``
    is the probability of the winning class; pass it to let shadow practice accept a
    genuine near-tie. Without it a mismatch is always reported.
    """
    all_tips = COACHING_TIPS.get(target_shot, [])
    if confidence < 0.40:
        eligible_tips, tier = all_tips[0:2], "Foundational"
    elif confidence < 0.70:
        eligible_tips, tier = all_tips[2:6], "Technical"
    else:
        eligible_tips, tier = all_tips[6:], "Elite"

    shuffled_tips = random.sample(eligible_tips, min(len(eligible_tips), 3))
    event_id = str(uuid.uuid4())

    has_bio_error = bool(bio_data and bio_data.get("error_detected"))
    bio_tip = bio_data.get("priority_tip") if bio_data else None
    bio_error_code = bio_data.get("error_code", "BIOMECHANICAL_ERROR") if bio_data else "NONE"
    bio_correction_cue = bio_data.get("correction_cue") if bio_data else None
    warnings = (bio_data.get("warnings") or []) if bio_data else []

    # Case 1: Wrong stroke detected
    near_tie = (
        practice_mode == "no_bat"
        and top_confidence is not None
        and confidence >= SHADOW_NEAR_TIE_MIN_TARGET_PROB
        and confidence >= SHADOW_NEAR_TIE_MIN_RATIO * top_confidence
    )
    if detected_shot != target_shot and not near_tie:
        det_name = detected_shot.replace('_', ' ').title()
        tgt_name = target_shot.replace('_', ' ').title()
        return {
            "id": event_id,
            "status": "wrong_shot",
            "is_correct": False,
            "error_code": "STROKE_MISMATCH",
            "tier": "Stroke Mismatch",
            "message": f"Wrong Shot: Detected {det_name} instead of {tgt_name}.",
            "correction_cue": f"Re-align your swing plane for a {tgt_name}.",
            "tips": [f"Adjust swing trajectory to match {tgt_name} plane."] + shuffled_tips[:1],
        }

    # Case 2: Hard-limit biomechanical fault
    if has_bio_error and bio_tip:
        return {
            "id": event_id,
            "status": "form_error",
            "is_correct": False,
            "error_code": bio_error_code,
            "tier": "Biomechanical Correction",
            "message": "Form Alert: Key technical adjustment required.",
            "correction_cue": bio_correction_cue or bio_tip,
            "tips": [bio_tip] + shuffled_tips[:1],
        }

    # Case 3: Bat blade alignment (with-bat mode only)
    if practice_mode == "with_bat" and bat_data and bat_data.get("detected"):
        if not bat_data.get("alignment_match"):
            target_name = target_shot.replace('_', ' ').title()
            vertical_shots = ["cover", "straight", "defense", "lofted"]
            expected_plane = "vertical down the ground" if target_shot in vertical_shots else "horizontal across the line"
            return {
                "id": event_id,
                "status": "form_error",
                "is_correct": False,
                "error_code": "BLADE_ALIGNMENT_MISMATCH",
                "tier": "Bat Blade Alignment",
                "message": f"Blade Angle Alert: Present bat face {expected_plane}.",
                "correction_cue": f"Rotate bat face {expected_plane} ({bat_data.get('blade_angle', 0)}° detected).",
                "tips": [f"Adjust blade orientation ({bat_data.get('blade_angle', 0)}°) to match the {target_name} plane."] + shuffled_tips[:1],
            }

    # Case 4: Target stroke with sufficient confidence and no hard-limit fault
    if confidence >= SUCCESS_MIN_CONFIDENCE.get(practice_mode, 0.35):
        bat_checked = practice_mode == "with_bat" and bool(bat_data and bat_data.get("detected"))
        if warnings:
            msg = "Clean Shot! One thing to polish for next time."
            tips = [warnings[0]["tip"]] + shuffled_tips[:2]
            cue = warnings[0]["cue"]
        else:
            if confidence > 0.65:
                msg = ("Textbook Execution! Body & bat alignment verified." if bat_checked
                       else "Textbook Execution! Body mechanics look solid.")
            else:
                msg = "Clean Shot! Form criteria verified."
            tips = shuffled_tips
            cue = bio_correction_cue or "Hold your shape and balance through the follow-through."
        return {
            "id": event_id,
            "status": "success",
            "is_correct": True,
            "error_code": "NONE",
            "tier": tier,
            "message": msg,
            "correction_cue": cue,
            "tips": tips,
        }

    # Case 5: Low confidence or uncertain stroke
    return {
        "id": event_id,
        "status": "uncertain",
        "is_correct": False,
        "error_code": "LOW_CONFIDENCE",
        "tier": tier,
        "message": f"Shot Attempt Logged: Confidence low ({int(confidence * 100)}%). Commit to the stroke.",
        "correction_cue": "Commit fully through the swing with firm wrists.",
        "tips": shuffled_tips,
    }
