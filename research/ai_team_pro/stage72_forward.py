"""Offline forward ledger. Custodian must retain each receipt outside the database."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from stage71 import HERE, PLAN, INSUFFICIENT, Pair, family, pinned, utc, require
from stage72 import dc, rates, identity, FIELDS, F
from quality import probability
from stage6_check import locked_plan

DC = pinned('stage72_dc.json','632f2bd07f76164d8d4e4a3095dec653c4e5e213b6f0717871ee6f9565ceba9f')
TABLES = ('fixtures','predictions','results')


def clock():
    return datetime.now(timezone.utc)


def encode(x):
    return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)


def digest(x):
    return sha256(encode(x).encode()).hexdigest()


def genesis():
    locked_plan()
    files = ('stage71.py','stage72.py','stage72_forward.py','stage72_dc.json',
             'stage72_protocol.json','stage72_rules.json','stage72_aliases.json','stage72_pairs.json')
    return digest([sha256((HERE/f).read_bytes().replace(b'\r\n',b'\n')).hexdigest() for f in files])


def create(path):
    # Exclusive creation prevents accidentally starting a new chain over old data.
    with Path(path).open('xb'):
        pass
    db = sqlite3.connect(path)
    try:
        with db:
            for table in TABLES:
                db.execute(f'''CREATE TABLE {table} (
                    seq INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL,
                    body TEXT NOT NULL, receipt TEXT UNIQUE NOT NULL)''')
                for op in ('UPDATE','DELETE'):
                    db.execute(f"""CREATE TRIGGER {table}_{op} BEFORE {op} ON {table}
                        BEGIN SELECT RAISE(ABORT,'append only'); END""")
                db.execute(f"""CREATE TRIGGER {table}_repeat BEFORE INSERT ON {table}
                    WHEN EXISTS(SELECT 1 FROM {table} WHERE key=NEW.key OR seq=NEW.seq)
                    BEGIN SELECT RAISE(ABORT,'duplicate'); END""")
    finally:
        db.close()
    return genesis()


def verify(db, expected):
    head = genesis()
    state = {t:{} for t in TABLES}
    rows = sorted((seq,t,k,raw,receipt) for t in TABLES for seq,k,raw,receipt
                  in db.execute(f'SELECT seq,key,body,receipt FROM {t}'))
    last = None
    for index,(seq,table,key,raw,receipt) in enumerate(rows,1):
        require(seq==index and digest([head,seq,table,key,raw])==receipt,'chain_changed')
        row = json.loads(raw)
        when = utc(row['written'])
        require(last is None or last<=when,'clock_rollback')
        require(key not in state[table],'duplicate')
        state[table][key] = row
        head,last = receipt,when
    require(head==expected,'stale_or_truncated')
    return state,last,len(rows)+1


@contextmanager
def session(path, expected):
    db = sqlite3.connect(Path(path).resolve(strict=True).as_uri()+'?mode=rw',uri=True)
    try:
        db.execute('PRAGMA synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        state,last,seq = verify(db,expected)
        require(last is None or clock()>=last,'clock_rollback')
        yield db,state,seq
        db.commit()
    finally:
        db.close()


def _append(db,head,seq,table,key,row,now):
    raw = encode(dict(row,written=now.isoformat()))
    receipt = digest([head,seq,table,key,raw])
    db.execute(f'INSERT INTO {table} VALUES (?,?,?,?)',(seq,key,raw,receipt))
    return receipt


def register(path,head,fid,kickoff,home,away):
    case,(kick,h,a) = identity(fid,kickoff,home,away)
    with session(path,head) as (db,state,seq):
        fixtures = state['fixtures']
        require(len(fixtures)<PLAN['fixtures'],'roster_full')
        require(case not in fixtures and all((utc(r['kick']),r['home'],r['away'])!=(kick,h,a)
                for r in fixtures.values()),'duplicate_fixture')
        now = clock()
        require(now<kick-timedelta(minutes=62),'registration_closed')
        return _append(db,head,seq,'fixtures',case,dict(kick=kick.isoformat(),home=h,away=a),now)


def record(path,head,stage,snapshot):
    """Consume one newly observed complete Football snapshot. No user-set write time."""
    require(type(stage) is int and stage in PLAN['checkpoints_minutes'],'stage')
    require(set(snapshot)=={'fixture','home','away','kickoff','model','observed','available',
                            'source','markets','evidence_sha256'},'snapshot_fields')
    require(snapshot['source']=='Football' and snapshot['model'] in ('V32','V33','V33.1')
            and set(snapshot['markets'])==FIELDS[F] and re.fullmatch('[a-f0-9]{64}',snapshot['evidence_sha256']),
            'unverified_source')
    require(snapshot['evidence_sha256']==digest({k:v for k,v in snapshot.items()
            if k!='evidence_sha256'}),'snapshot_hash')
    require(snapshot['fixture'].strip().lower().startswith('fd:'),'source_namespace')
    case,(kick,h,a) = identity(snapshot['fixture'],snapshot['kickoff'],snapshot['home'],snapshot['away'])
    observed,available = utc(snapshot['observed']),utc(snapshot['available'])
    with session(path,head) as (db,state,seq):
        fixture = state['fixtures'].get(case)
        require(fixture and (utc(fixture['kick']),fixture['home'],fixture['away'])==(kick,h,a),
                'fixture_mismatch')
        key = f'{case}@{stage}'
        require(key not in state['predictions'],'duplicate_prediction')
        end = kick-timedelta(minutes=stage)
        start = end-timedelta(seconds=PLAN['window_seconds_before_checkpoint'])
        m = {k:probability(v) for k,v in snapshot['markets'].items()}
        x,y,p = rates(m)
        q = dc(x,y,p,DC['rho'])
        now = clock()
        require(start<=observed<=available<=now<=end and
                (now-observed).total_seconds()<=PLAN['max_age_seconds'],'outside_window')
        row = dict(snapshot=snapshot,baseline=p,challenger=q,stage=stage,fixture=case)
        return _append(db,head,seq,'predictions',key,row,now)


def settle(path,head,fid,kickoff,home,away,score,known,evidence_sha256):
    """Only final regular-time results independently verified by the offline custodian."""
    case,(kick,h,a) = identity(fid,kickoff,home,away)
    require(type(score) is tuple and len(score)==2 and
            all(type(x) is int and 0<=x<=99 for x in score),'score')
    require(re.fullmatch('[a-f0-9]{64}',evidence_sha256),'result_evidence')
    with session(path,head) as (db,state,seq):
        fixture = state['fixtures'].get(case)
        require(fixture and (utc(fixture['kick']),fixture['home'],fixture['away'])==(kick,h,a),
                'fixture_mismatch')
        require(case not in state['results'],'duplicate_result')
        require(evidence_sha256==digest(dict(fixture=case,kickoff=kick.isoformat(),home=h,away=a,
                score=score,known=utc(known).isoformat(),status='FINISHED',duration='REGULAR')),
                'result_hash')
        now = clock()
        require(kick+timedelta(minutes=90)<=utc(known)<=now,'result_clock')
        return _append(db,head,seq,'results',case,
                       dict(score=score,known=utc(known).isoformat(),evidence=evidence_sha256),now)


def assess(path,head):
    with session(path,head) as (_,state,_seq):
        roster = state['fixtures']
        n = PLAN['fixtures']
        if len(roster)<n:
            return dict(status=INSUFFICIENT,registered=len(roster))
        end = max(utc(f['kick']) for f in roster.values())+timedelta(days=7)
        if clock()<end:
            return dict(status=INSUFFICIENT,reason='not_closed')
        reports = {}
        for stage in PLAN['checkpoints_minutes']:
            pairs = []
            for fid,f in sorted(roster.items(),key=lambda item:(utc(item[1]['kick']),item[0])):
                p = state['predictions'].get(f'{fid}@{stage}')
                r = state['results'].get(fid)
                if not p or not r or utc(r['written'])>end:
                    continue
                h,a = r['score']
                pairs.append(Pair(fid,p['written'],f['kick'],r['written'],p['baseline'],
                                  p['challenger'],1+(a>h)-(h>a)))
            result = family({'1X2':('1X2',n)},{'1X2':pairs},end)['1X2']
            if stage!=PLAN['primary_minutes'] and result['status']!=INSUFFICIENT:
                result['status']='DESCRIPTIVE'
            reports[stage]=result
        return reports
