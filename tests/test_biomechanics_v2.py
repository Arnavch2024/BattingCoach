"""
Regression + behaviour tests for the v2 biomechanics engine.

Each test pins either a bug found in the audit (fabricated defaults, unsigned lean,
aspect-ratio distortion, HUD/error mismatch, lead-side flip, shadow-mode mismatch) or one
of the "flexible but not gullible" behaviours (scale invariance, bounded baseline,
persistent errors only, view gating).
"""

import json
import math
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from biomechanics import (  # noqa: E402
    BaselineCalibrator,
    PoseLandmark as P,
    SwingAggregator,
    SwingTracker,
    extract_biometrics,
    get_coaching_feedback,
)
from tests.test_biomechanics import Landmark, create_synthetic_landmarks  # noqa: E402


def with_knee_angle(angle_deg: float):
    """Synthetic batter whose lead (left) knee has the requested joint angle."""
    lm = create_synthetic_landmarks()
    # hip (0.46, 0.55) -> ankle (0.46, 0.88); knee at mid-height, pushed sideways.
    dx = 0.165 * math.tan(math.radians((180.0 - angle_deg) / 2.0))
    lm[P.LEFT_KNEE] = Landmark(0.46 + dx, 0.715, 0.0)
    return lm


class TestMeasurementHonesty(unittest.TestCase):
    def test_hidden_trail_knee_is_none_and_never_triggers_sweep_error(self):
        """Audit bug: a hidden trail knee defaulted to 155 deg and fired HIGH_BACK_KNEE_SWEEP."""
        lm = create_synthetic_landmarks()
        lm[P.RIGHT_KNEE].visibility = 0.1
        lm[P.RIGHT_ANKLE].visibility = 0.1
        bio = extract_biometrics(lm, "sweep", practice_mode="with_bat")
        self.assertIsNone(bio["trail_knee_angle"])
        self.assertFalse(bio["trail_knee_visible"])
        self.assertNotEqual(bio["error_code"], "HIGH_BACK_KNEE_SWEEP")
        self.assertNotIn("HIGH_BACK_KNEE_SWEEP", [w["code"] for w in bio["warnings"]])

    def test_hidden_lead_knee_is_none_not_a_made_up_angle(self):
        lm = create_synthetic_landmarks()
        lm[P.LEFT_KNEE].visibility = 0.1
        bio = extract_biometrics(lm, "cover")
        self.assertIsNone(bio["knee_angle"])
        self.assertFalse(bio["knee_visible"])
        self.assertIsNone(bio["head_knee_gap"])
        self.assertTrue(bio["live_checklist"]["knee_ok"])      # unknown is not a fault

    def test_unseen_arm_is_not_judged(self):
        lm = create_synthetic_landmarks()
        lm[P.LEFT_ELBOW].visibility = 0.1
        bio = extract_biometrics(lm, "cover")
        self.assertIsNone(bio["elbow_angle"])
        self.assertNotEqual(bio["error_code"], "LOW_ELBOW")

    def test_output_is_json_serialisable(self):
        bio = extract_biometrics(create_synthetic_landmarks(), "cover", practice_mode="with_bat",
                                 frame_size=(320, 240), stance="Right-Hand Batter")
        json.dumps(bio)    # must not raise (numpy scalars would)


class TestSpineLean(unittest.TestCase):
    UPPER_BODY = (P.NOSE, P.LEFT_EAR, P.RIGHT_EAR, P.LEFT_SHOULDER, P.RIGHT_SHOULDER,
                  P.LEFT_ELBOW, P.RIGHT_ELBOW, P.LEFT_WRIST, P.RIGHT_WRIST)

    def _lean_back(self, lm, shift=0.16):
        """Slide the whole upper body away from the lead shoulder (i.e. away from the bowler)."""
        for i in self.UPPER_BODY:
            lm[i].x += shift
        return lm

    def test_forward_lean_positive_backward_lean_negative(self):
        fwd = extract_biometrics(create_synthetic_landmarks(), "cover", practice_mode="with_bat")
        back = extract_biometrics(self._lean_back(create_synthetic_landmarks()), "cover", practice_mode="with_bat")
        self.assertGreater(fwd["spine_angle"], 10)
        self.assertLess(back["spine_angle"], -10)

    def test_leaning_back_on_a_drive_is_a_hard_error(self):
        bio = extract_biometrics(self._lean_back(create_synthetic_landmarks()), "cover", practice_mode="with_bat")
        self.assertTrue(bio["error_detected"])
        self.assertIn("LEANING_BACK", [e["code"] for e in bio["errors"]])
        self.assertFalse(bio["live_checklist"]["spine_ok"])

    def test_aspect_ratio_does_not_distort_lean(self):
        """A pose that is exactly 20 deg off vertical in PIXELS must read 20 deg on a 4:3 frame."""
        w, h = 320, 240
        dy_px = 0.4 * h
        dx_norm = dy_px * math.tan(math.radians(20.0)) / w
        lm = create_synthetic_landmarks()
        lm[P.LEFT_HIP], lm[P.RIGHT_HIP] = Landmark(0.46, 0.70), Landmark(0.54, 0.70)
        lm[P.LEFT_SHOULDER] = Landmark(0.50 - dx_norm - 0.10, 0.30)
        lm[P.RIGHT_SHOULDER] = Landmark(0.50 - dx_norm + 0.10, 0.30)
        corrected = extract_biometrics(lm, "cover", frame_size=(w, h), practice_mode="with_bat")
        naive = extract_biometrics(lm, "cover", practice_mode="with_bat")
        self.assertAlmostEqual(corrected["spine_angle"], 20.0, delta=0.3)
        self.assertGreater(abs(corrected["spine_angle"] - naive["spine_angle"]), 3.0)


