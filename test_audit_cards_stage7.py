from datetime import date, timedelta
from dataclasses import replace
from unittest import TestCase

import bookmaker
import cards
from audit_cards_stage7 import MARKET, Fixture, cards_fixture, rows_for, stakes
from audit_corners_stage6 import Match


class CardsStage7Tests(TestCase):
    def test_yellow_red_and_betting_points_are_separate_in_normal_time(self):
        def event(period, tag):
            return dict(matchPeriod=period,teamId=10,eventName="Foul",tags=[{"id":tag}])
        game = Match(date(2018,1,1),"England",(10,20),(4,5),(2,2))
        coded = [event("1H",1702),event("2H",1703),event("2H",1701),event("E1",1702)]
        fixture = cards_fixture(game,{"wyId":1,"referees":[]},coded,((1,0),(0,0)))
        self.assertEqual(fixture.players[0],(2,3,0,2))
        self.assertEqual(set(m[0] for m in cards.ACTIVE_MARKETS.values()),{MARKET})
        self.assertNotIn(MARKET,bookmaker.MARKETS)
        self.assertIsNone(cards.pair({"home_red":"4","away_red":"1",
                                      "home_points":"30","away_points":"20"},"yellow"))

    def test_current_cards_and_recent_day_do_not_affect_prediction_or_official(self):
        first = date(2018,1,1)
        games = [Fixture(Match(first+timedelta(days=i),"England",(10,20),None,None),i,9,
                         ((i%4,11,23,0),(i%5,10,20,0)),(1,0)) for i in range(44)]
        target = games[-1]
        timely = {target.id:(target.game.day-timedelta(days=2),9)}
        reference = list(rows_for(games,timely))[-1]
        self.assertIsNotNone(reference["referee_effect"])
        games[-2] = replace(games[-2], players=((40,20,75,0),(40,20,75,0)))
        games[-1] = replace(target, referee=999, players=((0,0,0,0),(0,0,0,0)))
        row = list(rows_for(games,timely))[-1]
        for key in ("baseline","reference","rates","frequencies","referee_effect","stakes"):
            self.assertEqual(row[key],reference[key])
        self.assertNotEqual(row["actual"],reference["actual"])
        self.assertIsNone(list(rows_for(games,{target.id:(target.game.day,9)}))[-1]["referee_effect"])

    def test_stakes_is_a_predeclared_table_proxy(self):
        table = {i:[100-i,31] for i in range(20)}
        self.assertTrue(stakes(table,(2,4)))
        self.assertFalse(stakes(table,(1,18)))
        table[4][1] = 29
        self.assertFalse(stakes(table,(2,4)))

    def test_generic_card_total_with_same_number_is_not_exact_yellow_quote(self):
        from datetime import datetime, timezone
        now = datetime(2026,12,6,12,tzinfo=timezone.utc)
        event = {"bookmakers":[{"key":"book","markets":[
            {"key":"alternate_totals_cards","last_update":now.isoformat(),
             "outcomes":[{"name":"Over","point":3.5,"price":1.92}]}]}]}
        why = []
        self.assertIsNone(bookmaker.extract_quote(event,MARKET,"book",now,rejected=why))
        self.assertEqual(why,["unsupported_market"])
