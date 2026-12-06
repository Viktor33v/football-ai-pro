from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from audit_corners_stage6 import Match, load_footystats, rows_for, total_mass, verified_corners


class CornersStage6Tests(TestCase):
    def test_whole_match_includes_second_half_without_contaminating_first(self):
        def event(i, period, team):
            return {"id":i,"matchPeriod":period,"teamId":team,"subEventName":"Corner",
                    "eventName":"Free Kick","tags":[]}
        first,second = event(1,"1H",2),event(2,"2H",1)
        scores = ((0,0),(0,0))
        self.assertEqual(verified_corners([first,second], (1,2), scores), ((1,1),(0,1)))
        with self.assertRaisesRegex(ValueError,"Incomplete"):
            verified_corners([second], (1,2), scores)
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            verified_corners([first,second,second], (1,2), scores)

    def test_incomplete_footystats_half_stays_missing_with_full_history_valid(self):
        row = dict(id=1,season="2024/2025",status="complete",homeID=10,awayID=20,date_unix=1736000000,
                   team_a_corners=4,team_b_corners=5,team_a_fh_corners=3,team_b_fh_corners=1,
                   team_a_2h_corners=1,team_b_2h_corners=4,corner_fh_count=4)
        with TemporaryDirectory() as directory:
            path = Path(directory)/"demo.json"
            path.write_text(json.dumps({"data":[row,dict(row,id=2,team_b_fh_corners=None)]}))
            games, coverage = load_footystats(path)
        self.assertEqual((coverage["full"],coverage["half"]),(2,1))
        self.assertEqual(games[1].full,(4,5))
        self.assertIsNone(games[1].half)

    def test_current_and_previous_days_do_not_change_rate_and_absent_halves_do_not_score(self):
        start = date(2026,9,1)
        games = [Match(start+timedelta(days=i),"England",(1,2),(7+i%3,5),(i%5,2))
                 for i in range(36)]
        a = list(rows_for(games,"half",4))[-1]
        games[-2] = Match(games[-2].day,"England",(1,2),(7,5),(7,5))
        games[-1] = Match(games[-1].day,"England",(1,2),(7,5),(4,0))
        b = list(rows_for(games,"half",4))[-1]
        self.assertEqual(a["rates"],b["rates"])
        self.assertEqual(a["frequencies"],b["frequencies"])
        self.assertNotEqual(a["actual"],b["actual"])
        games[-1] = Match(games[-1].day,"England",(1,2),(7,5),None)
        self.assertLess(list(rows_for(games,"half",4))[-1]["day"],games[-1].day)
        self.assertEqual(list(rows_for(games,"full",9))[-1]["day"],games[-1].day)

    def test_common_gamma_and_independent_negative_binomial_are_distinct(self):
        rates, shape = (2.,5.),4
        a = [total_mass(rates,shape,"gamma_poisson",n) for n in range(150)]
        b = [total_mass(rates,shape,"negative_binomial",n) for n in range(150)]
        self.assertAlmostEqual(sum(a),1.)
        self.assertAlmostEqual(sum(b),1.)
        self.assertNotAlmostEqual(a[0],b[0])
        self.assertEqual(total_mass(rates,None,"gamma_poisson",4),
                         total_mass(rates,None,"negative_binomial",4))
