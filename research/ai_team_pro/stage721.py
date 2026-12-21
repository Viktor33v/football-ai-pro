"""Stage 7.2.1. No connectors. Only deterministic, externally pinned offline inputs."""
from collections import Counter, defaultdict
from datetime import timedelta as td
from functools import lru_cache
import json

from quality import probability, require
from stage71 import pinned, PLAN, fixture_id, utc, Pair
from stage72 import team, FIELDS, F, rates, dc
from stage72_forward import DC, digest, encode
from stage721_store import SPEC

OFFLINE = pinned('stage721_offline.json','e8c2b3d5f623c70850a3d5106b7e446b982b40a6c4b0edf8d154a4de20b7708f')
ROOTS = ('score-a','score-b')
STAGES = PLAN['checkpoints_minutes']
STATES = {'FINISHED':'settle','POSTPONED':'postponed','ABANDONED':'abandoned','VOID':'void'}
ATTEMPTS = SPEC['attempt_offsets_seconds_before_checkpoint']


def canon(row):
    fid = fixture_id(row['id'])
    require(fid.startswith('fd:'),'unsupported_id')
    home,away = team(row['home']),team(row['away'])
    require(home!=away,'self_match')
    return dict(id=fid,home=home,away=away,kick=utc(row['kick']).isoformat())


def calendar(rows, expected, now):
    require(digest(rows)==expected,'calendar_changed')
    groups = defaultdict(list)
    by_id = defaultdict(set)
    unique = {}
    for r in rows:
        require(set(r)=={'id','home','away','kick'},'calendar_shape')
        game = canon(r)
        key = digest(game)
        if key in unique:
            continue
        unique[key] = game
        by_id[game['id']].add(key)
        groups[tuple(sorted((game['home'],game['away'])))].append(key)
    review = {k for keys in by_id.values() if len(keys)>1 for k in keys}
    for keys in groups.values():
        keys.sort(key=lambda k:utc(unique[k]['kick']))
        for left,right in zip(keys,keys[1:]):
            if utc(unique[right]['kick'])-utc(unique[left]['kick'])<=td(hours=SPEC['review_hours']):
                review.update((left,right))
    counts = Counter()
    chosen,skipped = [],[]
    for k,g in sorted(unique.items(),key=lambda kv:(utc(kv[1]['kick']),kv[1]['id'])):
        kick = utc(g['kick'])
        week = kick.isocalendar()[:2]
        if k in review:
            reason='REVIEW_REQUIRED'
        elif len(chosen)>=PLAN['fixtures']:
            reason='ROSTER_FULL'
        elif counts[week]>=SPEC['weekly_cap']:
            reason='WEEK_CAP'
        else:
            require(utc(now)<kick-td(minutes=62),'late_calendar')
            counts[week]+=1
            chosen.append(g)
            continue
        skipped.append(dict(game=g,reason=reason))
    require(len(chosen)==PLAN['fixtures'] and sum(n>=SPEC['minimum_usable_pairs_per_week']
            for n in counts.values())>=SPEC['minimum_usable_weeks'],'insufficient_calendar')
    return dict(selected=chosen,skipped=skipped,repeats=len(rows)-len(unique),manifest=expected)


@lru_cache(maxsize=1024)
def models(values):
    x,y,p = rates(dict(values))
    return p,dc(x,y,p,DC['rho'])


def snapshot(game,raw,now,end):
    require(set(raw)=={'game','observed','available','markets','model','source','sha256'}
            and raw['source']=='Football' and raw['model']=='V33.1','source')
    require(digest({k:v for k,v in raw.items() if k!='sha256'})==raw['sha256'],'snapshot_hash')
    require(canon(raw['game'])==game and set(raw['markets'])==FIELDS[F],'fixture_or_market')
    require(end-td(seconds=PLAN['window_seconds_before_checkpoint'])<=utc(raw['observed'])
            <=utc(raw['available'])<=now<=end
            and now-utc(raw['observed'])<=td(seconds=PLAN['max_age_seconds']),'stale')
    p,q = models(tuple(sorted((k,probability(v)) for k,v in raw['markets'].items())))
    return dict(raw=raw,baseline=p,challenger=q)


