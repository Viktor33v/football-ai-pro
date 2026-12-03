from collections import defaultdict
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from audit_btts_leagues import scoring_form
from audit_btts_prospective import confirm_demo, demo_predictions, inferences


class ProspectiveBTTSTests(TestCase):
    def test_demo_is_prematch_verified_and_immutable(self):
        now = datetime(2026, 12, 4, tzinfo=timezone.utc)
        archive = {}
        for i in range(25):
            kickoff = now - timedelta(days=27-i)
            archive[str(i)] = dict(id=i, competition={"code":"PL"}, season={"startDate":"2026-08-01"},
                                   utcDate=kickoff.isoformat(), status="FINISHED",
                                   homeTeam={"name":"Arsenal"}, awayTeam={"name":"Chelsea"},
                                   score={"fullTime":{"home":2,"away":1}, "halfTime":{"home":1,"away":0}})
        kickoff = now + timedelta(days=1)
        row = dict(fixture_id=50, competition="PL", home="Arsenal", away="Chelsea",
                   kickoff=kickoff.isoformat(), market="Обе забьют", schedule={"status":"verified"})
        snapshot = dict(created=now.isoformat(), rows=[row, dict(row, fixture_id=51, schedule={})])
        models = {"dixon_coles": (0., 5, 0., .25)}
        manifest = {"PL": {"models":models, "primary":"dixon_coles"}}
        journal = {}
        self.assertEqual(demo_predictions(archive, snapshot, manifest, journal, now), 1)
        first = journal["50"].copy()
        self.assertEqual(demo_predictions(archive, snapshot, manifest, journal, now + timedelta(hours=1)), 0)
        self.assertEqual(journal, {"50":first})
        self.assertEqual(demo_predictions(archive, snapshot, manifest, {}, now, lambda: kickoff), 0)
        self.assertFalse(confirm_demo(journal, manifest, now)["leagues"]["PL"]["confirmed"])

    def test_simultaneous_interval_and_form_features(self):
        days = ["2025-10-01", "2025-10-15", "2025-10-29", "2025-11-12"]
        result = inferences(days, [.5]*4, [.35,.55,.55,.15], [0,0,1,0])
        self.assertLessEqual(result["simultaneous_ci95"][0], result["ci95"][0])
        history = type("History", (), {"teams":defaultdict(list, {"A":[(0, 0, 1, 0), (2, 1, 1, 0)]})})()
        self.assertEqual(scoring_form(history, "A", "B"), [.5,.5,1.,0.,0.,0.])

    def test_settlement_checks_identity_and_keeps_frozen_forecast(self):
        from audit_btts_prospective import settle_demo
        from btts_demo_status import DEMO_LOCK, counts
        from copy import deepcopy
        import json

        start = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)
        row = dict(fixture_id=70, competition="PL", home="Arsenal", away="Chelsea", result=None,
                   market="Обе забьют", kickoff=start.isoformat(), baseline=.63, predictions={"gamma":.67},
                   created=(start-timedelta(hours=2)).isoformat(), model_lock=DEMO_LOCK)
        journal = json.loads(json.dumps({"70":deepcopy(row)}))  # Simulate a new process.
        match = dict(id=70, competition={"code":"PL"}, utcDate=start.isoformat(), status="FINISHED",
                     homeTeam={"name":"Arsenal"}, awayTeam={"name":"Everton"},
                     score={"fullTime":{"home":1,"away":1}})
        now = start + timedelta(hours=3)
        self.assertEqual(settle_demo(journal, {"70":match}, now), 0)
        self.assertEqual(counts(journal), {"PL":[1, 0, 1]})
        match["awayTeam"]["name"] = "Chelsea"
        self.assertEqual(settle_demo(journal, {"70":match}, now), 1)
        self.assertEqual(counts(journal), {"PL":[1, 1, 0]})
        self.assertEqual(settle_demo(journal, {"70":match}, now), 0)
        for key in ("baseline", "predictions", "model_lock", "created", "kickoff"):
            self.assertEqual(journal["70"][key], row[key])

    def test_performance_only_renders_counts_from_research_status(self):
        from unittest.mock import patch
        import commands

        now = datetime.now(timezone.utc)
        status = {"checked_at":now.isoformat(), "leagues":{"PL":[9, 4, 5]},
                  "brier":"closed_metric_sentinel", "predictions":{"fixture":.99999}}
        with patch.object(commands, "load", side_effect=lambda path, default: status if "demo_status" in path else default):
            message = commands.answer("/performance")
        self.assertIn("9 / 4 / 5", message)
        self.assertNotIn("closed_metric_sentinel", message)
        self.assertNotIn("0.99999", message)
