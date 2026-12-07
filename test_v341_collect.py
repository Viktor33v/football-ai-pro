from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from v341_collect import bind_database, fixtures, load_lock
from v34_demo_journal import cohort, collect, settle


class ShadowCollectorTests(TestCase):
    def test_model_artifacts_match_committed_hashes(self):
        manifest, checksum = load_lock()
        self.assertFalse(manifest["release_enabled"])
        self.assertEqual(len(manifest["sets"]), 10)
        self.assertEqual(len(checksum), 64)

    def test_fixture_requires_age_verification_and_unique_identity(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        league = {"code": "PL", "id": 2021}
        archive = {"1": dict(status="FINISHED", utcDate="2026-12-01T12:00:00Z",
                             competition=league, homeTeam={"name":"Arsenal","id":57},
                             awayTeam={"name":"Chelsea","id":61})}
        row = dict(fixture_id=2, competition="PL", kickoff="2026-12-07T16:00:00Z",
                   home="Arsenal", away="Chelsea", schedule={"status":"verified","source":"ESPN"})
        snapshot = dict(created=now.isoformat(), rows=[row, dict(row)])
        self.assertEqual([r["id"] for r in fixtures(snapshot, archive, now)], [2])
        self.assertEqual(fixtures(dict(snapshot, rows=[row, dict(row, kickoff="2026-12-07T17:00:00Z")]),
                                  archive, now), [])
        self.assertEqual(fixtures(dict(snapshot, rows=[dict(row, schedule={"status":"verified"})]),
                                  archive, now), [])
        with self.assertRaisesRegex(ValueError, "stale"):
            fixtures(snapshot, archive, now + timedelta(hours=31))

    def test_journal_lock_and_provenance_survive_duplicate_and_settlement(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        kickoff = now + timedelta(hours=1)
        row = dict(fixture_id=2, competition="PL", market="Обе забьют", model="league",
                   kickoff=kickoff.isoformat(), created=now.isoformat(), p=.55,
                   schedule={"status":"verified"}, model_lock=cohort()[1])
        archive = {"2": dict(id=2, status="FINISHED", competition={"code":"PL"}, utcDate=row["kickoff"],
                             score={"duration":"REGULAR", "fullTime":{"home":1,"away":1}})}
        with TemporaryDirectory() as temp:
            db = Path(temp) / "trial.v341-demo.sqlite3"
            bind_database(db, "v1")
            bind_database(db, "v1")
            with self.assertRaisesRegex(ValueError, "another journal"):
                bind_database(db, "v2")
            self.assertEqual(collect(db, [row], now, provenance="inputs-1"), 1)
            self.assertEqual(collect(db, [dict(row,p=.8)], now, provenance="inputs-2"), 0)
            self.assertEqual(settle(db, archive, kickoff+timedelta(hours=4), provenance="results-1"), 1)
            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("SELECT p,result FROM forecasts").fetchall(), [(.55,1)])
                self.assertEqual(conn.execute("SELECT evidence FROM provenance").fetchall(), [("inputs-1",)])
                self.assertEqual(conn.execute("SELECT evidence FROM settlement_provenance").fetchall(), [("results-1",)])
