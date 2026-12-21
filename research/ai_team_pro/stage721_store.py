"""Single writer event log and an independently located SQLite receipt book."""
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone
import json
import sqlite3
import time

from stage71 import pinned, utc, require, HERE
from stage72_forward import digest, encode, genesis

SPEC = pinned('stage721_protocol.json','c8fd0dbea5693e0b7152551174be1575ca5ec9f3d985d2cb92c4aa67c66cbd20')


def system_time():
    # CLOCK_BOOTTIME survives process restarts and includes sleep on Linux.
    return (datetime.now(timezone.utc), time.clock_gettime_ns(time.CLOCK_BOOTTIME),
            Path('/proc/sys/kernel/random/boot_id').read_text().strip())


def check_time(old, new):
    wall, ticks, boot = new
    require(type(ticks) is int and ticks>=0 and type(boot) is str and boot,'clock')
    if old is not None:
        elapsed = (utc(wall)-utc(old[0])).total_seconds()
        require(old[2]==boot and ticks>=old[1] and elapsed>=0 and
                abs(elapsed-(ticks-old[1])/1e9)<=SPEC['clock_skew_seconds'],'clock_jump')


class Ledger:
    """Both files must exist on restart. No auto-repair, rotation or rewind."""
    def __init__(self, path, witness, clock=system_time, *, create=False, checkpoint=None):
        a,b = Path(path).resolve(),Path(witness).resolve()
        require(a.parent!=b.parent,'separate_receipt_directory')
        if create:
            require(not a.exists() and not b.exists(),'already_exists')
            for file in (a,b):
                file.parent.mkdir(parents=True,exist_ok=True)
                file.touch(exist_ok=False)
        require(a.is_file() and b.is_file() and not a.samefile(b),'missing_book')
        self.clock = clock
        self.start = digest([SPEC['version'],genesis(), *[
            digest((HERE/name).read_text(encoding='utf-8')) for name in
            ('stage721.py','stage721_store.py','stage721_stats.py','stage721_protocol.json')]])
        self.db = sqlite3.connect(a.as_uri()+'?mode=rw',uri=True,isolation_level=None)
        try:
            self.db.execute('ATTACH DATABASE ? AS proof',(b.as_uri()+'?mode=rw',))
            for schema,table in [('main','events'),('proof','receipts')]:
                require(self.db.execute(f'PRAGMA {schema}.journal_mode=DELETE').fetchone()[0]=='delete',
                        'atomic_journal')
                self.db.execute(f'PRAGMA {schema}.synchronous=FULL')
                if create:
                    col = ', body TEXT NOT NULL' if table=='events' else ''
                    self.db.execute(f'CREATE TABLE {schema}.{table} (seq INTEGER PRIMARY KEY, head TEXT UNIQUE NOT NULL{col})')
                    for op in ('UPDATE','DELETE','INSERT'):
                        condition = (f' WHEN EXISTS (SELECT 1 FROM {table} WHERE seq=NEW.seq OR head=NEW.head)'
                                     if op=='INSERT' else '')
                        self.db.execute(f"""CREATE TRIGGER {schema}.deny_{op} BEFORE {op} ON {table}
                            {condition} BEGIN SELECT RAISE(ABORT,'append only'); END""")
            self.db.execute('PRAGMA recursive_triggers=ON')
            with self._locked():
                self.rows = []
                self.seq,self.head,self.last,self.first = 0,self.start,None,None
                self._scan()
                if not create:
                    require(self.seq>0 and checkpoint==self.receipt,'checkpoint_mismatch')
                self.now()
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def _locked(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    @property
    def receipt(self):
        return (self.seq,self.head)

    def _scan(self, expected=None):
        head,last,first = self.start,None,None
        events = self.db.execute('SELECT seq,head,body FROM main.events ORDER BY seq')
        proofs = self.db.execute('SELECT seq,head FROM proof.receipts ORDER BY seq')
        rows = []
        require(self.db.execute('SELECT count(*) FROM main.events').fetchone() ==
                self.db.execute('SELECT count(*) FROM proof.receipts').fetchone(),'length_mismatch')
        for i,(event,proof) in enumerate(zip(events,proofs,strict=True),1):
            seq,stored,body = event
            require(seq==i and proof==(i,stored) and digest([head,i,body])==stored,'ledger_divergence')
            obj = json.loads(body)
            check_time(last,obj['time'])
            head,last = stored,obj['time']
            first = first or last
            check_time(first,last)
            rows.append(obj)
        require(expected is None or expected==(len(rows),head),'version_changed')
        self.rows,self.seq,self.head,self.last,self.first = rows,len(rows),head,last,first
        self.versions = self._versions()

    def _versions(self):
        return tuple(self.db.execute(f'PRAGMA {s}.data_version').fetchone()[0] for s in ('main','proof'))

    def verify(self):
        with self._locked():
            saved = self.receipt
            self._scan(saved)
            self.now()
        return saved

    def now(self):
        wall,ticks,boot = self.clock()
        stamp = (utc(wall).isoformat(),ticks,boot)
        check_time(self.last,stamp)
        check_time(self.first,stamp)
        return stamp

    def append(self, kind, key, data, *, deadline=None):
        with self._locked():
            require(self.versions==self._versions(),'parallel_or_external_write')
            stamp = self.now()
            if deadline is not None:
                require(utc(stamp[0])<=deadline,'deadline')
            body = encode(dict(kind=kind,key=key,data=data,time=stamp))
            seq = self.seq+1
            head = digest([self.head,seq,body])
            self.db.execute('INSERT INTO main.events VALUES (?,?,?)',(seq,head,body))
            self.db.execute('INSERT INTO proof.receipts VALUES (?,?)',(seq,head))
        self.seq,self.head,self.last = seq,head,stamp
        self.first = self.first or stamp
        self.rows.append(json.loads(body))
        return self.receipt

    def close(self):
        self.db.close()
