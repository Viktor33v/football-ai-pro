from datetime import date, timedelta
from unittest import TestCase

from audit_btts_leagues import TRAIN, TUNE, walk
from audit_btts_v34 import FINAL, evaluate, venue_stability

CONFIG = (.96, 24, 24, .5)
REFERENCES = {"dixon_coles": (0., 20, 0., 1.), "gamma": (0., CONFIG, 0., 1.)}


class V34ResearchTests(TestCase):
    def test_result_embargo_applies_to_venue_stability_and_references(self):
        start = date(2019, 8, 1)
        days = [(start+timedelta(days=i), [("A", "B", 1, 1)]) for i in range(26)]
        changed = list(days)
        changed[22] = (days[22][0], [("A", "B", 6, 0)])
        def predict(series):
            return {r[0]: r[2:5] for r in walk(
                [("2019-20", set(), series, 0)], "en.1", configs=(CONFIG,),
                extra_features=venue_stability)}
        original, modified = predict(days), predict(changed)
        for i in (22, 23):
            key = str(days[i][0])
            self.assertEqual(original[key], modified[key])
        key = str(days[24][0])
        self.assertNotEqual(original[key][2]["extra"], modified[key][2]["extra"])

    def test_holdout_labels_do_not_select_blends_or_probabilities(self):
        rows = []
        for season in (TRAIN[-1], TUNE[-1], FINAL):
            for i in range(12):
                rows.append((f"{season[:4]}-08-{i+1:02d}", season, .55,
                             dict.fromkeys((5, 10, 20), (1.2+i/10, 1.1)),
                             {0: (1.5, 1.2), "extra": [float(i)]}, 1, i % 2))
        first = evaluate(rows, REFERENCES)
        modified = [(*r[:-1], 1-r[-1]) if r[1] == FINAL else r for r in rows]
        second = evaluate(modified, REFERENCES)
        self.assertEqual(first["weights"], second["weights"])
        self.assertEqual([r[2] for r in first["rows"]], [r[2] for r in second["rows"]])
