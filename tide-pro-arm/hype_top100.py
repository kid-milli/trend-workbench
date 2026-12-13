"""Read-only BTC/ETH public-trade feed for a daily all-time PnL Top 100 cohort."""
import asyncio
from contextlib import closing
from decimal import Decimal, InvalidOperation
import gzip
import json
import re
import sqlite3
import time
import urllib.request
from aoying_positions import NoRedirect

BOARD='https://stats-data.hyperliquid.xyz/Mainnet/leaderboard'
WS='wss://api.hyperliquid.xyz/ws'
COINS={'BTC','ETH'}
ADDR=re.compile(r'0x[0-9a-f]{40}\Z')
DAY=86400

def dec(v):
    d=Decimal(str(v))
    if not d.is_finite() or abs(d)>Decimal('1e18') or len(d.as_tuple().digits)>32 or d.as_tuple().exponent < -18: raise ValueError('decimal')
    return d

def ranks(payload):
    ranked={}
    for row in payload['leaderboardRows']:
        try:
            adr=row['ethAddress'].lower()
            if not ADDR.fullmatch(adr):continue
            pnl=dec(dict(row['windowPerformances'])['allTime']['pnl'])
            name=row.get('displayName')
            name=''.join(c for c in name if c.isprintable()).strip()[:36] if isinstance(name,str) else ''
            if adr not in ranked or ranked[adr][0]<pnl:ranked[adr]=(pnl,name)
        except (KeyError,ValueError,TypeError,AttributeError,InvalidOperation):continue
    return {a:(i,name or a[:6]+'…'+a[-4:]) for i,(a,(_,name)) in enumerate(sorted(ranked.items(),key=lambda item:(-item[1][0],item[0]))[:100],1)}

def download_board():
    req=urllib.request.Request(BOARD,headers={'Accept-Encoding':'gzip'})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=25) as r:
        source=gzip.GzipFile(fileobj=r) if r.headers.get('Content-Encoding')=='gzip' else r
        raw=source.read(64_000_001)
    if len(raw)>64_000_000:raise ValueError('leaderboard too large')
    out=ranks(json.loads(raw))
    if len(out)!=100:raise ValueError('incomplete leaderboard')
    return out

def matched(rows,cohort,active_since):
    out=[]
    for t in rows:
        try:
            coin,ms,tid=t['coin'],t['time'],t['tid']
            if coin not in COINS or type(ms) is not int or ms<active_since or ms>int(time.time()*1000)+60000 or type(tid) is not int or not 0<=tid<2**53:continue
            users=t['users']
            if not isinstance(users,list) or len(users)!=2:continue
            roles=[(v.lower(),s) for v,s in zip(users,('buy','sell'))]
            if any(not ADDR.fullmatch(a) for a,_ in roles) or not any(a in cohort for a,_ in roles):continue
            px,qty=dec(t['px']),dec(t['sz'])
            if px<=0 or qty<=0:continue
            for a,s in roles:
                if a not in cohort:continue
                rank,name=cohort[a]
                out.append((coin,ms,tid,a,s,rank,name,str(px),str(qty)))
        except (KeyError,TypeError,ValueError,AttributeError,InvalidOperation):continue
    return out

def record(db,rows):
    if not rows:return
    with closing(sqlite3.connect(db,timeout=4)) as c,c:
        c.execute('CREATE TABLE IF NOT EXISTS hits (coin TEXT,ms INTEGER,tid INTEGER,addr TEXT,side TEXT,rank INTEGER,name TEXT,price TEXT,qty TEXT,PRIMARY KEY(coin,ms,tid,addr,side)) WITHOUT ROWID')
        c.executemany('INSERT OR IGNORE INTO hits VALUES (?,?,?,?,?,?,?,?,?)',rows)

