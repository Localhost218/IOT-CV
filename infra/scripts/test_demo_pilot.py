"""Hình học nhiệm vụ của drone ảo demo (infra/sitl/demo_pilot.py) nằm trong giới hạn backend."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sitl"))

from demo_pilot import RADIUS_M, demo_loop, distance_m  # noqa: E402

HOME = (21.0437839, 105.7292325)
# backend/config.py: MAX_DISTANCE_HOME 50 m, MAX_ALT 10 m (verify.py --demo đòi đúng các số này).
MAX_DISTANCE_HOME = 50
MAX_ALT = 10


class DemoLoopTests(unittest.TestCase):
    def test_points_on_circle_inside_backend_limits(self):
        loop = demo_loop(*HOME, RADIUS_M, 6, 8)
        self.assertEqual(len(loop), 6)
        for w in loop:
            d = distance_m(*HOME, w.lat, w.lon)
            self.assertAlmostEqual(d, RADIUS_M, delta=0.5)
            self.assertLess(d, MAX_DISTANCE_HOME)
            self.assertLessEqual(w.alt, MAX_ALT)

    def test_first_point_is_north(self):
        first = demo_loop(*HOME, 25, 6, 8)[0]
        self.assertGreater(first.lat, HOME[0])
        self.assertAlmostEqual(first.lon, HOME[1], places=7)

    def test_rejects_degenerate_loop(self):
        with self.assertRaises(ValueError):
            demo_loop(*HOME, 25, 2, 8)


if __name__ == "__main__":
    unittest.main()
