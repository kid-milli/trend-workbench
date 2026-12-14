
from collections import defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
import json, sqlite3, time, urllib.request, urllib.error
from hype_top100 import ADDR, COINS, dec
from aoying_positions import NoRedirect

WINDOW=300_000
URL='https://api.hyperliquid.xyz/info'

def fetch(addr,start,end):
    if not ADDR.fullmatch(addr):raise ValueError('address')
    body=dict(type='userFillsByTime',user=addr,startTime=start,endTime=end-1,aggregateByTime=False)
    req=urllib.request.Request(URL,json.dumps(body).encode(),{'Content-Type':'application/json'})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=7) as r: raw=r.read(2_000_001)
    if len(raw)>2_000_000:raise ValueError('oversize')
    rows=json.loads(raw)
    if not isinstance(rows,list) or len(rows)>=500:raise ValueError('incomplete fills window')
    return rows

def position_change(rows,coin,start,end,expected):
    trades={}
    for r in rows:
        if r.get('coin')!=coin:continue
        ms,tid=r['time'],r['tid']
        if type(ms) is not int or type(tid) is not int or not start<=ms<end:raise ValueError('clock')
        px,qty,before=dec(r['px']),dec(r['sz']),dec(r['startPosition'])
        if qty<=0 or px<=0 or r['side'] not in ('A','B'):raise ValueError('fill')
        after=before+(qty if r['side']=='B' else -qty)
        key=(ms,tid)
        if key in trades and trades[key]!=(before,after,px):raise ValueError('conflicting duplicate')
        trades[key]=(before,after,px)
    if not trades or not expected.issubset(trades):raise ValueError('missing matched fill')
    # Preserve returned order for same-millisecond fills, and require an exact chain.
    ordered=sorted(trades.items(),key=lambda x:x[0][0])
    for (_,a),(_,b) in zip(ordered,ordered[1:]):
        if a[1]!=b[0]:raise ValueError('broken position chain')
    first=ordered[0][1][0]
    last_key,(_,last,price)=ordered[-1]
    return first,last,last_key[0],price,len(ordered)

def classify(a,b):
    if a==b:return None
    long='\u591a';short='\u7a7a'
    if not a:return '\u65b0\u5f00'+(long if b>0 else short)
    if not b:return '\u6e05'+(long if a>0 else short)
    if (a>0)!=(b>0):return '\u53cd\u624b'+(long if b>0 else short)
    return ('\u52a0' if abs(b)>abs(a) else '\u51cf')+(long if b>0 else short)

def write(db,start,coin,addr,rank,name,record):
    a,b,ms,px,n=record
    with closing(sqlite3.connect(db,timeout=3)) as c,c:
        c.execute('CREATE TABLE IF NOT EXISTS moves (bucket INTEGER,coin TEXT,addr TEXT,rank INTEGER,name TEXT,a TEXT,b TEXT,ms INTEGER,px TEXT,n INTEGER,PRIMARY KEY(bucket,coin,addr)) WITHOUT ROWID')
        c.execute('INSERT OR REPLACE INTO moves VALUES (?,?,?,?,?,?,?,?,?,?)',(start,coin,addr,rank,name,str(a),str(b),ms,str(px),n))

