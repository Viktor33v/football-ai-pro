"""Football AI PRO synthetic rates and full-time goal markets."""
from adapter_input import number, read, verify_snapshot


def adapt(raw):
    fixture, feed, v = read(raw, "football.snapshot.v1", "home_rate", "away_rate",
                            "goals_over25", "both_score")
    feed["rates"] = dict(home=number(v["home_rate"], 20), away=number(v["away_rate"], 20))
    feed["goals"] = {"p": {"2": number(v["goals_over25"]), "3": number(v["both_score"])}}
    verify_snapshot(raw, "football.snapshot.v1")
    return fixture, feed