class TestViewGating(unittest.TestCase):
    def test_camera_along_the_pitch_does_not_judge_lean_or_head_gap(self):
        """Shoulders overlapping = depth direction: lean / head-over-knee are unobservable."""
        lm = create_synthetic_landmarks()
        lm[P.LEFT_SHOULDER] = Landmark(0.44, 0.30)
        lm[P.RIGHT_SHOULDER] = Landmark(0.47, 0.30)      # 0.03 wide vs ~0.26 torso
        bio = extract_biometrics(lm, "cover", practice_mode="with_bat")
        self.assertEqual(bio["view"], "side")
        self.assertIsNone(bio["spine_angle"])
        self.assertIsNone(bio["head_knee_gap"])
        self.assertNotIn(bio["error_code"], ("LEANING_BACK", "HEAD_BEHIND_KNEE"))
        self.assertTrue(bio["live_checklist"]["spine_ok"])
        self.assertTrue(bio["live_checklist"]["head_ok"])


class TestLeadSide(unittest.TestCase):
    def _lm_right_arm_more_visible(self):
        lm = create_synthetic_landmarks()
        for i in (P.RIGHT_ELBOW, P.RIGHT_WRIST):
            lm[i].visibility = 0.99
        for i in (P.LEFT_ELBOW, P.LEFT_WRIST):
            lm[i].visibility = 0.60
        return lm

    def test_stance_decides_lead_side_not_visibility(self):
        lm = self._lm_right_arm_more_visible()
        rh = extract_biometrics(lm, "cover", stance="Right-Hand Batter")
        lh = extract_biometrics(lm, "cover", stance="Left-Hand Batter")
        self.assertEqual(rh["lead_side"], "left")
        self.assertEqual(lh["lead_side"], "right")

    def test_mirrored_input_swaps_sides(self):
        lm = create_synthetic_landmarks()
        a = extract_biometrics(lm, "cover", stance="Right-Hand Batter", mirrored=False)
        b = extract_biometrics(lm, "cover", stance="Right-Hand Batter", mirrored=True)
        self.assertNotEqual(a["lead_side"], b["lead_side"])

    def test_lead_side_is_stable_when_visibility_flickers(self):
        lm = create_synthetic_landmarks()
        sides = set()
        for vis_l, vis_r in [(0.90, 0.80), (0.80, 0.90), (0.85, 0.86), (0.7, 0.95)]:
            for i in (P.LEFT_ELBOW, P.LEFT_WRIST):
                lm[i].visibility = vis_l
            for i in (P.RIGHT_ELBOW, P.RIGHT_WRIST):
                lm[i].visibility = vis_r
            sides.add(extract_biometrics(lm, "cover", stance="Right-Hand Batter")["lead_side"])
        self.assertEqual(sides, {"left"})


