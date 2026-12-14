"""Bounded read-only lookup for the public positions shown in the tape."""
from decimal import Decimal, InvalidOperation
import json
import re
from threading import Lock
import time
import urllib.request
import urllib.error
from aoying_positions import NoRedirect

ADDR=re.compile(r'0x[0-9a-fA-F]{40}')
ASSETS=('BTC','ETH')
URL='https://api.hyperliquid.xyz/info'
FRESH=100

def decimal(v,positive=False):
    if not isinstance(v,(str,int)) or isinstance(v,bool) or len(str(v))>48:
        return None
    try:
        x=Decimal(v)
        return format(x,'f') if x.is_finite() and abs(x)<10**15 and (not x or abs(x)>=Decimal('1e-18')) and (not positive or x>0) else None
    except (InvalidOperation,ValueError):return None

def parse(data):
    rows=data['assetPositions']
    if not isinstance(rows,list) or len(rows)>1000:raise ValueError('invalid positions')
    out={}
    for row in rows:
        p=row['position'];asset=p.get('coin')
        if asset not in ASSETS:continue
        qty=decimal(p.get('szi'))
        if qty is None or asset in out:raise ValueError('invalid size')
        out[asset]=(qty,decimal(p.get('entryPx'),True))
    return out

def fetch(addr):
    if not ADDR.fullmatch(addr):raise ValueError('invalid address')
    req=urllib.request.Request(URL,json.dumps({'type':'clearinghouseState','user':addr}).encode(),{'Content-Type':'application/json'})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=5) as res:
        raw=res.read(500001)
    if len(raw)>500000:raise ValueError('response too large')
    return parse(json.loads(raw))

class CurrentPositions:
    def __init__(self):
        self.lock=Lock()
        self.watch=()
        self.cache={}
        self.tried={}
        self.blocked_until=0

    def annotate(self,rows,ao,now):
        active=list(dict.fromkeys(r.get('_wallet','').lower() for r in rows if isinstance(r.get('_wallet'),str) and ADDR.fullmatch(r['_wallet'])))[:12]
        with self.lock:
            self.watch=tuple(active)
            self.cache={k:v for k,v in self.cache.items() if now-v[0]<=FRESH}
            self.tried={k:v for k,v in self.tried.items() if now-v<=FRESH}
            snap=dict(self.cache)
        out=[]
        for r in rows:
            p=dict(r);addr=p.pop('_wallet','')
            asset=p.get('asset')
            if isinstance(addr,str) and addr.lower() in snap and asset in ASSETS:
                seen,positions=snap[addr.lower()]
                qty,entry=positions.get(asset,('0',None))
                p.update(current_qty=qty,current_entry=entry if Decimal(qty) else None,current_asof=seen,current_currency='USD')
            elif p.get('type')=='fills' and asset in ASSETS and ao.get('status')=='\u5feb\u7167\u5df2\u6838\u5bf9' and type(ao.get('upstream')) is int and -10<=now-ao['upstream']<=FRESH:
                a=ao.get('positions',{}).get(asset)
                if a is None:
                    p.update(current_qty='0',current_entry=None,current_asof=ao['upstream'],current_currency='USDT')
                elif a.get('side') in ('LONG','SHORT') and (qty:=decimal(a.get('qty'),True)):
                    p.update(current_qty=('-' if a['side']=='SHORT' else '')+qty,current_entry=decimal(a.get('entry'),True),current_asof=ao['upstream'],current_currency='USDT')
            out.append(p)
        return out

    def step(self, clock=time.time, loader=fetch):
        now=int(clock())
        if now<self.blocked_until:return
        with self.lock:
            candidates=[a for a in self.watch if now-self.tried.get(a,-10000)>=55]
            if not candidates:return
            addr=min(candidates,key=lambda a:self.tried.get(a,-10000))
            self.tried[addr]=now
        try:result=loader(addr)
        except urllib.error.HTTPError as err:
            if err.code in (403,429):self.blocked_until=now+120
            err.close();return
        except (OSError,ValueError,KeyError,TypeError,AttributeError):return
        with self.lock:self.cache[addr]=(int(clock()),result)

    def run(self):
        while True:
            self.step()
            time.sleep(4)
