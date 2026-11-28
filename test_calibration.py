import unittest

from calibration import calibrate


class CalibrationTests(unittest.TestCase):
    def test_uses_only_previous_days(self):
        records = [(f"{i:03}", .55, .8, 1) for i in range(360)]
        adjust, evaluated = calibrate(records, minimum=20)
        self.assertEqual(evaluated[0][0], .55)
        self.assertEqual(evaluated[19][0], .55)
        self.assertGreater(evaluated[20][0], .55)
        records = [("same day", .55, .8, 1)] * 360
        adjust, evaluated = calibrate(records, minimum=20)
        self.assertEqual(adjust(.55), .55)
        self.assertTrue(all(p == .55 for p, _, _ in evaluated))