def verified_result(game, reports, now, previous):
    """Both independent offline exports must support the same state transition."""
    require(len(reports)==2 and {r['source'] for r in reports}==set(ROOTS),'two_sources')
    kick = utc(game['kick'])
    deadline = kick+td(days=SPEC['revision_days'])
    require(now<=deadline,'correction_expired')
    decisions = set()
    for r in reports:
        require(set(r)=={'source','upstream','game','status','duration','score','issued','reason'}
                and r['upstream']=={'score-a':'provider-A','score-b':'provider-B'}[r['source']],
                'upstream')
        require(canon(r['game'])==game and r['status'] in STATES,'event_identity')
        issued = utc(r['issued'])
        require(issued<=now and type(r['reason']) is str and r['reason'].strip(),'event_clock_or_reason')
        if previous:
            require(issued>utc(previous['issued']),'stale_revision')
        if r['status']=='FINISHED':
            require(issued>=kick+td(minutes=90) and r['duration']=='REGULAR','not_final')
            require(type(r['score']) is list and len(r['score'])==2 and
                    all(type(x) is int and 0<=x<=99 for x in r['score']),'score')
        else:
            require(r['score'] is None and r['duration'] is None,'invalid_exception')
        decisions.add((r['status'],encode(r['score'])))
    require(len(decisions)==1,'disagreement')
    status,score = decisions.pop()
    action = STATES[status]
    if previous:
        require(previous['score'] is not None and status=='FINISHED','selective_exclusion')
        require(previous['score']!=json.loads(score),'duplicate_result')
        action='amend'
    return action,dict(reports=reports,issued=max(utc(r['issued']) for r in reports).isoformat(),
                       score=json.loads(score),deadline=deadline.isoformat())


