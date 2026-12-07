from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import sqlite3

from v341_evaluation import HALF, check_schedule, preserve_quotes, report, scores
from v34_demo_journal import database


class EvaluationTests(TestCase):
    def test_milestones_count_only_unique_matched_settled_games(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/"demo.sqlite3"
            now = datetime(2026,12,8,tzinfo=timezone.utc)
            with database(path) as db:
                for fixture in range(501):
                    for name in ("reference", "logistic") if fixture < 500 else ("reference",):
                        db.execute("INSERT INTO forecasts VALUES(?,?,?,?,?,?,?,?,?,?)",
                                   (fixture, HALF, name, "PL", now.isoformat(),
                                    (now-timedelta(days=1)).isoformat(), "test", .75, 1, now.isoformat()))
            counts = report(path)["comparisons"][0]
            self.assertEqual(counts["paired_settled"],500)
            self.assertEqual(list(counts["checkpoints"]),[50,100,200,500])
            self.assertEqual(counts["checkpoints"][50],{"matched_fixtures":50})
            closed = report(path, reveal=True)["comparisons"][0]["checkpoints"][500]
            self.assertEqual(closed["reference"]["brier"],.0625)
            self.assertIsNone(closed["reference"]["roi"])

    def test_roi_checks_floor_ev_and_confirmed_price(self):
        rows = [(.9, 1, "", (1.2,1))]*30+[(.99, 1, "", (1.19,1)),
                                          (.8, 0, "", (1.2,1)), (.9, 0, "", None)]
        result = scores(rows)
        self.assertEqual(result["strict_priced"],30)
        self.assertEqual(result["confirmed_quotes"],32)
        self.assertAlmostEqual(result["roi"],.2)

    def test_conflicting_match_identity_does_not_reach_collection(self):
        row = dict(fixture_id=1, competition="PL", home="Arsenal", away="Chelsea",
                   kickoff="2026-12-09T15:00:00Z", schedule={"status":"verified"})
        check_schedule({"rows":[row,dict(row,kickoff="2026-12-09T15:00:00+00:00")]})
        for other in (dict(row,fixture_id=2),dict(row,schedule={"status":"time_mismatch"})):
            with self.assertRaisesRegex(ValueError,"Conflicting"):
                check_schedule({"rows":[row,other]})

    def test_published_reference_saved_once_without_a_quote(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/"new.sqlite3"
            now = datetime(2026,12,8,tzinfo=timezone.utc)
            future = (now+timedelta(hours=3)).isoformat()
            with database(path) as conn:
                conn.execute("INSERT INTO forecasts VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (1, HALF, "logistic", "PL", future, now.isoformat(), "lock", .8, None, None))
            row = {"fixture_id":1,"market":HALF,"p":.72,"kickoff":future,
                   "schedule":{"status":"verified"}}
            preserve_quotes(path, {"rows":[row]}, now)
            preserve_quotes(path, {"rows":[dict(row,p=.9)]}, now)
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT p,price FROM evaluation_working_half").fetchall(),
                                 [(.72,None)])
                self.assertEqual(conn.execute("SELECT count(*) FROM evaluation_prices").fetchone()[0],0)
