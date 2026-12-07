from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import copyfile, which
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import json
import secrets
import sqlite3

from v341_collect import bind_database, load_lock
from v341_daily import CIPHERTEXT, MARKER, checkpoint
from v34_demo_journal import cohort, collect, settle


@skipUnless(which("gpg"), "GnuPG is required by the checkpoint workflow")
class CheckpointTests(TestCase):
    def test_restore_next_day_settles_without_rewriting_probability(self):
        with TemporaryDirectory() as tmp, patch("v341_daily.datetime") as clock:
            initial, restored = Path(tmp)/"initial", Path(tmp)/"restored"
            initial.mkdir()
            restored.mkdir()
            now = datetime(2026, 12, 7, 23, tzinfo=timezone.utc)
            future = now+timedelta(hours=2)
            next_day = future+timedelta(hours=3)
            lock = load_lock()[1]
            evidence = json.dumps({"fixture_teams": {"2": [5, 6]}})
            row = dict(fixture_id=2, market="Ф1 -1.5", model="elo_form", competition="PL",
                       created=now.isoformat(), kickoff=future.isoformat(), p=.57,
                       schedule={"status": "verified"}, model_lock=cohort()[1])
            archive = {"2": dict(id=2, competition={"code": "PL"}, status="FINISHED",
                                 utcDate=future.isoformat(), homeTeam={"id": 5}, awayTeam={"id": 6},
                                 score={"duration": "REGULAR", "fullTime": {"home": 2, "away": 0}})}

            def record(db, revision):
                bind_database(db, lock)
                self.assertEqual(collect(db, [row], now, provenance=evidence), 1)

            def resolve(db, revision):
                bind_database(db, lock)
                self.assertEqual(collect(db, [dict(row, p=.8)], next_day, provenance=evidence), 0)
                self.assertEqual(settle(db, archive, next_day, provenance="result", verify_teams=True), 1)
                with sqlite3.connect(db) as conn:
                    self.assertEqual(conn.execute("SELECT p,result FROM forecasts").fetchall(), [(.57, 1)])

            passphrase = secrets.token_hex(32).encode()
            clock.now.return_value = now
            with patch("v341_daily.run", side_effect=record) as collector:
                report = checkpoint(initial, "a"*40, passphrase)
                self.assertEqual(report["daily"]["unique_matches"], 1)
                self.assertEqual(report["daily"]["settled_predictions"], 0)
                self.assertTrue(checkpoint(initial, "b"*40, passphrase)["skipped"])
                collector.assert_called_once()

            for name in (CIPHERTEXT, MARKER):
                copyfile(initial/name, restored/name)
            clock.now.return_value = next_day
            with patch("v341_daily.run", side_effect=resolve) as collector:
                skipped = checkpoint(restored, "a"*40, passphrase)
                self.assertEqual(skipped["reason"], "publication_already_processed")
                collector.assert_not_called()
                report = checkpoint(restored, "b"*40, passphrase)
            self.assertEqual(report["daily"]["predictions"], 0)
            self.assertEqual(report["daily"]["settled_predictions"], 1)
            self.assertEqual(report["total"]["predictions"], 1)
            self.assertEqual(report["total"]["matches_with_settlement"], 1)
            self.assertEqual({p.name for p in restored.iterdir()}, {CIPHERTEXT, MARKER})
            valid_marker = (restored/MARKER).read_bytes()
            (restored/MARKER).write_text("{}")
            with self.assertRaisesRegex(ValueError, "does not match"):
                checkpoint(restored, "b"*40, passphrase)
            (restored/MARKER).write_bytes(valid_marker)
            (restored/CIPHERTEXT).write_bytes(b"invalid")
            with self.assertRaisesRegex(ValueError, "does not match"):
                checkpoint(restored, "b"*40, passphrase)
