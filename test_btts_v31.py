import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from btts_v31 import MatchHistory, assess, metrics, predict
from smart import goal_forecasts


class BttsV31Tests(unittest.TestCase):
    def test_venue_form_and_clean_sheets_affect_features(self):
        history = MatchHistory()
        for index in range(20):
            game = (1, 2, 1, 2, 0) if index >= 15 else (2, 1, 1, 3, 0)
            history.add_day([history.stage(*game)])
        home, baseline = history.features(1, 2, 1)
        away, same_baseline = history.features(2, 1, 1)
        self.assertEqual(baseline, same_baseline)
        self.assertGreater(home[5][0], home[20][0])
        self.assertNotEqual(home["inputs"], away["inputs"])
        self.assertEqual(home["inputs"][8], 1)  # Home team's five-match clean sheet rate.
        self.assertEqual(away["inputs"][8], 0)
        self.assertEqual(predict(home, baseline, None), baseline)

    def test_same_and_preceding_utc_day_results_cannot_change_features(self):
        start = date(2026, 1, 1)
        now = datetime(2026, 2, 1, tzinfo=timezone.utc)

        def match(i, day, score):
            return dict(id=i, status="FINISHED", utcDate=f"{day}T23:50:00Z",
                        homeTeam={"id": 1}, awayTeam={"id": 2}, competition={"id": 1},
                        score={"fullTime": {"home": score, "away": 1},
                               "halfTime": {"home": 0, "away": 0}})

        history = [match(i, start + timedelta(days=i), 1) for i in range(25)]
        changed = [match(i, start + timedelta(days=i), 5) if i in (21, 22) else row
                   for i, row in enumerate(history)]

        def records(matches):
            with patch("smart.assess", return_value=(None, {})) as assessment:
                goal_forecasts(matches, [], now, team_challengers=True)
            return {row[0]: row[1:3] for row in assessment.call_args.args[0]}

        original = records(history)
        altered = records(reversed(changed))
        for index in (21, 22):
            self.assertEqual(original[str(start + timedelta(days=index))],
                             altered[str(start + timedelta(days=index))])
        self.assertNotEqual(original[str(start + timedelta(days=23))],
                            altered[str(start + timedelta(days=23))])

    def test_btts_eligibility_excludes_preceding_day(self):
        start = date(2026, 1, 1)
        history = [
            dict(id=i, status="FINISHED", utcDate=f"{start + timedelta(days=i)}T23:50:00Z",
                 homeTeam={"id": 1}, awayTeam={"id": 2}, competition={"id": 1},
                 score={"fullTime": {"home": 1, "away": 1}, "halfTime": {"home": 0, "away": 0}})
            for i in range(22)
        ]
        with patch("smart.assess", return_value=(None, {})) as assessment:
            goal_forecasts(history, [], datetime(2026, 2, 1, tzinfo=timezone.utc))
        self.assertEqual([row[0] for row in assessment.call_args.args[0]], ["2026-01-22"])

    def test_only_final_gate_can_change_after_final_labels_are_flipped(self):
        start = date(2025, 1, 1)
        records = []
        for i in range(330):
            signal = i % 2
            rates = {key: (3., 3.) if signal else (.3, .3)
                     for key in (5, 10, 20, "ensemble")}
            rates["inputs"] = [.5, signal]
            for family in ("team_scoring", "team_btts_frequency"):
                for window in (5, 10, 20):
                    rates[family, window] = .8 if signal else .2
            for window in (5, 10, 20):
                rates["venue_form", window] = (signal,) * 8
            records.append((str(start + timedelta(days=i)), rates, .5, signal, signal, rates, .5))
        model, report = assess(records, team_challengers=True)
        flipped = [(day, rates, base, 1-h, 1-a, old, old_base)
                   if day >= report["cutoff"] else row
                   for row in records for day, rates, base, h, a, old, old_base in (row,)]
        rejected, other = assess(flipped, team_challengers=True)
        self.assertEqual((report["train_n"], report["tune_n"], report["n"], report["embargo_n"]),
                         (109, 109, 110, 2))
        self.assertIn("team_ridge", report["models"])
        self.assertIn("team_compact_ridge", report["models"])
        self.assertIn("team_matchup_ridge", report["models"])
        blend = report["models"]["model_blend"]["blend"]
        self.assertEqual(sum(blend.values()), 1)
        self.assertGreaterEqual(sum(weight > 0 for weight in blend.values()), 2)
        self.assertEqual(blend, other["models"]["model_blend"]["blend"])
        self.assertNotEqual(report["models"]["model_blend"]["brier"],
                            other["models"]["model_blend"]["brier"])
        self.assertEqual(report["selected"], other["selected"])
        self.assertEqual(report["selection_brier"], other["selection_brier"])
        self.assertEqual(report["min_gain"], .002)
        self.assertTrue(report["enabled"])
        self.assertIsNotNone(model)
        self.assertFalse(other["enabled"])
        self.assertIsNone(rejected)

    def test_team_challengers_separate_different_matches_with_same_prior(self):
        history = MatchHistory(team_challengers=True)
        for _ in range(20):
            history.add_day([history.stage(1, 2, 1, 2, 2), history.stage(3, 4, 1, 0, 0)])
        frequent, prior = history.features(1, 2, 1)
        infrequent, same_prior = history.features(3, 4, 1)
        self.assertEqual(prior, same_prior)
        for family in ("team_scoring", "team_btts_frequency"):
            for window in (5, 10, 20):
                model = dict(family=family, window=window, weight=1)
                self.assertGreater(predict(frequent, prior, model), prior)
                self.assertLess(predict(infrequent, same_prior, model), same_prior)
        self.assertEqual(predict(frequent, prior, None), predict(infrequent, same_prior, None))

    def test_metrics_report_sample_counts_and_calibration(self):
        report = metrics([.1, .9], [0, 1])
        self.assertEqual(report["n"], 2)
        self.assertAlmostEqual(report["brier"], .01)
        self.assertAlmostEqual(report["log_loss"], .1053605157)
        self.assertAlmostEqual(report["gap"], 0)
        self.assertAlmostEqual(report["ece"], .1)
        self.assertEqual([band["n"] for band in report["bins"]], [1, 0, 0, 0, 1])
