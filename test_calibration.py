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

    def test_audit_freezes_calibration_before_the_late_period(self):
        from calibration import holdout_audit

        records = [(f"{day:03}", .5, .4, int(day < 200)) for day in range(300)]
        report = holdout_audit(records)
        self.assertEqual((report["cutoff"], report["train_n"], report["n"]), ("200", 200, 100))
        self.assertAlmostEqual(report["raw_brier"], .25)
        self.assertAlmostEqual(report["calibrated_brier"], (.5 + 100 / 240) ** 2)
