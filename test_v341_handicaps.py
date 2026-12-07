from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json
import sqlite3

from handicaps import HANDICAPS, outcomes, probabilities
from v341_handicaps import (Forecast, dixon_probabilities, fit_elo_form, predict,
                            rows_for, validate_probabilities)
from v34_demo_journal import cohort, collect, settle


class HandicapProspectiveTests(TestCase):
    def test_locked_families_preserve_score_event_relationships(self):
        lock = json.loads(Path("v341_handicap_research.json").read_text())
        self.assertEqual(lock["training_rows"], 12952)
        for home, away in ((.1, .2), (3.2, .7), (.8, 2.4), (2., 2.)):
            model = probabilities(home, away)
            candidate = Forecast("2026-12-07", "en.1", 1, None, None, model,
                                 {20: (home, away)}, {20: model}, model, model, [0.]*35)
            self.assertEqual(len(predict(candidate, lock)), 7)
            for k, p in dixon_probabilities((home, away), lock["dixon_rho"]).items():
                self.assertAlmostEqual(p, model[k], places=12)
            with self.assertRaisesRegex(ValueError, "Inconsistent"):
                validate_probabilities(model | {5: .25, 8: .25})

    def test_fit_refuses_tuning_and_confirmation_seasons(self):
        for invalid_season in ("2022-23", "2026-27"):
            row = Forecast("2022-12-07", "en.1", invalid_season, (0, 0), outcomes(0, 0),
                           {}, {}, {}, {}, {}, [])
            with self.assertRaisesRegex(ValueError, "original training"):
                fit_elo_form([row])

    def test_replay_ignores_same_and_previous_day_results_and_future_queries(self):
        day = datetime(2026, 12, 7, tzinfo=timezone.utc).date()
        history = [(day-timedelta(days=i+3), "historic", "en.1", 1+i%2, 2-i%2, (1, 1), (0, 0))
                   for i in range(26)]
        first = (day, 100, "en.1", 1, 2, None, None)
        later = (day+timedelta(days=3), 101, "en.1", 1, 2, None, None)
        embargoed = (day-timedelta(days=1), "historic", "en.1", 1, 2, (8, 1), (4, 1))
        before = {r.season:r for r in rows_for(history, [first, later]) if r.goals is None}
        after = {r.season:r for r in rows_for(history+[embargoed], [first, later]) if r.goals is None}
        self.assertEqual(before[100], after[100])
        self.assertNotEqual(before[101].features, after[101].features)
        last_only = next(r for r in rows_for(history, [later]) if r.goals is None)
        self.assertEqual(last_only, before[101])

    def test_four_lines_settle_once_and_reject_swapped_teams(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        kickoff = now + timedelta(hours=1)
        later = kickoff + timedelta(hours=4)
        labels = {side: data[0] for side, data in HANDICAPS.items()}
        rows = [dict(fixture_id=2, market=label, model="elo_form", competition="PL",
                     kickoff=kickoff.isoformat(), created=now.isoformat(), p=.6,
                     schedule={"status":"verified"}, model_lock=cohort()[1]) for label in labels.values()]
        match = dict(id=2, status="FINISHED", competition={"code":"PL"}, utcDate=kickoff.isoformat(),
                     homeTeam={"id":5}, awayTeam={"id":6},
                     score={"duration":"REGULAR", "fullTime":{"home":2,"away":0}})
        evidence = json.dumps({"fixture_teams": {"2": [5,6]}})
        with TemporaryDirectory() as temp:
            db = Path(temp) / "research.sqlite3"
            self.assertEqual(collect(db, rows, now, provenance=evidence), 4)
            self.assertEqual(collect(db, [dict(r,p=.9) for r in rows], now, provenance=evidence), 0)
            self.assertEqual(collect(db, [dict(r,fixture_id=3) for r in rows], kickoff), 0)
            self.assertEqual(settle(db, {"2":dict(match, homeTeam={"id":6},awayTeam={"id":5})},
                                    later, verify_teams=True), 0)
            self.assertEqual(settle(db, {"2":match}, later, provenance="result", verify_teams=True), 4)
            self.assertEqual(settle(db, {"2":match}, later, verify_teams=True), 0)
            with sqlite3.connect(db) as conn:
                saved = {l: (p,y) for l,p,y in conn.execute("SELECT market,p,result FROM forecasts")}
            self.assertEqual(saved, {labels[k]:(.6,y) for k,y in outcomes(2,0).items()})
