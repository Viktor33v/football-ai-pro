import json
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from audit_first_half_v34 import first_goal_intervals, rows_for


class FirstHalfV34Tests(TestCase):
    def test_gamma_and_logistic_features_observe_same_embargo(self):
        start = date(2019, 8, 1)
        games = [(start+timedelta(days=i), "2019-20", "en.1", "A", "B",
                  (2, 1), (1, 0)) for i in range(26)]
        changed = list(games)
        changed[22] = (*changed[22][:-2], (3, 2), (3, 2))
        first = {r[0]: r[1:-1] for r in rows_for(games)}
        second = {r[0]: r[1:-1] for r in rows_for(changed)}
        for index in (22, 23):
            key = str(games[index][0])
            self.assertEqual(first[key], second[key])
        key = str(games[24][0])
        self.assertNotEqual(first[key][-1][-2:], second[key][-1][-2:])

    def test_first_goal_counts_own_goal_and_ignores_keeper_duplicate(self):
        events = [
            dict(matchId=1, matchPeriod="1H", eventName="Save attempt", eventSec=899, tags=[{"id":101}]),
            dict(matchId=1, matchPeriod="1H", eventName="Shot", eventSec=900, tags=[{"id":101}]),
            dict(matchId=2, matchPeriod="1H", eventName="Pass", eventSec=2750, tags=[{"id":102}]),
            dict(matchId=3, matchPeriod="2H", eventName="Shot", eventSec=80, tags=[{"id":101}]),
        ]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.zip"
            with ZipFile(path, "w") as archive:
                for league in ("England", "France", "Germany", "Italy", "Spain"):
                    archive.writestr(f"events_{league}.json", json.dumps(events))
            self.assertEqual(first_goal_intervals(path)["England"],
                             {"15–30": 1, "30–перерыв": 1, "нет гола": 1})
