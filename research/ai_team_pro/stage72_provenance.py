"""Compare archived p (never price or implied probability) with read-only Git objects."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

from stage72 import F, T, SOURCE, PAIRS, old, latest, require, utc, team


def audit(folder, clones):
    groups = defaultdict(list)
    counts = {F:0,T:0}
    for split in ('train','test'):
        rows = old.read(folder,split+'.csv')
        latest(rows)
        for r in rows:
            if r['archive'] in SOURCE:
                groups[r['forecast_url']].append(r)
    leagues = {}
    priced = 0
    for url,rows in groups.items():
        src = rows[0]['archive']
        ns,repo,path = SOURCE[src]
        rev = url.split('/blob/')[1][:40]
        require(re.fullmatch('[0-9a-f]{40}',rev),'object_id')

        def git(*args):
            return subprocess.check_output(['git','-C',str(clones/repo),*args])

        commit = utc(git('show','-s','--format=%cI',rev).decode().strip())
        raw = json.loads(git('show',rev+':'+path))
        observed = {}

        def put(key, value):
            require(key not in observed,'duplicate_source')
            observed[key] = value

        if src==F:
            for x in raw.values():
                if x.get('result') is not None:
                    continue
                key = ('fd:'+str(x['fixture_id']),x.get('model_version'),x['market'])
                put(key,(x['home'],x['away'],utc(x['created']),utc(x['kickoff']),
                         x['p'],bool(x.get('priced_forecast'))))
        else:
            for fid,league,ms,h,a,markets in raw['rows']:
                leagues[fid] = league
                for k,p in markets.items():
                    put((fid,raw['model'],k),(h,a,datetime.fromtimestamp(raw['issued_ms']/1000,timezone.utc),
                                              datetime.fromtimestamp(ms/1000,timezone.utc),p,False))
        for r in rows:
            h,a,created,kick,p,quote = observed[r['fixture'],r['model'],r['market']]
            require(team(h)==team(r['home']) and team(a)==team(r['away'])
                    and created==utc(r['created']) and kick==utc(r['kickoff'])
                    and commit==utc(r['first_commit']) and max(commit,created)<kick
                    and p==float(r['p']), 'source_mismatch')
            priced += int(quote)
            counts[src] += 1
    require(all(leagues[ol]==league for fd,ol,league,*rest in PAIRS),'league')
    return dict(rows=counts,git_snapshots=len(groups),priced_metadata=priced,
                used_odds=0,bookmaker_overround='UNKNOWN_NO_COMPLETE_1X2_QUOTES')


if __name__=='__main__':
    print(json.dumps(audit(Path(sys.argv[1]),Path(sys.argv[2])),indent=2))
