"""Tests for the budget math: python3 -m unittest test_budget"""

import unittest
from math import sqrt

from budget import StepObserver, charging_budget, count_phases, line_factors, sanitize

CONFIG = {"current-threshold": 25}


class LineFactors(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(line_factors(0, CONFIG), {"L1": 0, "L2": 0, "L3": 0})
        self.assertEqual(line_factors(1, CONFIG), {"L1": 1, "L2": 1, "L3": 0})
        self.assertEqual(line_factors(2, CONFIG), {"L1": 1, "L2": sqrt(3), "L3": 1})
        for factor in line_factors(3, CONFIG).values():
            self.assertAlmostEqual(factor, 1 / sqrt(3))

    def test_config(self):
        config = {"single-phase-lines": ["L2", "L3"], "two-phase-shared-line": "L1",
                  "three-phase-line-factor": 0.5}
        self.assertEqual(line_factors(1, config), {"L1": 0, "L2": 1, "L3": 1})
        self.assertEqual(line_factors(2, config), {"L1": sqrt(3), "L2": 1, "L3": 1})
        self.assertEqual(line_factors(3, config), {"L1": 0.5, "L2": 0.5, "L3": 0.5})


class Budget(unittest.TestCase):
    def test_two_phase_snapshot(self):
        # 18.12.2026 21:28: car on Zaptec ph1+ph3 at ~7.4 A, L3 is the limit
        house = {"L1": 20.19, "L2": 16.26, "L3": 22.98}
        budget, base, _ = charging_budget(house, [7.34, 0.0, 7.45], 2, 2, CONFIG)
        self.assertAlmostEqual(base["L3"], 15.53, places=2)
        self.assertAlmostEqual(base["L2"], 16.26 - sqrt(3) * 7.45, places=2)
        self.assertAlmostEqual(budget, 25 - 15.53, places=2)
        self.assertEqual(sanitize(budget, 6, 32), 9)

    def test_two_phase_shared_line_limits(self):
        # Base 10 A everywhere: L2 allows (25 - 10) / sqrt(3) = 8.66 A, L1 and L3 allow 15 A
        house = {"L1": 10 + 5, "L2": 10 + sqrt(3) * 5, "L3": 10 + 5}
        budget, base, _ = charging_budget(house, [5, 0, 5], 2, 2, CONFIG)
        for line in base:
            self.assertAlmostEqual(base[line], 10)
        self.assertAlmostEqual(budget, 15 / sqrt(3))
        # No line goes over the threshold at that budget
        for line, factor in line_factors(2, CONFIG).items():
            self.assertLessEqual(base[line] + factor * budget, 25 + 1e-9)

    def test_one_phase(self):
        # Car at 8 A on L1+L2 (reported as Zaptec ph3); L3 is ignored even if high
        house = {"L1": 22, "L2": 18, "L3": 24}
        budget, base, _ = charging_budget(house, [0, 0, 8], 1, 1, CONFIG)
        self.assertEqual(base, {"L1": 14, "L2": 10, "L3": 24})
        self.assertAlmostEqual(budget, 11)

    def test_three_phase(self):
        house = {"L1": 21, "L2": 23, "L3": 20}
        physical = dict(CONFIG, **{"three-phase-line-factor": 1.0})
        budget, base, _ = charging_budget(house, [8, 8, 8], 3, 3, physical)
        self.assertEqual(base, {"L1": 13, "L2": 15, "L3": 12})
        self.assertAlmostEqual(budget, 10)
        # Default keeps the old formula: (25 - (house - charge / sqrt(3))) x sqrt(3)
        budget, _, _ = charging_budget(house, [8, 8, 8], 3, 3, CONFIG)
        self.assertAlmostEqual(budget, (25 - max(23 - 8 / sqrt(3), 21 - 8 / sqrt(3))) * sqrt(3))

    def test_idle_protects_worst_case(self):
        # Idle: L3 high would not matter for 1-phase, but a 2-phase start loads L3 too, and L2 by sqrt(3)
        house = {"L1": 10, "L2": 12, "L3": 19}
        budget, base, modes = charging_budget(house, [0.03, 0.02, 0.03], 0, 0, CONFIG)
        self.assertEqual(modes, [1, 2, 3])
        self.assertAlmostEqual(base["L3"], 19)
        self.assertAlmostEqual(budget, min(25 - 19, (25 - 12) / sqrt(3), (25 - 19) * sqrt(3)))

    def test_car_just_stopped(self):
        # Average still holds 2-phase charging, but the car is idle now: subtract 2-phase, protect all
        house = {"L1": 14, "L2": 12, "L3": 15}
        budget, base, _ = charging_budget(house, [4, 0, 4], 2, 0, CONFIG)
        self.assertAlmostEqual(base["L2"], 12 - sqrt(3) * 4)
        self.assertAlmostEqual(budget, min(25 - 11, (25 - base["L2"]) / sqrt(3)))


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
        # Real step 18.12.2026 21:16:39, 10.35 -> 6.3 A
        observer = StepObserver()
        self.assertIsNone(observer.observe({"L1": 22.2, "L2": 21.3, "L3": 25.5}, 10.35, 2))
        factors = observer.observe({"L1": 19.4, "L2": 14.3, "L3": 22.1}, 6.3, 2)
        self.assertEqual(factors, {"L1": 0.69, "L2": 1.73, "L3": 0.84})
        self.assertIsNone(observer.observe({"L1": 19.4, "L2": 14.3, "L3": 22.1}, 6.0, 2))


if __name__ == "__main__":
    unittest.main()
