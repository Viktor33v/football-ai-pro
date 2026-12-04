"""Historical V34 yellow-card research. Run with the local Wyscout archives."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby
import json
from statistics import mean, pstdev

from audit_btts_leagues import interval
from audit_corners_1h_v34 import FINAL_START, TUNE_START, score, select
from audit_stats_v34 import load_wyscout
from btts_v31 import metrics
from calibration import validate_walk_forward
from bot import prob

WINDOWS = (5, 10, 20)
# Manually linked from the official PL matchweek 28 and 36 announcements.
APPOINTMENTS = {
    fixture: (date.fromisoformat(published), referee)
    for published, fixtures in (
        ("2018-02-20", {2499989: 388333, 2499990: 385911, 2499991: 385909,
                        2499992: 379443, 2499993: 385704, 2499994: 384965,
                        2499995: 385912, 2499996: 384888, 2499997: 378952,
                        2499998: 381851}),
        ("2018-04-24", {2500069: 388333, 2500070: 385909, 2500071: 381852,
                        2500072: 385911, 2500073: 385704, 2500074: 385718,
                        2500075: 378952, 2500076: 381851, 2500077: 384965,
                        2500078: 385915}),
    )
    for fixture, referee in fixtures.items()
}


@dataclass(frozen=True)
class Fixture:
    game: object
    fixture_id: int
    referee: int | None
    stats: tuple


@dataclass(frozen=True)
class Row:
    day: date
    league: str
    count: int
    base: float
    v33: float
    rates: dict
    inputs: tuple
    referee_effect: float | None
    referee_history: int
    appointment_changed: bool

    @property
    def actual(self):
        return self.count >= 4


def cards_fixture(game, metadata, events):
    fouls = Counter()
    duels = Counter()
    for event in events:
        if event["matchPeriod"] in {"1H", "2H"}:
            if event["eventName"] == "Foul":
                fouls[event["teamId"]] += 1
            if event["eventName"] == "Duel":
                duels[event["teamId"]] += 1
    officials = [r["refereeId"] for r in metadata["referees"] if r["role"] == "referee"]
    return Fixture(game, metadata["wyId"], officials[0] if len(officials) == 1 else None,
                   tuple((extra[4], fouls[team], duels[team])
                         for team, extra in zip(game.teams, game.extras)))


def rows_for(fixtures, appointments):
    league = defaultdict(list)
    histories = defaultdict(list)
    officials = defaultdict(list)
    pending = []
    for day, batch in groupby(sorted(fixtures, key=lambda f: f.game.day), key=lambda f: f.game.day):
        eligible = day - timedelta(days=1)
        available = [f for f in pending if f.game.day < eligible]
        pending = [f for f in pending if f.game.day >= eligible]
        for fixture in available:
            game = fixture.game
            league_rows = league[game.league]
            if fixture.referee is not None and len(league_rows) >= 30:
                # Use a prior-day league expectation even when recording past referee games.
                past = [total for stamp, *_, total in league_rows
                        if stamp < game.day - timedelta(days=1)]
                if len(past) >= 30:
                    officials[game.league, fixture.referee].append(
                        sum(s[0] for s in fixture.stats) - mean(past))
            league_rows.append((game.day, fixture.stats[0], fixture.stats[1],
                                sum(s[0] for s in fixture.stats)))
            for side, team in enumerate(game.teams):
                histories[game.league, team].append((side, *fixture.stats[side],
                                                     fixture.stats[1-side][0]))
        for fixture in batch:
            pending.append(fixture)
            game = fixture.game
            lh = league[game.league]
            teams = [histories[game.league, t] for t in game.teams]
            if len(lh) < 30 or min(map(len, teams)) < 6:
                continue
            league_rate = mean(total for _, _, _, total in lh)
            base = (1 + sum(total >= 4 for _, _, _, total in lh))/(2+len(lh))
            avg_fouls = mean(h[1]+a[1] for _, h, a, _ in lh)
            v33_fouls = sum(mean(r[2] for r in history[-20:]) for history in teams)
            foul_factor = .8+.2*min(1.2, max(.8, v33_fouls/avg_fouls)) if avg_fouls else 1.
            v33_rate = league_rate/2
            rates = {}
            inputs = [league_rate]
            for window in WINDOWS:
                form = []
                for side, history in enumerate(teams):
                    recent = history[-window:]
                    venue = [r for r in history if r[0] == side][-window:]
                    shrunk = [(sum(r[i] for r in venue)+5*mean(r[i] for r in recent))/(5+len(venue))
                              for i in (1, 2, 3, 4)]
                    form.append(shrunk)
                    inputs.extend((*shrunk, pstdev(r[1] for r in recent)))
                    if window == 20:
                        v33_venue = venue[-10:]
                        v33_rate += foul_factor*(sum(r[1] for r in v33_venue)+5*mean(r[1] for r in recent))/(2*(5+len(v33_venue)))
                model_rate = sum(.7*team[0]+.3*opponent[3]
                                 for team, opponent in (form, form[::-1]))
                fouls = sum(team[1] for team in form)
                rate_factor = .8+.2*min(1.2, max(.8, fouls/avg_fouls)) if avg_fouls else 1.
                rates[window] = max(.1, .25*league_rate+.75*model_rate*rate_factor)
            published, assigned = appointments.get(fixture.fixture_id, (day, None))
            ref_history = officials[game.league, assigned] if published < day and assigned else []
            yield Row(day, game.league, sum(s[0] for s in fixture.stats), base,
                      .75*prob(v33_rate, 4)+.25*base, rates, tuple(inputs),
                      max(-1., min(1., sum(ref_history)/(len(ref_history)+12))) if ref_history else None,
                      len(ref_history), bool(published < day and assigned != fixture.referee))


def referee_test(final, window):
    rows = [r for r in final if r.referee_effect is not None]
    if not rows:
        return {"n": 0}
    actual = [r.actual for r in rows]
    plain = [prob(r.rates[window], 4) for r in rows]
    adjusted = [prob(max(.1, r.rates[window]+r.referee_effect), 4) for r in rows]
    changes = [(a-y)**2-(b-y)**2 for a, b, y in zip(plain, adjusted, actual)]
    return dict(n=len(rows), dates=len({r.day for r in rows}),
                history_range=[min(r.referee_history for r in rows), max(r.referee_history for r in rows)],
                changed=sum(r.appointment_changed for r in rows),
                without_referee=metrics(plain, actual), with_referee=metrics(adjusted, actual),
                gain=mean(changes), ci95=interval([str(r.day) for r in rows], changes))


def run(matches, events):
    fixtures, coverage = load_wyscout(matches, events, fixture_builder=cards_fixture)
    rows = list(rows_for(fixtures, APPOINTMENTS))
    embargo = timedelta(days=1)
    train = [r for r in rows if r.day < TUNE_START-embargo]
    tune = [r for r in rows if TUNE_START <= r.day < FINAL_START-embargo]
    final = [r for r in rows if FINAL_START <= r.day]
    predictors, config = select(train, tune)
    calibrate, _, audit = validate_walk_forward(
        [(str(r.day), r.v33, r.base, r.actual) for r in train+tune])
    predictors["v33"] = lambda r: calibrate(r.v33)
    config["v33"] = {"calibration_enabled": audit["calibration_enabled"]}
    # One family for four model-to-league comparisons and three model-to-V33 comparisons
    # across the pooled dataset and each of the five leagues.
    comparisons = 7*(1+len(coverage))
    by_league = {name: [r for r in final if r.league == name] for name in coverage}
    tables = {}
    for name, sample in {"pooled": final, **by_league}.items():
        tables[name] = score(sample, predictors, comparisons, league_gate=name != "pooled")
        for model in ("poisson", "negative_binomial", "logistic"):
            changes = [(predictors["v33"](r)-r.actual)**2-(predictors[model](r)-r.actual)**2
                       for r in sample]
            tables[name][model].update(
                gain_vs_v33=mean(changes),
                ci95_vs_v33=interval([str(r.day) for r in sample], changes, comparisons=comparisons))
    return dict(coverage=coverage, train=len(train), tune=len(tune), final=len(final),
                config=config, scores=tables, comparisons=comparisons,
                referee=referee_test(final, config["poisson"]["window"]))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("matches")
    parser.add_argument("events")
    args = parser.parse_args()
    print(json.dumps(run(args.matches, args.events), indent=2))
