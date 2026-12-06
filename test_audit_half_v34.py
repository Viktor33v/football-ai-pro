from datetime import date, datetime, timedelta, timezone
import json
from unittest import TestCase

from audit_half_v34 import FAMILIES, HalfHistory, distribution, law, threshold_errors, walk
from smart import goal_forecasts


class HalfResearchTests(TestCase):
    def fixture(self, identifier, day, h=1, a=0):
        return {"id": identifier, "utcDate": f"{day}T15:00:00Z", "status": "FINISHED",
                "homeTeam": {"id": 1}, "awayTeam": {"id": 2},
                "competition": {"id": 8, "code":"PL"},
                "score": {"duration": "REGULAR", "fullTime": {"home":3,"away":3},
                          "halfTime": {"home":h,"away":a}}}

    def test_half_features_use_venue_and_ignore_current_and_previous_utc_day(self):
        start = date(2026,7,1)
        games = {i:self.fixture(i, start+timedelta(days=i), h=i%3,a=0) for i in range(35)}
        end = start+timedelta(days=35)
        reference = list(walk(games, end))[-1]
        self.assertNotEqual(reference["summaries"][5][0][6], reference["summaries"][5][3][6])
        games[33]["score"]["halfTime"] = {"home":3,"away":3}
        games[34]["score"]["halfTime"] = {"home":0,"away":0}
        actual = list(walk(games, end))[-1]
        for field in ("rates","inputs","base","reference"):
            self.assertEqual(actual[field], reference[field])
        self.assertNotEqual(actual["goals"], reference["goals"])

    def test_reference_reproduces_working_first_half_formula(self):
        start = date(2026,7,1)
        games = {i:self.fixture(i, start+timedelta(days=i),h=i%2,a=i%3) for i in range(35)}
        future = dict(self.fixture(35,start+timedelta(days=35)),status="TIMED")
        now = datetime.fromisoformat(str(start+timedelta(days=35))).replace(tzinfo=timezone.utc)
        result = list(walk(games,now.date(),[future]))[-1]
        candidates, *_ = goal_forecasts(list(games.values()),[future],now)
        self.assertAlmostEqual(result["reference"],candidates[0][2][0])

    def test_frozen_laws_are_normalized_and_threshold_population_is_exact(self):
        with open("v34_first_half_lock.json") as source:
            parameters = json.load(source)["parameters"]
        history = HalfHistory()
        for _ in range(25):
            history.release([history.stage(1,2,8,0,1),history.stage(2,1,8,2,1)])
        row = history.features(1,2,8)
        for family in FAMILIES:
            with self.subTest(family=family):
                p = distribution(row,family,parameters)
                self.assertAlmostEqual(sum(p),1.)
                self.assertTrue(all(0 < q < 1 for q in p))
        self.assertLess(law(1.4,4)[2],law(1.4)[2])
        errors = threshold_errors([.70,.74,.75,.80,.85],[0,1,0,1,0])
        self.assertEqual([(x["n"],x["misses"]) for x in errors.values()],
                         [(5,3),(3,2),(2,1),(1,1)])

    def test_prospective_requires_future_kickoff_and_preserves_a_separate_reference(self):
        from unittest.mock import patch
        from audit_half_v34 import forecast

        with open("v34_first_half_lock.json") as source:
            lock = json.load(source)
        clock = datetime(2026,12,7,12,tzinfo=timezone.utc)
        games = {i:self.fixture(i,clock.date()-timedelta(days=45-i)) for i in range(40)}
        future = dict(self.fixture(45,clock.date()),status="TIMED")
        with patch("audit_half_v34.datetime") as patched:
            patched.now.return_value = clock
            [row] = forecast(games,[future],lock,clock)
            self.assertTrue(row["demo"])
            self.assertEqual(len(row["model_lock"]),64)
            self.assertGreater(row["reference_over_05"],0)
            self.assertEqual(set(row["distributions"]),set(FAMILIES))
            with self.assertRaises(ValueError):
                list(forecast(games,[future],lock,clock-timedelta(days=1)))
            with self.assertRaises(ValueError):
                list(forecast(games,[dict(future,utcDate="2026-12-07T11:00:00Z")],lock,clock))
