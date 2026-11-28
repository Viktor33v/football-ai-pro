from contextlib import chdir
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import cards
import corners
import snapshot
from forward28 import archive
from smart import LABELS, LIMITS


class SnapshotPersistenceTests(TestCase):
    def test_all_ten_results_saved_and_idempotent(self):
        now = datetime.now(timezone.utc)
        kickoff = now - timedelta(days=2)
        date = kickoff.date().isoformat()
        fixture = dict(fixture_id=1, home="A", away="B", kickoff=kickoff.isoformat())
        goals = [dict(fixture, market=LABELS[index], group="goals", p=.7) for index in LIMITS]
        forward = archive({}, goals, kickoff - timedelta(days=1))
        extras = {f"{group}-{index}": dict(fixture, league="ENG_1_premier-league",
                  date=date, group=group, index=index, market=market[0], result=None)
                  for group, active in (("corners", corners.ACTIVE_MARKETS), ("cards", cards.ACTIVE_MARKETS))
                  for index, market in active.items()}
        csv = dict(home="A", away="B", date=date, ft_home="3", ft_away="1",
                   home_corners="6", away_corners="4", home_corners_1h="3",
                   away_corners_1h="2", home_yellow="2", away_yellow="2")
        football = {"1": {"status": "FINISHED", "utcDate": kickoff.isoformat(),
                          "score": {"fullTime": {"home": 3, "away": 1},
                                    "halfTime": {"home": 1, "away": 0}}}}
        with TemporaryDirectory() as directory, chdir(directory):
            Path("state").mkdir()
            snapshot.save("state/forward28.json", forward)
            snapshot.save("state/extra_journal.json", extras)
            snapshot.save("state/v28_results.json", football)
            with patch.object(corners, "read", return_value=[csv]):
                snapshot.run()
                goal_results = snapshot.load("state/forward28.json", {})
                extra_results = snapshot.load("state/extra_journal.json", {})
                snapshot.run()
            self.assertEqual(snapshot.load("state/forward28.json", {}), goal_results)
            self.assertEqual(snapshot.load("state/extra_journal.json", {}), extra_results)
            self.assertEqual(snapshot.load("state/v28_results.json", {}), football)
            self.assertEqual(len(goal_results) + len(extra_results), 10)
            self.assertEqual({row["market"]: row["result"] for row in goal_results.values()},
                             {"ТБ 0.5 1Т": 1, "ТБ 2.5": 1, "Обе забьют": 1, "Ф1 +1.5": 1,
                              "Ф1 -1.5": 1, "Ф2 +1.5": 0, "Ф2 -1.5": 0})
            self.assertTrue(all(row["result"] == 1 for row in extra_results.values()))

    def test_serialization_failure_preserves_existing_journal(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.json"
            snapshot.save(path, {"old": 7})
            with self.assertRaises(TypeError):
                snapshot.save(path, {"new": object()})
            self.assertEqual(snapshot.load(path, {}), {"old": 7})
            self.assertEqual(list(path.parent.iterdir()), [path])
