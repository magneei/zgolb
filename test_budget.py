"""Tests for the budget math: python3 -m unittest test_budget"""

import unittest
from math import sqrt

from budget import StepObserver, charging_budget, combined_budget, count_phases, line_factors, sanitize

CONFIG = {"current-threshold": 25}
S3 = sqrt(3)


class LineFactors(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(line_factors(0, CONFIG), ({"L1": 0, "L2": 0, "L3": 0},) * 2)
        self.assertEqual(line_factors(1, CONFIG), ({"L1": 1, "L2": 1, "L3": 0},) * 2)
        per_branch, per_setpoint = line_factors(2, CONFIG)
        self.assertEqual(per_branch, {"L1": 1, "L2": S3, "L3": 1})
        for line, factor in {"L1": 1 / S3, "L2": 1, "L3": 1 / S3}.items():
            self.assertAlmostEqual(per_setpoint[line], factor)
        per_branch, per_setpoint = line_factors(3, CONFIG)
        self.assertEqual(per_branch, {"L1": S3, "L2": S3, "L3": S3})
        for factor in per_setpoint.values():
            self.assertAlmostEqual(factor, 1)

    def test_config(self):
        config = {"single-phase-lines": ["L2", "L3"], "two-phase-shared-line": "L1"}
        self.assertEqual(line_factors(1, config)[0], {"L1": 0, "L2": 1, "L3": 1})
        self.assertEqual(line_factors(2, config)[0], {"L1": S3, "L2": 1, "L3": 1})

    def test_setpoint_to_branch_measured(self):
        # 18.12.2026, open delta: setpoint 8/11/13/18/20 A gave branch 4.55/6.3/7.5/10.35/11.6 A,
        # so the shared line (1 per setpoint amp) equals the setpoint
        per_branch, per_setpoint = line_factors(2, CONFIG)
        for setpoint, branch in [(8, 4.55), (11, 6.3), (13, 7.5), (18, 10.35), (20, 11.6)]:
            self.assertAlmostEqual(per_branch["L2"] * branch, per_setpoint["L2"] * setpoint, delta=0.25)


class Budget(unittest.TestCase):
    def assert_lines_within(self, base, budget, phases):
        _, per_setpoint = line_factors(phases, CONFIG)
        for line in base:
            self.assertLessEqual(base[line] + per_setpoint[line] * budget, 25 + 1e-9, line)

    def test_two_phase_snapshot(self):
        # 18.12.2026 21:28: car on Zaptec ph1+ph3 at ~7.4 A branch, L3 is the limit
        house = {"L1": 20.19, "L2": 16.26, "L3": 22.98}
        budget, base, _ = charging_budget(house, [7.34, 0.0, 7.45], 2, 2, CONFIG)
        self.assertAlmostEqual(base["L3"], 15.53, places=2)
        self.assertAlmostEqual(base["L2"], 16.26 - S3 * 7.45, places=2)
        self.assertAlmostEqual(budget, S3 * (25 - 15.53), places=2)
        self.assertEqual(sanitize(budget, 6, 32), 16)
        self.assert_lines_within(base, budget, 2)

    def test_two_phase_shared_line_limits(self):
        # Base 10 A everywhere, branch 5 A: shared line allows a 15 A setpoint (branch 8.66 A)
        house = {"L1": 15, "L2": 10 + S3 * 5, "L3": 15}
        budget, base, _ = charging_budget(house, [5, 0, 5], 2, 2, CONFIG)
        for line in base:
            self.assertAlmostEqual(base[line], 10)
        self.assertAlmostEqual(budget, 15)
        self.assert_lines_within(base, budget, 2)

    def test_one_phase(self):
        # Car at 8 A on L1+L2 (reported as Zaptec ph3); L3 is ignored even if high
        house = {"L1": 22, "L2": 18, "L3": 24}
        budget, base, _ = charging_budget(house, [0, 0, 8], 1, 1, CONFIG)
        self.assertEqual(base, {"L1": 14, "L2": 10, "L3": 24})
        self.assertAlmostEqual(budget, 11)

    def test_three_phase(self):
        # Full delta: branch 8 A means 13.9 A on every line, and the setpoint is the line current
        house = {"L1": 21, "L2": 23, "L3": 20}
        budget, base, _ = charging_budget(house, [8, 8, 8], 3, 3, CONFIG)
        self.assertAlmostEqual(base["L2"], 23 - S3 * 8)
        self.assertAlmostEqual(budget, 25 - (23 - S3 * 8))
        self.assert_lines_within(base, budget, 3)

    def test_idle_protects_worst_case(self):
        # Idle: L3 high would not matter for 1-phase, but 2- and 3-phase starts load L3 too
        house = {"L1": 10, "L2": 12, "L3": 19}
        budget, base, modes = charging_budget(house, [0.03, 0.02, 0.03], 0, 0, CONFIG)
        self.assertEqual(modes, [1, 2, 3])
        self.assertAlmostEqual(base["L3"], 19)
        self.assertAlmostEqual(budget, 6)
        for phases in (1, 2, 3):
            self.assert_lines_within(base, budget, phases)

    def test_car_just_stopped(self):
        # Average still holds 2-phase charging, but the car is idle now: subtract 2-phase, protect all
        house = {"L1": 14, "L2": 12, "L3": 15}
        budget, base, _ = charging_budget(house, [4, 0, 4], 2, 0, CONFIG)
        self.assertAlmostEqual(base["L2"], 12 - S3 * 4)
        self.assertAlmostEqual(budget, 25 - 11)


class Combined(unittest.TestCase):
    def test_heaters_on_bring_it_down_at_once(self):
        # 18.12.2026 21:51: heaters on, last minute 30.3/30.7/26.9 A with the car at 11.5 A per branch,
        # while the 5-minute average still looked like 21:48 (20.1/23.7/24.0)
        avg = {"L1": 20.1, "L2": 23.7, "L3": 24.0}
        recent = {"L1": 30.3, "L2": 30.7, "L3": 26.9}
        branch = [11.5, 0.0, 11.6]
        amps, slow, fast, _, _ = combined_budget(avg, branch, recent, branch, CONFIG)
        self.assertGreaterEqual(slow, 20)
        self.assertAlmostEqual(fast, S3 * (25 - (30.3 - 11.6)), places=6)
        self.assertEqual(sanitize(amps, 6, 32), 10)

    def test_increase_follows_average(self):
        # Heaters off in the last minute: the 5-minute average still holds the budget down
        avg = {"L1": 28, "L2": 28, "L3": 25}
        recent = {"L1": 20, "L2": 20, "L3": 20}
        branch = [10, 0, 10]
        amps, slow, fast, _, _ = combined_budget(avg, branch, recent, branch, CONFIG)
        self.assertLess(slow, fast)
        self.assertEqual(amps, slow)

    def test_missing_recent_uses_average(self):
        avg = {"L1": 20, "L2": 20, "L3": 20}
        amps, slow, fast, _, _ = combined_budget(avg, [5, 0, 5], {"L1": None, "L2": 1, "L3": 1}, [5, 0, 5], CONFIG)
        self.assertEqual(amps, slow)
        self.assertIsNone(fast)


class Helpers(unittest.TestCase):
    def test_count_phases(self):
        self.assertEqual(count_phases([0.023, 0.022, 0.032], 1.0), 0)
        self.assertEqual(count_phases([7.3, 0.0, 7.4], 1.0), 2)
        self.assertEqual(count_phases([None, 6, 6], 1.0), 2)

    def test_sanitize(self):
        self.assertEqual(sanitize(3.9, 6, 32), 6)
        self.assertEqual(sanitize(9.47, 6, 32), 9)
        self.assertEqual(sanitize(42, 6, 32), 32)

    def test_step_observer(self):
        # Real step 18.12.2026 21:16:39, branch 10.35 -> 6.3 A
        observer = StepObserver()
        self.assertIsNone(observer.observe({"L1": 22.2, "L2": 21.3, "L3": 25.5}, 10.35, 2))
        factors = observer.observe({"L1": 19.4, "L2": 14.3, "L3": 22.1}, 6.3, 2)
        self.assertEqual(factors, {"L1": 0.69, "L2": 1.73, "L3": 0.84})
        self.assertIsNone(observer.observe({"L1": 19.4, "L2": 14.3, "L3": 22.1}, 6.0, 2))


if __name__ == "__main__":
    unittest.main()
