"""Descriptive stress scenarios. These never provide an admission decision."""
from datetime import timedelta
from pathlib import Path
import json
import sys

from stage71 import Pair, PLAN, scores, Point
from stage721 import models
from stage721_sim import START,synthetic_markets
from stage721_stats import archive, intervals, sensitivity


def stability():
    results=[]
    for weeks in range(12,21):
        n=min(22*weeks,PLAN['fixtures'])
        rows=[]
        for i in range(n):
            week=i%weeks
            kickoff=START+timedelta(weeks=week)
            p,q=models(tuple(sorted(synthetic_markets(i%8).items())))
            outcome = (i//weeks+week)%3
            rows.append(Pair(f'fd:{i+1}',kickoff-timedelta(minutes=30),kickoff,
                             kickoff+timedelta(hours=3),p,q,outcome))
        results.append(dict(weeks=weeks,n=n,feasible=n==300,
                            intervals=intervals(rows),sensitivity=sensitivity(rows,n)))
    return results


if __name__=='__main__':
    print(json.dumps(dict(real=archive(Path(sys.argv[1])),stress=stability()),
                     indent=2,sort_keys=True,allow_nan=False))
