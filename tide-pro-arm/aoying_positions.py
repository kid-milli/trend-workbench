"""Read only the public Ao Ying Binance position snapshot, never messages/history."""
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
import hashlib
import http.client
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request

HOST = 'qwer22.com'
PAGE = 'https://qwer22.com/ao-ying#positions'
ROUTE = '/api/ao-ying/messages?limit=1&offset=0&positionLimit=1&positionOffset=0&muteLimit=1&muteOffset=0'
MAX_BYTES = 256_000
COINS = {'BTCUSDT':'BTC', 'ETHUSDT':'ETH'}
ACTIONS = {'open':'新仓', 'add':'增仓', 'reduce':'减仓', 'close':'仓位归零', 'flip':'方向反转'}
INTERVAL, MAX_AGE, MAX_GAP = 60, 180, 180

class SourceError(Exception):
    def __init__(self, status, retry=0):
        self.status, self.retry = status, retry

def retry_after(value, now):
    try:
        return max(0, int(value.strip()))
    except (ValueError, AttributeError):
        try: return max(0, int(parsedate_to_datetime(value).timestamp()-now)+1)
        except (TypeError, ValueError, OverflowError, AttributeError): return 0

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def download():
    request=urllib.request.Request('https://'+HOST+ROUTE,
        headers={'Accept':'application/json','User-Agent':'Tide read-only position monitor/1.0'})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request,timeout=8) as r:
            if r.status != 200: raise SourceError(r.status)
            if r.headers.get_content_type()!='application/json': raise ValueError('content type')
            raw=r.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES: raise ValueError('oversize')
            return raw
    except urllib.error.HTTPError as e:
        with e:
            raise SourceError(e.code,retry_after(e.headers.get('Retry-After'),time.time())) from None

def decode(raw, now):
    a=json.loads(raw)['binanceAccount']
    if (not isinstance(a,dict) or a.get('source')!='aoying-binance' or a.get('version')!=1
        or a.get('portfolioId')!='5075281354358777856' or a.get('currency')!='USDT'
        or a.get('nativePositionsComplete') is not True):
        raise ValueError('not a complete public snapshot')
    stamp=a['positionsObservedAt']
    if not isinstance(stamp,str) or not stamp.endswith('Z'): raise ValueError('timestamp')
    upstream=int(datetime.fromisoformat(stamp[:-1]+'+00:00').timestamp()*1000)
    if not -10000<=1000*now-upstream<=MAX_AGE*1000: raise ValueError('stale snapshot')
    ps=a['positions']
    if not isinstance(ps,list) or len(ps)>300: raise ValueError('positions')
    out={}
    for p in ps:
        if not isinstance(p,dict) or not isinstance(p.get('symbol'),str) or not p['symbol']:
            raise ValueError('invalid position row')
        y=COINS.get(p['symbol'])
        if not y: continue
        s,q=p.get('side'),p.get('quantity')
        if s not in ('LONG','SHORT') or not isinstance(q,str) or not re.fullmatch(r'\d{1,14}(?:\.\d{1,16})?',q) or y in out:
            raise ValueError('ambiguous position')
        out[y] = Decimal(q) * (-1 if s=='SHORT' else 1)
    return upstream, {s:str(out.get(s,Decimal(0)).normalize()) for s in COINS.values()}

def change(before,after):
    if before==after:return None
    if not before:return 'open'
    if not after:return 'close'
    if (before>0)!=(after>0): return 'flip'
    return 'add' if abs(after)>abs(before) else 'reduce'

