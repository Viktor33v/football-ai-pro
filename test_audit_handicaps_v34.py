from datetime import date, timedelta
from unittest import TestCase

from audit_handicaps_v34 import dixon_probabilities, rows_for, settlement_audit
from audit_odds_v34 import replay_quote
from handicaps import HANDICAPS, outcomes, probabilities


class HandicapResearchTests(TestCase):
    def test_half_goal_boundaries_and_dixon_coles_cancellation(self):
        self.assertEqual(outcomes(1, 0), {5: 1, 6: 0, 7: 1, 8: 0})
        self.assertEqual(outcomes(2, 0), {5: 1, 6: 1, 7: 0, 8: 0})
        self.assertEqual(outcomes(0, 2), {5: 0, 6: 0, 7: 1, 8: 1})
        for rates in ((1.6, 1.1), (.8, 2.3)):
            adjusted = dixon_probabilities(rates, -.08)
            for m, value in probabilities(*rates).items():
                self.assertAlmostEqual(value, adjusted[m], places=14)
            self.assertAlmostEqual(adjusted[5]+adjusted[8], 1.)
            self.assertAlmostEqual(adjusted[6]+adjusted[7], 1.)

    def test_all_four_markets_replay_only_exact_side_and_signed_line(self):
        kickoff = "2026-12-05T14:00:00+00:00"
        received = "2026-12-05T12:00:00+00:00"
        fixture = dict(fixture_id=7, competition="PL", home="Arsenal FC", away="Chelsea FC",
                       kickoff=kickoff, schedule={"status": "verified"})
        for label, side, line in HANDICAPS.values():
            team = fixture["home" if side == 1 else "away"]
            other = fixture["away" if side == 1 else "home"]
            event = dict(id="m", sport_key="soccer_epl", home_team=fixture["home"],
                         away_team=fixture["away"], commence_time=kickoff,
                         bookmakers=[dict(key="onexbet", markets=[dict(key="alternate_spreads",
                             last_update=received, outcomes=[dict(name=other, point=line, price=2.1),
                                                             dict(name=team, point=-line, price=1.7)])])])
            with self.subTest(market=label):
                row = dict(fixture, market=label)
                value, reasons = replay_quote(row, [event], "onexbet", "alternate_spreads", received)
                self.assertIsNone(value)
                self.assertSetEqual(set(reasons), {"wrong_line", "wrong_side"})
                event["bookmakers"][0]["markets"][0]["outcomes"].append(dict(name=team, point=line, price=1.9))
                value, reasons = replay_quote(row, [event], "onexbet", "alternate_spreads", received)
                self.assertEqual(value["price"], 1.9)
                self.assertEqual(reasons, [])

    def test_embargo_applies_to_goal_form_and_elo(self):
        start = date(2020, 8, 1)
        games = [(start+timedelta(days=i), "2020-21", "en.1", "A", "B",
                  (2, 1), (1, 0)) for i in range(26)]
        changed = list(games)
        changed[22] = (*changed[22][:-2], (0, 4), (0, 1))
        before = {r.day: r for r in rows_for(games)}
        after = {r.day: r for r in rows_for(changed)}
        for i in (22, 23):
            day = str(games[i][0])
            self.assertEqual(before[day].elo, after[day].elo)
            self.assertEqual(before[day].features, after[day].features)
        day = str(games[24][0])
        self.assertNotEqual(before[day].elo, after[day].elo)
        self.assertNotEqual(before[day].features, after[day].features)

    def test_settlement_counts_regular_time_and_flags_changed_outcome(self):
        result = {"7":dict(status="FINISHED", score={"duration":"REGULAR",
                                                     "fullTime":{"home":0,"away":2}})}
        journal = {"a":dict(fixture_id=7, market="Ф2 -1.5", result=1),
                   "b":dict(fixture_id=7, market="Ф1 +1.5", result=1)}
        counts = settlement_audit(journal, result)["counts"]
        self.assertEqual(counts["settled_rechecked"], 2)
        self.assertEqual(counts["settlement_mismatch"], 1)
