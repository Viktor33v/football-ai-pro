from datetime import date,timedelta
from unittest import SkipTest, TestCase

try:
    from research.v341_half_expanding import exp_form, feature_rows, partitions, resampled_gains
except ModuleNotFoundError as error:
    if error.name not in {"numpy", "sklearn", "scipy"}:
        raise
    raise SkipTest("Optional offline research dependencies are unavailable") from error


class ExpandingHalfTests(TestCase):
    def test_exponential_weight_favors_latest_match(self):
        goal = (2,0,True,1.,1.)
        blank = (0,0,True,1.,1.)
        self.assertGreater(exp_form([blank,goal],True,10,.85,(1.,1.),.3)[0],
                           exp_form([goal,blank],True,10,.85,(1.,1.),.3)[0])

    def test_no_same_or_previous_day_results_in_features(self):
        end = date(2025,8,30)
        def games(previous):
            rows = {end-timedelta(days=i):[(2025,"en.1","A","B",0,0)] for i in range(1,24)}
            rows[end-timedelta(days=1)] = [(2025,"en.1","A","B",previous,0)]
            rows[end] = [(2025,"en.1","A","B",0,1)]
            rows[end+timedelta(days=1)] = [(2025,"en.1","A","B",0,1)]
            return {r["day"]:r for r in feature_rows(rows)}
        before, after = games(0),games(5)
        self.assertEqual(before[end]["x"],after[end]["x"])
        self.assertNotEqual(before[end+timedelta(days=1)]["x"],after[end+timedelta(days=1)]["x"])

    def test_training_cutoff_ignores_adjacent_day_and_target_season(self):
        day = date(2025,8,10)
        rows = [{"year":2024,"day":day-timedelta(days=2)},
                {"year":2024,"day":day-timedelta(days=1)},
                {"year":2025,"day":day},{"year":2026,"day":day+timedelta(days=2)}]
        self.assertEqual(partitions(rows,2025),([rows[0]],[rows[2]]))

    def test_paired_gain_zero_for_equal_predictions(self):
        rows = [{"day":date(2025,8,10)+timedelta(days=i*14),"y":i%2} for i in range(5)]
        result = resampled_gains(rows,[.5]*5,[.5]*5,27)
        self.assertEqual((result["gain"],result["ci95"],result["blocks"]),(0.,[0.,0.],5))