class TestFlexibleButNotGullible(unittest.TestCase):
    def test_smaller_figure_same_pose_same_verdict(self):
        """Different body size / camera distance must not change angles or verdicts."""
        base = create_synthetic_landmarks()
        small = create_synthetic_landmarks()
        cx, cy = 0.50, 0.55
        for lm in small:
            lm.x = cx + (lm.x - cx) * 0.6
            lm.y = cy + (lm.y - cy) * 0.6
        a = extract_biometrics(base, "cover", practice_mode="with_bat")
        b = extract_biometrics(small, "cover", practice_mode="with_bat")
        for key in ("elbow_angle", "knee_angle", "spine_angle", "arm_extension"):
            self.assertAlmostEqual(a[key], b[key], delta=0.6, msg=key)
        self.assertEqual(a["checks"], b["checks"])

    def test_borderline_knee_is_advice_not_a_fault(self):
        bio = extract_biometrics(with_knee_angle(168), "cover", practice_mode="with_bat")
        self.assertFalse(bio["error_detected"])
        self.assertIn("STRAIGHT_KNEE", [w["code"] for w in bio["warnings"]])
        self.assertFalse(bio["live_checklist"]["knee_ok"])      # amber...
        self.assertIsNotNone(bio["priority_tip"])               # ...and there is always a tip

    def test_locked_knee_is_a_fault(self):
        bio = extract_biometrics(with_knee_angle(178), "cover", practice_mode="with_bat")
        self.assertTrue(bio["error_detected"])
        self.assertEqual(bio["error_code"], "STRAIGHT_KNEE")

    def test_hypermobile_baseline_widens_warn_but_never_the_error_limit(self):
        baseline = {"lead_knee_rest": 175.0}
        relaxed = extract_biometrics(with_knee_angle(168), "cover", practice_mode="with_bat", baseline=baseline)
        self.assertNotIn("STRAIGHT_KNEE", [w["code"] for w in relaxed["warnings"]])
        still_bad = extract_biometrics(with_knee_angle(178), "cover", practice_mode="with_bat", baseline=baseline)
        self.assertEqual(still_bad["error_code"], "STRAIGHT_KNEE")

    def test_shadow_practice_widens_advice_only(self):
        lm = with_knee_angle(168)           # warn with a bat, tolerated in shadow practice
        self.assertIn("STRAIGHT_KNEE", [w["code"] for w in
                                        extract_biometrics(lm, "cover", practice_mode="with_bat")["warnings"]])
        self.assertNotIn("STRAIGHT_KNEE", [w["code"] for w in
                                           extract_biometrics(lm, "cover", practice_mode="no_bat")["warnings"]])
        locked = with_knee_angle(178)       # error limit is identical in both modes
        for mode in ("with_bat", "no_bat"):
            self.assertEqual(extract_biometrics(locked, "cover", practice_mode=mode)["error_code"], "STRAIGHT_KNEE")

    def test_hud_and_tips_never_disagree(self):
        """If the HUD shows amber/red there is always a tip, and errors imply a red check."""
        for angle in range(120, 181, 3):
            bio = extract_biometrics(with_knee_angle(angle), "cover", practice_mode="with_bat")
            hud_bad = not all(bio["live_checklist"][k] for k in ("elbow_ok", "knee_ok", "head_ok", "spine_ok"))
            if hud_bad:
                self.assertIsNotNone(bio["priority_tip"], f"HUD amber without a tip at knee={angle}")
            if bio["error_detected"]:
                self.assertTrue(hud_bad)
            self.assertEqual(bio["live_checklist"]["knee_ok"], bio["checks"]["knee"] in (None, "ok"))

    def test_head_tilt_uses_ear_line(self):
        lm = create_synthetic_landmarks()
        lm[P.LEFT_EAR] = Landmark(0.40, 0.20)
        lm[P.RIGHT_EAR] = Landmark(0.46, 0.20)           # level
        self.assertAlmostEqual(extract_biometrics(lm, "pull")["head_tilt"], 0.0, delta=0.2)
        lm[P.RIGHT_EAR] = Landmark(0.46, 0.2 + 0.06 * math.tan(math.radians(18)))
        self.assertAlmostEqual(extract_biometrics(lm, "pull")["head_tilt"], 18.0, delta=0.5)


class TestSwingAggregation(unittest.TestCase):
    def _bio(self, knee_angle):
        return extract_biometrics(with_knee_angle(knee_angle), "cover", practice_mode="with_bat")

    def test_single_noisy_frame_does_not_create_an_error(self):
        agg = SwingAggregator()
        speeds = [3, 5, 7, 8, 8, 7, 6, 5, 4]
        for i, s in enumerate(speeds):
            agg.add(self._bio(178 if i == 4 else 135), s)
        out = agg.summarise("cover", "with_bat")
        self.assertFalse(out["error_detected"])
        self.assertLess(out["knee_angle"], 150)

    def test_sustained_fault_over_the_swing_is_reported(self):
        agg = SwingAggregator()
        for s in [3, 5, 7, 8, 8, 7, 6, 5, 4]:
            agg.add(self._bio(178), s)
        out = agg.summarise("cover", "with_bat")
        self.assertTrue(out["error_detected"])
        self.assertEqual(out["error_code"], "STRAIGHT_KNEE")

    def test_judges_the_impact_region_not_the_follow_through(self):
        agg = SwingAggregator()
        # Locked knee during the (slow) lead-in, good knee at the fast impact region.
        for knee, s in [(178, 0.5), (178, 0.6), (135, 7), (135, 8), (135, 8), (135, 7), (178, 0.5), (178, 0.4)]:
            agg.add(self._bio(knee), s)
        out = agg.summarise("cover", "with_bat")
        self.assertFalse(out["error_detected"])