def render_positions(db,coin,start,end,minutes):
    if not db.exists():return []
    step=minutes*60;anchor=316800 if minutes==10080 else -28800
    groups=defaultdict(dict)
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
        r=c.execute('SELECT addr,rank,name,a,b,ms,px,n,bucket FROM moves WHERE coin=? AND ms>=? AND ms<? ORDER BY ms,addr',(coin,start*1000,end*1000))
        for addr,rank,name,a,b,ms,px,n,segment in r:
            a,b,px=Decimal(a),Decimal(b),Decimal(px)
            label=classify(a,b)
            if not label:continue
            group=(ms//1000-anchor)//step*step+anchor
            g=groups[group]
            p=g.setdefault(addr,dict(wallet=addr,rank=rank,name=name,moves=[],sides=[]))
            side='\u4e70\u5165' if b>a else '\u5356\u51fa'
            p['sides'].append(dict(side=side))
            f=lambda d:format(d.normalize(),'f') if d else '0'
            p['moves'].append(dict(action=label,before=f(a),after=f(b),qty=f(abs(b-a)),notional=format(abs(b-a)*px,'.2f'),price=f(px),ms=ms,n=n,segment=segment))
    out=[]
    for t,people in sorted(groups.items(),reverse=True):
        people=sorted(people.values(),key=lambda p: -sum(Decimal(m['notional']) for m in p['moves']))
        n=sum(m['n'] for p in people for m in p['moves'])
        out.append(dict(id=f'hype-pos-{coin}-{minutes}-{t}',kind='trader',venue='hyperliquid',time=t,
            source='Hyperliquid \u00b7 Top 100',category='\u5df2\u6838\u5b9e\u4ed3\u4f4d\u53d8\u5316',
            title=f'Hype \u00b7 {len(people)} \u4e2a\u5730\u5740\u4ed3\u4f4d\u53d8\u5316',
            fill_count=n,trader_count=len(people),traders=people,
            text='\u4ec5\u663e\u793a\u5df2\u6536\u76d8\u7684 5 \u5206\u949f\u4ed3\u4f4d\u53d8\u5316\u3002\u91d1\u989d\u662f\u4ed3\u4f4d\u51c0\u53d8\u5316\u4e58\u4ee5\u8be5\u6bb5\u6700\u540e\u6210\u4ea4\u4ef7\uff0c\u4e0d\u662f\u4fdd\u8bc1\u91d1\u6216\u9010\u7b14\u6210\u4ea4\u603b\u989d\u3002'))
    return out

class PositionAudit:
    def __init__(self,raw,db):
        self.raw,self.db=raw,db
        self.status={}
    def once(self,start,loader=fetch,pace=True):
        end=start+WINDOW
        if not self.raw.exists():return 0,0,0
        with closing(sqlite3.connect(self.raw.resolve().as_uri()+'?mode=ro',uri=True,timeout=4)) as c:
            base=c.execute('SELECT addr,coin,rank,name,ms,tid FROM hits WHERE ms>=? AND ms<? ORDER BY ms',(start,end)).fetchall()
        people=defaultdict(dict)
        for addr,coin,rank,name,ms,tid in base:
            r=people[addr].setdefault(coin,[rank,name,set()])
            r[2].add((ms,tid))
        checked=missing=changed=0
        for addr,coins in people.items():
            try: rows=loader(addr,start,end)
            except urllib.error.HTTPError as e:
                code=e.code;e.close()
                if code in (401,403,429,451):
                    self.status={'last_bucket':start//1000,'verified':checked,'changed':changed,'missing':sum(len(v) for v in people.values())-checked,'paused_http':code}
                    return checked,changed,self.status['missing']
                missing+=len(coins);continue
            except (OSError,ValueError):missing+=len(coins);continue
            finally:
                if pace:time.sleep(.8)
            for coin,(rank,name,expected) in coins.items():
                try:
                    r=position_change(rows,coin,start,end,expected)
                    write(self.db,start,coin,addr,rank,name,r)
                    checked+=1
                    changed+=r[0]!=r[1]
                except (OSError,ValueError,TypeError,KeyError,InvalidOperation,sqlite3.Error):missing+=1
        self.status={'last_bucket':start//1000,'verified':checked,'changed':changed,'missing':missing}
        return checked,changed,missing
    def run(self):
        last=None
        while True:
            due=(int(time.time()*1000)-25_000)//WINDOW*WINDOW-WINDOW
            if due!=last:
                try:self.once(due)
                except (sqlite3.Error,OSError):self.status={'error':'storage'}
                last=due
            time.sleep(5)