def latest(db,symbol,start,end,minutes):
    if not db.exists():return []
    step=minutes*60
    anchor=316800 if minutes==10080 else -28800
    groups={}
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as c:
        rows=c.execute('SELECT ms,tid,addr,side,rank,name,price,qty FROM hits WHERE coin=? AND ms>=? AND ms<? ORDER BY ms,tid,addr,side',(symbol,start*1000,end*1000))
        for ms,tid,addr,side,rank,name,price,qty in rows:
            bucket=(ms//1000-anchor)//step*step+anchor
            g=groups.setdefault(bucket,{'first':ms,'people':{},'trades':set()})
            g['trades'].add((ms,tid))
            p=g['people'].setdefault(addr,{'rank':rank,'name':name,'buy':[0,Decimal(0),Decimal(0)],'sell':[0,Decimal(0),Decimal(0)]})
            m=p[side];m[0]+=1;m[1]+=Decimal(price)*Decimal(qty);m[2]+=Decimal(qty)
    out=[]
    for t,g in sorted(groups.items(),reverse=True):
        people=sorted(g['people'].values(),key=lambda p:p['rank'])
        p_rows=[]
        for p in people:
            sides=[]
            for side in ('buy','sell'):
                n,amount,qty=p[side]
                if n:sides.append(dict(side='买入' if side=='buy' else '卖出',count=n,notional=format(amount,'.2f'),vwap=format(amount/qty,'.2f')))
            p_rows.append(dict(rank=p['rank'],name=p['name'],sides=sides))
        out.append(dict(id=f'hype100-{symbol}-{minutes}-{t}',kind='trader',venue='hyperliquid',time=g['first']//1000,source='Hyperliquid · Top 100',category='公开成交',title=f'Hype Top 100 · {len(people)} 人成交',text='买卖方向来自公开逐笔流，不推断开平仓或杠杆。两位榜内交易员互相成交只计为一笔，双方分别列出。',fill_count=len(g['trades']),trader_count=len(people),traders=p_rows))
    return out

class Collector:
    def __init__(self,db):
        self.db=db
        self.status={'status':'等待排行榜'}
        self.cohort={}
        self.since=0
        self.cache=db.with_name('hype-top100-ranking.json')
        try:
            cached=json.loads(self.cache.read_text(encoding='utf8'))
            stamp=int(cached['at'])
            rows=cached['ranks']
            if 0<=int(time.time())-stamp<2*DAY and len(rows)==100 and set(k for k,v in rows.items() if ADDR.fullmatch(k) and isinstance(v,list) and len(v)==2 and type(v[0]) is int and isinstance(v[1],str) and len(v[1])<=36)==rows.keys() and {v[0] for v in rows.values()}==set(range(1,101)):
                self.cohort=rows
                self.since=int(time.time()*1000)
                self.status={'status':'使用榜单缓存','cohort_size':100,'ranked_at':stamp,'leaderboard':'缓存'}
        except (OSError,ValueError,TypeError,KeyError):pass
    def run(self):
        try:asyncio.run(self.loop())
        except ImportError:self.status={'status':'缺少 WebSocket 依赖'}
    async def refresh(self):
        while True:
            try:
                self.cohort=await asyncio.to_thread(download_board)
                self.since=int(time.time()*1000)
                self.status={**self.status,'cohort_size':100,'ranked_at':self.since//1000}
                tmp=self.cache.with_suffix('.tmp')
                tmp.write_text(json.dumps({'at':self.since//1000,'ranks':self.cohort},ensure_ascii=False),encoding='utf8')
                tmp.replace(self.cache)
                self.status={**self.status,'leaderboard':'已更新'}
                await asyncio.sleep(DAY)
            except (OSError,ValueError,KeyError,TypeError):
                self.status={**self.status,'leaderboard':'榜单刷新失败'}
                await asyncio.sleep(1800)
    async def loop(self):
        from websockets.asyncio.client import connect
        board=asyncio.create_task(self.refresh())
        delay=2
        try:
            while True:
                if not self.cohort:
                    await asyncio.sleep(1);continue
                try:
                    async with connect(WS,open_timeout=10,max_size=2_000_000) as sock:
                        for coin in sorted(COINS):
                            await sock.send(json.dumps({'method':'subscribe','subscription':{'type':'trades','coin':coin}}))
                        self.status={**self.status,'status':'已连接 · 等待 BTC / ETH 成交'}
                        async for msg in sock:
                            j=json.loads(msg)
                            if j.get('channel')!='trades' or not isinstance(j.get('data'),list):continue
                            self.status={**self.status,'status':'实时接收 BTC / ETH 公开成交','last':int(time.time())}
                            delay=2
                            ranked_at=self.status.get('ranked_at',0)
                            if time.time()-ranked_at>=2*DAY:
                                self.status={**self.status,'status':'榜单超过 48 小时 · 暂停新标记'}
                                continue
                            hits=matched(j['data'],self.cohort,self.since)
                            if hits:await asyncio.to_thread(record,self.db,hits)
                except (OSError,ValueError,sqlite3.Error,TimeoutError):
                    pass
                except Exception as e:
                    from websockets.exceptions import WebSocketException
                    if not isinstance(e,WebSocketException):raise
                self.status={**self.status,'status':'连接断开 · 缺口未补录'}
                await asyncio.sleep(delay);delay=min(delay*2,90)
        finally:
            board.cancel()
