from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from runtime_io import Traffic
from v34_demo_journal import cohort, collect, counts, settle
from v34_release_audit import quality


class ReleaseAuditTests(TestCase):
    def test_traffic_categories_sum_and_reset_at_utc_boundary(self):
        traffic = Traffic()
        with patch("runtime_io.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 6, tzinfo=timezone.utc)
            traffic.start(b"tg", "telegram")
            traffic.start(None, "github")
            traffic.start(b"api")
            self.assertEqual(traffic.requests, 3)
            self.assertEqual(traffic.by_source, {"telegram": 1, "github": 1, "external": 1})
            self.assertEqual(traffic.sent, 5)
            clock.now.return_value = datetime(2026, 12, 7, tzinfo=timezone.utc)
            traffic.roll()
            self.assertEqual((traffic.requests, traffic.sent, traffic.by_source), (0, 0, {}))

    def test_demo_is_append_only_pre_match_and_settles_after_restart(self):
        utc = timezone.utc
        observed = datetime(2026, 12, 7, 9, tzinfo=utc)
        kickoff = datetime(2026, 12, 7, 10, tzinfo=utc)
        later = datetime(2026, 12, 7, 14, tzinfo=utc)
        row = dict(fixture_id=17, market="Ф2 +1.5", model="poisson", competition="PL",
                   created=observed.isoformat(), kickoff=kickoff.isoformat(),
                   schedule={"status": "verified"}, p=.8, model_lock=cohort()[1])
        archive = {"17": {"id": 17, "utcDate": kickoff.isoformat(), "status": "FINISHED",
                          "competition": {"code": "PL"},
                          "score": {"duration": "REGULAR", "fullTime": {"home": 2, "away": 1}}}}
        with TemporaryDirectory() as temp:
            path = Path(temp) / "demo.sqlite"
            self.assertEqual(collect(path, [row], observed), 1)
            self.assertEqual(collect(path, [dict(row, p=.6)], observed), 0)
            self.assertEqual(collect(path, [dict(row, fixture_id=18)], kickoff), 0)
            self.assertEqual(collect(path, [dict(row, fixture_id=19, model_lock="wrong")], observed), 0)
            self.assertEqual(settle(path, archive, later), 1)
            self.assertEqual(settle(path, archive, later), 0)
            self.assertEqual(counts(path), {"Ф2 +1.5": {"saved": 1, "settled": 1, "pending": 0}})
            import sqlite3
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT p,result FROM forecasts").fetchall(), [(.8, 1)])

    def test_calibration_bands_use_only_predated_settled_rows(self):
        row = dict(kickoff="2026-12-07T10:00:00+00:00", created="2026-12-07T09:00:00+00:00",
                   p=.85, result=0, model_version="x", market="Обе забьют")
        scores = quality(({"correct": row, "late": dict(row, created=row["kickoff"])},))
        bands = scores["x"]["Обе забьют"]["thresholds"]
        self.assertEqual((bands["0.85"]["n"], bands["0.85"]["failures"], bands["0.9"]["n"]), (1, 1, 0))
