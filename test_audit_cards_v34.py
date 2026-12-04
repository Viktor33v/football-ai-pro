from datetime import date, timedelta
import unittest

from audit_cards_v34 import Fixture, cards_fixture, rows_for
from audit_stats_v34 import Game, wyscout_events


class CardsResearchTest(unittest.TestCase):
    def test_count_distinguishes_yellow_straight_red_and_second_caution(self):
        events = [
            dict(id=i, matchPeriod=period, teamId=10, eventName="Foul",
                 subEventName="Foul", tags=[{"id": tag}])
            for i, (period, tag) in enumerate((("1H", 1702), ("2H", 1703),
                                                ("2H", 1701), ("P", 1702)))
        ]
        counts = wyscout_events(events)
        self.assertEqual(counts[10, "1H"]["yellow"], 1)
        self.assertEqual(counts[10, "2H"]["yellow"], 1)
        self.assertEqual(counts[10, "2H"]["red"], 2)
        game = Game(date(2018, 4, 20), "England", (10, 20), (), ((0, 0, 0, 0, 2), (0,)*5))
        fixture = cards_fixture(game, {"wyId": 1, "referees": [
            {"role": "referee", "refereeId": 2}, {"role": "firstAssistant", "refereeId": 3}
        ]}, events)
        self.assertEqual(fixture.stats, ((2, 3, 0), (0, 0, 0)))
        self.assertEqual(fixture.referee, 2)

    def test_target_official_requires_publication_and_uses_only_old_results(self):
        start = date(2018, 1, 1)

        def fixture(i, cards, referee=7):
            return Fixture(Game(start+timedelta(days=i), "England", (10, 20), (), ()),
                           i, referee, ((cards, 10, 12), (cards, 10, 12)))

        past = [fixture(i, 2) for i in range(44)]
        target = fixture(44, 9, referee=42)
        rows = list(rows_for(past+[target], {44: (target.game.day-timedelta(days=1), 7)}))
        row = rows[-1]
        self.assertEqual(row.referee_history, 12)
        self.assertTrue(row.appointment_changed)
        self.assertEqual(row.referee_effect, 0.)
        hindsight = list(rows_for(past+[target], {44: (target.game.day, 42)}))[-1]
        self.assertIsNone(hindsight.referee_effect)
        changed = list(rows_for(past[:-1]+[fixture(43, 12), fixture(44, 0, 9)],
                                {44: (target.game.day-timedelta(days=1), 7)}))[-1]
        self.assertEqual((row.base, row.v33, row.rates, row.inputs, row.referee_effect),
                         (changed.base, changed.v33, changed.rates, changed.inputs, changed.referee_effect))
        self.assertNotEqual(row.actual, changed.actual)
