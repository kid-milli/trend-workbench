"""Read-only public Binance lead-portfolio fills; no authenticated or order routes."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
import json, hashlib, sqlite3, time, urllib.request, urllib.error, sys
from contextlib import closing
from aoying_positions import NoRedirect, retry_after

URL='https://www.binance.com/bapi/futures/v1/friendly/future/copy-trade/lead-portfolio/trade-history'
PAGE='https://www.binance.com/zh-CN/copy-trading/lead-details/5075281354358777856'
COINS={'BTCUSDT':'BTC','ETHUSDT':'ETH'}
ACTIONS={('BUY','LONG'):'开／加多',('SELL','LONG'):'减／平多',('SELL','SHORT'):'开／加空',('BUY','SHORT'):'减／平空'}

def fetch(page):
    req=urllib.request.Request(URL,data=json.dumps({'portfolioId':'5075281354358777856','pageNumber':page,'pageSize':100}).encode(),headers={'Content-Type':'application/json','Accept':'application/json','clienttype':'web'})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=9) as r:
        raw=r.read(400001)
    if len(raw)>400000:raise ValueError('oversize')
    j=json.loads(raw)
    if j.get('code')!='000000':raise ValueError('unexpected Binance response')
    items=j['data']['list']
    if not isinstance(items,list) or len(items)>100:raise ValueError('invalid page')
    return items

def normalize(r):
    s=COINS.get(r['symbol'])
    if not s:return
    ts=r['time']; side=r['side']; pos=r['positionSide']
    if type(ts) is not int or not 1500000000000<=ts<=int(time.time()*1000)+60000:raise ValueError('invalid timestamp')
    if (side,pos) not in ACTIONS:raise ValueError('invalid side')
    def dec(value):
        d=Decimal(str(value))
        if not d.is_finite() or len(d.as_tuple().digits)>30 or not -20<=d.adjusted()<=20:raise ValueError('invalid amount')
        return format(d.normalize(),'f')
    p,q=dec(r['price']),dec(r['qty'])
    if Decimal(p)<=0 or Decimal(q)<=0:raise ValueError('invalid fill amount')
    identity=[s,ts,side,pos,p,q,dec(r['fee']),dec(r['realizedProfit']),r.get('activeBuy')]
    key=hashlib.sha256(json.dumps(identity,separators=(',',':')).encode()).hexdigest()
    return (key,s,ts,side,pos,p,q)

def record(db,rows):
    counts=Counter(x for r in rows if (x:=normalize(r)))
    with closing(sqlite3.connect(db,timeout=6)) as c,c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('CREATE TABLE IF NOT EXISTS fills (id TEXT PRIMARY KEY, symbol TEXT, ts INTEGER, side TEXT, pos TEXT, price TEXT, qty TEXT, n INTEGER)')
        c.execute('CREATE INDEX IF NOT EXISTS fills_clock ON fills(symbol,ts)')
        c.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET n=max(excluded.n,n)',[(*x,n) for x,n in counts.items()])
    return sum(counts.values())

def latest(db,symbol,start,end,minutes):
    if not db.exists():return []
    step=minutes*60
    shift=28800+(259200 if minutes==10080 else 0) if minutes>=1440 else 0
    groups=defaultdict(list)
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as c:
        rows=c.execute('SELECT ts,side,pos,price,qty,n FROM fills WHERE symbol=? AND ts>=? AND ts<? ORDER BY ts,side,pos,price,qty,id',(symbol,start*1000,end*1000)).fetchall()
    for ts,side,pos,p,q,n in rows:
        t=(ts//1000+shift)//step*step-shift
        groups[t].append(dict(ms=ts,action=ACTIONS[side,pos],price=p,qty=q,n=n))
    out=[]
    for t,items in sorted(groups.items(),reverse=True):
        total=sum(r['n'] for r in items)
        format_money=lambda d: format(d,'.2f')
        for r in items:
            r['notional']=format_money(Decimal(r['price'])*Decimal(r['qty']))
        qty=sum(Decimal(r['qty'])*r['n'] for r in items)
        dollars=sum(Decimal(r['price'])*Decimal(r['qty'])*r['n'] for r in items)
        summary=dict(notional=format_money(dollars),vwap=format_money(dollars/qty),leverage=None)

        actions=' / '.join(dict.fromkeys(r['action'] for r in items))
        out.append(dict(id=f'binance-{symbol}-{t}-{minutes}',kind='trader',time=items[0]['ms']//1000,title=f'熬鹰 · {actions} · {total} 笔',source='熬鹰 · 币安',category='历史成交',url=PAGE,text='按币安成交时间投影到 OKX K 线；减仓不等于确认平仓。网页历史可能不完整。',fills=items,fill_count=total,fill_summary=summary))
    return out

class Collector:
    def __init__(self,db,seed):
        self.db,self.seed=db,seed
        self.status={'status':'等待币安网页数据'}
    def run(self):
        try:
            if self.seed.is_file():
                n=record(self.db,json.loads(self.seed.read_text(encoding='utf8')))
                self.status={'status':'已载入币安历史样本','seed_fills':n}
        except (OSError,ValueError,KeyError,TypeError,InvalidOperation,sqlite3.Error):
            self.status={'status':'历史样本未载入'}
        delay=60
        while True:
            try:
                n=record(self.db,fetch(1))
                self.status={**self.status,'status':'币安网页已连接 · 最新页','#latest_btc_eth':n}
                delay=60
            except urllib.error.HTTPError as e:
                with e:
                    code=e.code
                    wait=retry_after(e.headers.get('Retry-After'),time.time())
                self.status={**self.status,'status':f'币安 HTTP {code} · 保留已存历史'}
                if code in (401,403,404,451) or 300<=code<400:return
                delay=max(wait,min(delay*2,1800))
            except (OSError,ValueError,KeyError,TypeError,InvalidOperation,sqlite3.Error):
                self.status={**self.status,'status':'币安本轮不可用 · 保留已存历史'}
                delay=min(delay*2,1800)
            time.sleep(delay)

def latest_day(db,symbol):
    if not db.exists():return None
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as c:
        ts=c.execute('SELECT max(ts) FROM fills WHERE symbol=?',(symbol,)).fetchone()[0]
    return time.strftime('%Y-%m-%d',time.gmtime(ts/1000+28800)) if ts is not None else None
