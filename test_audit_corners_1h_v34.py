from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from audit_corners_1h_v34 import WYSCOUT_FIRST_HALF_CORNERS, impect_first_half, load_footystats, negative_binomial, rows_for
from audit_stats_v34 import Game
from bot import prob


class CornersFirstHalfResearchTests(TestCase):
    def test_negative_binomial_poisson_limit(self):
        self.assertEqual(negative_binomial(4.2, 0.), prob(4.2, 4))
        self.assertAlmostEqual(negative_binomial(4.2, 1e-8), prob(4.2, 4), places=6)

    def test_only_explicit_first_half_corners_are_counted(self):
        events = [
            {"id":1, "periodId":1, "actionType":"CORNER", "squadId":11},
            {"id":2, "periodId":2, "actionType":"CORNER", "squadId":22},
            {"id":3, "periodId":1, "actionType":"SHOT", "squadId":22},
        ]
        self.assertEqual(impect_first_half(events, (11, 22)), ((1,), (0,)))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            impect_first_half([*events, events[0]], (11, 22))

    def test_footystats_rejects_absent_or_inconsistent_first_half(self):
        row = dict(id=1, season="2024/2025", status="complete", homeID=11, awayID=22,
                   date_unix=1723834800, team_a_corners=5, team_b_corners=7,
                   team_a_fh_corners=0, team_b_fh_corners=3,
                   team_a_2h_corners=5, team_b_2h_corners=4, corner_fh_count=3)
        missing = dict(row, id=2)
        del missing["team_a_fh_corners"]
        wrong = dict(row, id=3, team_b_fh_corners=4)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.json"
            path.write_text(json.dumps({"data": [row, missing, wrong]}))
            games, counts = load_footystats(path)
        self.assertEqual([game.extras for game in games], [((0,), (3,))])
        self.assertEqual(counts["missing_or_conflicting_halves"], 2)

    def test_form_uses_first_half_history_and_enforces_embargo(self):
        start = date(2018, 1, 1)
        games = [Game(start+timedelta(days=i), "L", (1, 2), ((1, 0), (0, 0)),
                      ((0, 0, 9, 2), (0, 0, 8, 1))) for i in range(26)]
        changed = list(games)
        changed[22] = Game(games[22].day, "L", (1, 2), ((1, 0), (0, 0)),
                           ((0, 0, 11, 5), (0, 0, 12, 2)))
        original = {r.day: r for r in rows_for(games, WYSCOUT_FIRST_HALF_CORNERS)}
        modified = {r.day: r for r in rows_for(changed, WYSCOUT_FIRST_HALF_CORNERS)}
        self.assertEqual(original[games[22].day].count, 3)
        self.assertEqual(modified[games[22].day].count, 7)
        for index in (22, 23):
            self.assertEqual(original[games[index].day].inputs, modified[games[index].day].inputs)
        self.assertNotEqual(original[games[24].day].inputs, modified[games[24].day].inputs)