def record(db, upstream, now, positions, reset=False):
    with closing(sqlite3.connect(db,timeout=4)) as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('CREATE TABLE IF NOT EXISTS baseline (slot INTEGER PRIMARY KEY, upstream INTEGER, seen INTEGER, positions TEXT);'
                        'CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, symbol TEXT, seen INTEGER, upstream INTEGER, action TEXT, before TEXT, after TEXT);'
                        'CREATE INDEX IF NOT EXISTS events_clock ON events(symbol,seen);')
        c.execute('BEGIN IMMEDIATE')
        old=c.execute('SELECT upstream,seen,positions FROM baseline WHERE slot=1').fetchone()
        if old and (upstream<=old[0] or now<old[1]):
            c.rollback();return 'unchanged_snapshot'
        if old and not reset and now-old[1]<=MAX_GAP and upstream-old[0]<=MAX_GAP*1000:
            before=json.loads(old[2])
            for s,val in positions.items():
                a=change(Decimal(before[s]),Decimal(val))
                if a:
                    key=hashlib.sha256(f'aoying-binance|{upstream}|{s}'.encode()).hexdigest()[:28]
                    c.execute('INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?)',
                              ('aoying-'+key,s,now,upstream,a,before[s],val))
        c.execute('INSERT OR REPLACE INTO baseline VALUES (1,?,?,?)',(upstream,now,json.dumps(positions)))
        c.commit()
    return 'ok'

def describe(n):
    x=Decimal(n)
    return '空仓' if not x else ('多 ' if x>0 else '空 ')+format(abs(x),'f')

def latest(db,symbol,start,end):
    if not db.exists():return []
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as c:
        rows=c.execute('SELECT id,seen,action,before,after FROM events WHERE symbol=? AND seen>=? AND seen<? ORDER BY seen DESC,id LIMIT 900',(symbol,start,end)).fetchall()
    return [dict(id=i,kind='trader',source='熬鹰 · 币安',category='仓位快照变化',time=t,observed_utc=t,available_utc=t,url=PAGE,
                 title=f'熬鹰 · {symbol} {ACTIONS[a]}：{describe(b)} → {describe(z)}',
                 text='仅由两次公开仓位快照对比得出，按首次观察时间标记；不是成交记录，实际成交时间与成交价未知。')
            for i,t,a,b,z in rows]

class Collector:
    def __init__(self,db,fetch=download):
        self.db,self.fetch=db,fetch
        self.status={'status':'等待首次完整快照'}
        self.reset=True

    def once(self):
        raw=self.fetch()
        now=int(time.time())
        upstream,positions=decode(raw,now)
        result=record(self.db,upstream,now,positions,reset=self.reset)
        if result=='ok':self.reset=False
        by_symbol={}
        for row in json.loads(raw)['binanceAccount']['positions']:
            coin=COINS.get(row['symbol'])
            if coin and Decimal(positions[coin]) != 0:
                def positive(v):
                    try:
                        d=Decimal(str(v))
                        return d if d.is_finite() and d>0 and -10<=d.adjusted()<=12 and len(d.as_tuple().digits)<=24 else None
                    except (ArithmeticError,ValueError):return None
                entry,mark,lev=(positive(row.get(k)) for k in ('entryPrice','markPrice','leverage'))
                qty=abs(Decimal(positions[coin]))
                by_symbol[coin]={'side':row['side'],'qty':format(qty,'f'),
                                 'entry':format(entry.normalize(),'f') if entry else None,
                                 'notional':format(qty*mark,'.2f') if mark else None,
                                 'leverage':format(lev.normalize(),'f') if lev else None}
        self.status={'status':'快照已核对','last':now,'upstream':upstream//1000,'positions':by_symbol,'tracked':len(by_symbol)}
        return result

    def run(self):
        backoff=INTERVAL
        while True:
            try:
                self.once()
                backoff=INTERVAL
            except SourceError as e:
                self.reset=True
                self.status={**self.status,'status':f'来源 HTTP {e.status}'}
                if e.status in (401,403,404,451) or 300<=e.status<400:return
                backoff=max(min(backoff*2,1800),e.retry)
            except (OSError,http.client.HTTPException,ValueError,TypeError,KeyError,OverflowError,sqlite3.Error):
                self.reset=True
                self.status={**self.status,'status':'本轮无可用完整快照'}
                backoff=min(backoff*2,1800)
            time.sleep(backoff)