class TestSwingTracker(unittest.TestCase):
    def _run(self, fps, swing_speed_torso_per_s=4.0, swing_s=0.5, idle_s=1.5, tail_s=1.5):
        tracker = SwingTracker()
        tracker.configure("cover", "with_bat")
        torso = 0.26
        dt = 1.0 / fps
        step = swing_speed_torso_per_s * torso * dt
        t, wx, results = 0.0, 0.34, []

        def frame():
            lm = create_synthetic_landmarks()
            lm[P.LEFT_WRIST] = Landmark(wx, 0.58)
            return extract_biometrics(lm, "cover", practice_mode="with_bat", stance="Right-Hand Batter")

        for _ in range(int(idle_s * fps)):
            t += dt
            tracker.update(frame(), t)
        for _ in range(int(swing_s * fps)):
            t += dt
            wx += step
            res = tracker.update(frame(), t)
            if res:
                results.append(res)
        for _ in range(int(tail_s * fps)):
            t += dt
            res = tracker.update(frame(), t)
            if res:
                results.append(res)
        return tracker, results

    def test_swing_detected_once_independent_of_frame_rate(self):
        for fps in (10, 20, 30):
            _, results = self._run(fps)
            self.assertEqual(len(results), 1, f"fps={fps}")

    def test_no_swing_when_standing_still(self):
        _, results = self._run(20, swing_speed_torso_per_s=0.0)
        self.assertEqual(results, [])

    def test_baseline_learned_from_calm_frames(self):
        tracker, _ = self._run(20)
        self.assertIsNotNone(tracker.baseline)
        self.assertIn("lead_knee_rest", tracker.baseline)

    def test_changing_drill_abandons_swing_in_progress(self):
        tracker = SwingTracker()
        tracker.configure("cover", "no_bat")
        tracker.state = "SWINGING"
        tracker.configure("pull", "no_bat")
        self.assertEqual(tracker.state, "IDLE")


class TestBaselineCalibrator(unittest.TestCase):
    def test_needs_enough_samples(self):
        cal = BaselineCalibrator(min_samples=5)
        for _ in range(4):
            cal.add({"knee_angle": 150.0})
        self.assertIsNone(cal.baseline)
        cal.add({"knee_angle": 150.0})
        self.assertAlmostEqual(cal.baseline["lead_knee_rest"], 150.0)

    def test_ignores_unseen_knee(self):
        cal = BaselineCalibrator(min_samples=1)
        cal.add({"knee_angle": None})
        self.assertIsNone(cal.baseline)


class TestShadowMismatchRule(unittest.TestCase):
    def test_default_stays_strict(self):
        fb = get_coaching_feedback("pull", "cover", 0.85, None)
        self.assertEqual(fb["status"], "wrong_shot")

    def test_near_tie_in_shadow_practice_is_accepted(self):
        fb = get_coaching_feedback("pull", "cover", 0.30, None, practice_mode="no_bat", top_confidence=0.38)
        self.assertEqual(fb["status"], "success")

    def test_clear_loser_is_still_a_mismatch(self):
        """Audit bug: target prob 0.30 passed even when another shot won with 0.80."""
        fb = get_coaching_feedback("pull", "cover", 0.30, None, practice_mode="no_bat", top_confidence=0.80)
        self.assertEqual(fb["status"], "wrong_shot")

    def test_with_bat_is_always_strict(self):
        fb = get_coaching_feedback("pull", "cover", 0.30, None, practice_mode="with_bat", top_confidence=0.32)
        self.assertEqual(fb["status"], "wrong_shot")


class TestFeedbackHonesty(unittest.TestCase):
    def test_shadow_success_does_not_claim_bat_alignment(self):
        fb = get_coaching_feedback("cover", "cover", 0.90, {"error_detected": False, "warnings": []},
                                   practice_mode="no_bat")
        self.assertEqual(fb["status"], "success")
        self.assertNotIn("bat", fb["message"].lower())

    def test_soft_advice_is_attached_to_a_successful_shot(self):
        bio = {"error_detected": False,
               "warnings": [{"code": "UPRIGHT_SPINE", "check": "lean_fwd", "tip": "Lean in a little.", "cue": "Tilt forward."}]}
        fb = get_coaching_feedback("cover", "cover", 0.90, bio, practice_mode="no_bat")
        self.assertEqual(fb["status"], "success")
        self.assertTrue(fb["is_correct"])
        self.assertEqual(fb["tips"][0], "Lean in a little.")
        self.assertNotIn("Textbook", fb["message"])


if __name__ == "__main__":
    unittest.main()