class OfflineTrial:
    """A complete schedule is enrolled in one event. No per-game admission endpoint."""
    def __init__(self, ledger, manifest, approved):
        pins,calendar_pin = dict(OFFLINE['sources']),OFFLINE['calendar']
        require(digest(manifest)==calendar_pin, "calendar_changed")
        self.log = ledger
        require(set(approved)==set(pins)==set(ROOTS) and
                all(digest(approved[s])==pins[s] for s in ROOTS),'evidence_pin')
        # Simulated offline trust boundary. No scores are available to the forecast function.
        self._files = json.loads(encode(approved))
        if not ledger.rows:
            info = calendar(manifest,calendar_pin,ledger.now()[0])
            ledger.append('roster',calendar_pin,dict(calendar=info,pins=pins),
                          deadline=utc(info['selected'][0]['kick'])-td(minutes=62,microseconds=1))
        root = ledger.rows[0]
        require(root['kind']=='roster' and root['key']==digest(manifest)
                and root['data']['pins']==pins,'roster_changed')
        self.info = root['data']['calendar']
        self.games = {g['id']:g for g in self.info['selected']}
        self.slots = {}
        self.attempts = Counter()
        self.last_attempt = {}
        self.results = {}
        self.blocks = set()
        self.health = Counter()
        for row in ledger.rows[1:]:
            self._apply(row)
        self._version = self.log.receipt

    def _apply(self,row):
        key,kind = row['key'],row['kind']
        if kind=='attempt':
            self.attempts[key]+=1
            self.last_attempt[key]=utc(row['time'][0])
        elif kind in ('prediction','miss'):
            require(key not in self.slots,'duplicate_prediction')
            self.slots[key]=row
            self.health[kind]+=1
        elif kind=='fault':
            self.health[row['data']['reason']]+=1
        elif kind=='review':
            self.blocks.add(key)
        elif kind in ('settle','amend','postponed','void','abandoned'):
            self.results[key]=row
        else:
            raise ValueError('unexpected_event')

    def _write(self,kind,key,data,deadline=None):
        require(self.log.receipt==self._version,'stale_scheduler')
        self._version=self.log.append(kind,key,data,deadline=deadline)
        self._apply(self.log.rows[-1])

    def ingest(self, fid, revision):
        """Only sequential exports. A conflict remains an integrity veto even on restart."""
        key = fixture_id(fid)
        require(key in self.games,'outside_roster')
        game = self.games[key]
        now = utc(self.log.now()[0])
        previous = self.results.get(key,{}).get('data')
        require(type(revision) is int and revision==(previous['revision']+1 if previous else 0),
                'revision_sequence')
        try:
            reports = [self._files[s][key][revision] for s in ROOTS]
            require(all(r["source"]==s for r,s in zip(reports,ROOTS)), "source_binding")
            action,data = verified_result(game,reports,now,previous)
        except (IndexError,KeyError,ValueError,TypeError) as exc:
            self._write('review',key,dict(revision=revision,reason=str(exc)))
            raise ValueError('result_review') from exc
        self._write(action,key,dict(data,revision=revision),utc(data['deadline']))

    def tick(self, reader):
        """One polling cycle. Requests are reserved durably before local reads."""
        for key,g in self.games.items():
            for stage in STAGES:
                slot = f'{key}@{stage}'
                if slot in self.slots:
                    continue
                end = utc(g['kick'])-td(minutes=stage)
                now = utc(self.log.now()[0])
                if now>end or key in self.results:
                    self._write('miss',slot,dict(reason='closed' if key in self.results else 'expired',
                                                attempts=self.attempts[slot]))
                    continue
                n = self.attempts[slot]
                if n>=len(ATTEMPTS):
                    self._write('miss',slot,dict(reason='retry_limit',attempts=n))
                    continue
                if now<end-td(seconds=ATTEMPTS[n]) or (n and now-self.last_attempt[slot]<td(seconds=45)):
                    continue
                self._write('attempt',slot,dict(number=n+1),end)
                try:
                    raw = reader(dict(g),stage,n+1)
                    data = snapshot(g,raw,utc(self.log.now()[0]),end)
                except (TimeoutError,ConnectionError,OSError,ValueError,KeyError,TypeError) as exc:
                    reason = 'temporary' if isinstance(exc,OSError) else 'invalid_snapshot'
                    self._write('fault',slot,dict(reason=reason,attempt=n+1))
                    if reason!='temporary' or n+1==len(ATTEMPTS):
                        self._write('miss',slot,dict(reason=reason,attempts=n+1))
                    continue
                self._write('prediction',slot,data,end)

    def closed_pairs(self, stage):
        require(self.log.verify()==self._version,'stale_scheduler')
        require(stage in STAGES,'stage')
        end = max(utc(g['kick']) for g in self.games.values())+td(days=SPEC['revision_days'])
        require(utc(self.log.now()[0])>=end,'open_trial')
        require(len(self.slots)==len(self.games)*len(STAGES),'unlogged_slots')
        require(all(digest(self._files[s])==OFFLINE['sources'][s] for s in ROOTS),'evidence_changed')
        # Missing, conflicting or selectively withheld exports never improve eligibility.
        for key in self.games:
            applied = self.results[key]['data']['revision']+1 if key in self.results else 0
            if any(len(self._files[root].get(key,[]))!=applied for root in ROOTS):
                self.blocks.add(key)
        pairs = []
        for key,g in self.games.items():
            pred = self.slots[f'{key}@{stage}']
            result = self.results.get(key)
            if not result or pred['kind']=='miss' or result['data']['score'] is None:
                continue
            h,a = result['data']['score']
            pairs.append(Pair(key,pred['time'][0],g['kick'],result['time'][0],
                              pred['data']['baseline'],pred['data']['challenger'],1+(a>h)-(h>a)))
        return pairs,end
