from datetime import date, timedelta
from unittest import TestCase

from audit_stats_v34 import Game, rows_for, wyscout_events


class StatsResearchTests(TestCase):
    def test_event_counts_use_regular_periods_and_published_card_codes(self):
        def event(i, period="1H", name="Foul", sub="Foul", tags=()):
            return dict(id=i, matchPeriod=period, teamId=1, eventName=name,
                        subEventName=sub, tags=[{"id": tag} for tag in tags])

        rows = [
            event(1, tags=(1702,)),
            event(2, period="2H", tags=(1703, 1701)),
            event(3, name="Free Kick", sub="Corner"),
            event(4, name="Free Kick", sub="Penalty", tags=(101,)),
            event(5, period="E1", name="Shot", sub="Shot", tags=(101,)),
        ]
        stats = wyscout_events(rows)
        self.assertEqual(stats[1, "1H"], {"yellow":1, "red":0, "corners":1, "shots":1, "goal":1})
        self.assertEqual(stats[1, "2H"], {"yellow":1, "red":1})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            wyscout_events([*rows, rows[0]])

    def test_optional_features_respect_same_and_previous_day_embargo(self):
        start = date(2018, 1, 1)
        games = [Game(start+timedelta(days=i), "L", (1, 2), ((2, 1), (1, 0)), ((9,), (5,)))
                 for i in range(13)]
        altered = list(games)
        altered[9] = Game(games[9].day, "L", (1, 2), ((3, 0), (0, 0)), ((22,), (1,)))
        before = {row[0]: row for row in rows_for(games)}
        after = {row[0]: row for row in rows_for(altered)}
        for index in (9, 10):
            day = games[index].day
            self.assertEqual(before[day][:3], after[day][:3])
            self.assertEqual(before[day][4], after[day][4])
        day = games[11].day
        self.assertNotEqual(before[day][2], after[day][2])
