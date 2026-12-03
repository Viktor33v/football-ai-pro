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
