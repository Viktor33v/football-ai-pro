"""Read-only verification of published snapshots and journals."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from statistics import mean
import json

from bookmaker import MARKETS, current_quote, quote_matches_fixture, timestamp
from btts_v31 import metrics
from commands import MARKET_ORDER
from forward28 import regular_full_score
from handicaps import HANDICAP_LABELS
from priced_audit import minimum_profitable, summary

THRESHOLDS = (.70,.75,.80,.85,.90,.95)
PAIRS = (("Ф1 +1.5","Ф2 -1.5"),("Ф2 +1.5","Ф1 -1.5"))


def dated_predictions(journals):
    groups = defaultdict(list)
    for journal in journals:
        for row in journal.values():
            if row.get("market") not in MARKET_ORDER or type(row.get("result")) is not int:
                continue
            kickoff, created = (timestamp(row.get(key)) for key in ("kickoff","created"))
            p = row.get("p")
            if (not kickoff or not created or created>=kickoff
                    or type(p) not in (int,float) or not 0<=p<=1 or row["result"] not in (0,1)):
                continue
            groups[row.get("model_version","legacy"),row["market"]].append((p,row["result"]))
    return groups


def quality(journals):
    output = defaultdict(dict)
    for (version, market), rows in dated_predictions(journals).items():
        p,y = zip(*rows)
        bands = {}
        for threshold in THRESHOLDS:
            sample = [(p,y) for p,y in rows if p >= threshold]
            bands[str(threshold)] = dict(n=len(sample), failures=sum(1-y for _,y in sample),
                                        gap=mean(p-y for p,y in sample) if sample else None)
        output[version][market] = dict(**metrics(p,y), thresholds=bands)
    return output


def strict_identity(row):
    quote = row.get("bookmaker_quote")
    if not quote or row.get("market") not in MARKETS:
        return False
    received = timestamp(quote.get("received_at"))
    return bool(received and quote_matches_fixture(row,quote,received) and current_quote(row,received))


def audit(snapshot, forward, extra, archive):
    now = timestamp(snapshot["created"])
    by_fixture = defaultdict(dict)
    states = defaultdict(set)
    observations = []
    for row in snapshot["rows"]:
        fid = row.get("fixture_id")
        if type(fid) is int:
            by_fixture[fid][row["market"]] = row["p"]
            states[fid].add((row.get("schedule") or {}).get("status","unknown"))
        if row.get("bookmaker_quote"):
            q = row["bookmaker_quote"]
            if not timestamp(q.get("received_at")):
                continue
            observations.append(dict(fixture=fid,market=row["market"],p=row["p"],price=q["price"],
                                     kickoff=row["kickoff"],received=q["received_at"],
                                     ev=row["p"]*q["price"]-1,
                                     break_even=str(minimum_profitable(row["p"])),
                                     exact=strict_identity(row),
                                     expires=(timestamp(q["updated_at"])+timedelta(minutes=30)).isoformat(),
                                     side=q.get("side"),line=q.get("line"),sport=q.get("provider_sport_key")))
    coherence = Counter()
    for market in by_fixture.values():
        for first, second in PAIRS:
            if first in market and second in market:
                coherence["mirror_pairs"] += 1
                coherence["mirror_disagree"] += abs(market[first]+market[second]-1)>1e-10
        for team in ("Ф1","Ф2"):
            plus,minus = f"{team} +1.5",f"{team} -1.5"
            if plus in market and minus in market:
                coherence["monotone_pairs"] += 1
                coherence["monotone_disagree"] += market[plus]+1e-10 < market[minus]
        if "Угловые ТБ 8.5" in market and "Угловые 1Т ТБ 3.5" in market:
            coherence["both_corner_markets"] += 1

    missing = [row for row in forward.values() if row.get("market") in HANDICAP_LABELS
               and row.get("settlement_issue")=="fixture_absent" and row.get("result") is None]
    missing_ids = {row["fixture_id"] for row in missing}
    missing_matches = {r["fixture_id"]: {k:r[k] for k in ("home","away","kickoff")}
                       for r in missing}
    for fid, details in missing_matches.items():
        details["in_archive"] = str(fid) in archive

    settled_checks = Counter()
    for row in forward.values():
        if row.get("market") not in HANDICAP_LABELS or row.get("result") not in (0,1):
            continue
        fixture = archive.get(str(row["fixture_id"]),{})
        result = regular_full_score(fixture)
        if result is None:
            settled_checks["unavailable"] += 1
            continue
        side,line = HANDICAP_LABELS[row["market"]]
        settled_checks["checked"] += 1
        settled_checks["mismatch"] += int(side*(result[0]-result[1])+line>0)!=row["result"]

    paired = Counter()
    for rows in (forward.values(),extra.values()):
        seen = Counter((r["fixture_id"],r["market"],r.get("model_version")) for r in rows if r.get("fixture_id"))
        paired["duplicate_id_market_version"] += sum(n-1 for n in seen.values() if n>1)
    return dict(snapshot_created=now.isoformat(), snapshot_markets=Counter(r["market"] for r in snapshot["rows"]),
                snapshot_model=snapshot.get("model_version"), book=observations,
                schedule=Counter("/".join(sorted(s)) for s in states.values()),
                schedule_existing=snapshot.get("diagnostics",{}), coherence=coherence, quality=quality((forward,extra)),
                absent_handicaps=dict(rows=len(missing),ids=len(missing_ids),fixtures=missing_matches,
                                      versions=Counter(r["model_version"] for r in missing)),
                settled_handicap_checks=settled_checks, duplicates=paired, roi=summary(forward,extra))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("snapshot",type=Path)
    parser.add_argument("forward",type=Path)
    parser.add_argument("extra",type=Path)
    parser.add_argument("archive",type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(*(json.loads(path.read_text()) for path in
                             (args.snapshot,args.forward,args.extra,args.archive))),indent=2,ensure_ascii=False))
