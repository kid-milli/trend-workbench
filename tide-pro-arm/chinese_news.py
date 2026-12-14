"""Public Chinese headline collector for the local Tide Pro bridge only."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import macro_news
import http.client
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit
import xml.etree.ElementTree as ET

MAX_BODY=3_500_000
FEEDS={
    'eqn_main':('https://api.eqn.news/public/v1/news?channel=main&limit=50','eqn'),
    'eqn_tradfi':('https://api.eqn.news/public/v1/news?channel=tradfi&limit=50','eqn'),
    'panews':('https://www.panewslab.com/rss.xml?lang=zh&type=NEWS','rss'),
}
CJK=re.compile(r'[\u3400-\u9fff]')
MONEY=re.compile(r'(?:美联储|联邦储备|鲍威尔|FOMC|通胀|核心PCE|非农).{0,28}(?:利率|降息|加息|决议|环比|同比|失业|就业|预期|暂停|数据)|(?:美国.{0,8}(?:CPI|PCE|非农|失业率)|Fed rate decision)', re.I)
TOKENS={
    'BTC':re.compile(r'(?<![A-Za-z0-9])(?:BTC|Bitcoin)(?![A-Za-z0-9])|比特[币幣]',re.I),
    'ETH':re.compile(r'(?<![A-Za-z0-9])(?:ETH|Ethereum)(?![A-Za-z0-9])|以太[坊幣币]',re.I),
}
class TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts=[]
        self.hidden=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'): self.hidden+=1
        if tag in ('p','br','div'): self.parts.append(' ')
    def handle_endtag(self,tag):
        if tag in ('script','style') and self.hidden:self.hidden-=1
        if tag in ('p','div'):self.parts.append(' ')
    def handle_data(self,data):
        if not self.hidden:self.parts.append(data)
def plain(value,n=520):
    if not isinstance(value,str):return ''
    parser=TextParser()
    parser.feed(value[:20000])
    return re.sub(r'\s+',' ',unescape(''.join(parser.parts))).strip().lstrip('* ')[:n].strip()
def stamp(s):
    try:
        if not isinstance(s,str):return None
        try:d=datetime.fromisoformat(s.replace('Z','+00:00'))
        except ValueError:d=parsedate_to_datetime(s)
        if d is None or d.tzinfo is None:return None
        n=int(d.timestamp())
        return n if 946684800<=n<4102444800 else None
    except (ValueError,TypeError,OverflowError): return None
def https(url,allowed=None,clean=False):
    if not isinstance(url,str) or len(url)>2000 or '\\' in url or any(ord(ch)<33 or ord(ch)==127 for ch in url):
        return None
    try:
        p=urlsplit(url);h=p.hostname
        if p.scheme!='https' or not h or p.username is not None or p.port not in (None,443) or (allowed and h not in allowed):
            return None
        if clean:return urlunsplit(('https',h,p.path,'',''))
        return urlunsplit(p._replace(fragment=''))
    except ValueError:return None
def classify(title,body='',coins=()):
    assets={c for c in coins if c in TOKENS}
    # Related terms in the actual headline/body, not arbitrary ticker substrings.
    for tag,rx in TOKENS.items():
        if rx.search(title+' '+body[:300]):assets.add(tag)
    if MONEY.search(title):assets|=TOKENS.keys()
    return sorted(assets)
def eqn_items(raw, tradfi=False):
    j=json.loads(raw)
    if not isinstance(j,dict) or not isinstance(j.get('items'),list): raise ValueError('unexpected EQN payload')
    out=[]
    for x in j['items'][:50]:
        if not isinstance(x,dict):continue
        t=stamp(x.get('time'));url=https(x.get('url'),{'eqn.news','www.eqn.news'},True); zh=x.get('zh')
        title=plain(zh.splitlines()[0] if isinstance(zh,str) and zh.splitlines() else '',230)
        en=plain(x.get('en','').splitlines()[0] if isinstance(x.get('en'),str) and x['en'].splitlines() else '',320)
        coins=x.get('coins')
        coins=[q for q in coins if isinstance(q,str)] if isinstance(coins,list) else []
        assets=classify(title,en,coins)
        is_tradfi=tradfi or 'tradfi' in (x.get('channels') if isinstance(x.get('channels'),list) else []) or bool(url and urlsplit(url).path.startswith('/tradfi/'))
        body=plain(zh,3000) if is_tradfi else title
        macro=is_tradfi and macro_news.identify(body or title)
        if macro:assets=['BTC','ETH']
        if t and url and CJK.search(title) and assets:
            out.append(dict(id=url,time=t,title=title,source='方程式新闻',url=url,text=body if macro else title,
                original_title=en,source_url=https(x.get('source_url')),lang='zh',assets=assets,
                category='宏观快讯' if is_tradfi else '加密快讯'))
    return out
def panews_items(raw):
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('unsupported XML')
    root=ET.fromstring(raw);channel=root.find('channel')
    if root.tag!='rss' or channel is None:raise ValueError('unexpected PANews RSS')
    out=[]
    for x in channel.findall('item')[:100]:
        t=stamp(x.findtext('pubDate'))
        url=https(x.findtext('link'),{'www.panewslab.com','panewslab.com','www.panews.io','panews.io'},True)
        title=plain(x.findtext('title'),230);summary=plain(x.findtext('description'),430)
        assets=classify(title,summary)
        if t and url and CJK.search(title) and assets:
            out.append(dict(id=url,time=t,title=title,source='PANews',url=url,text=summary or title,
                original_title='',source_url=None,lang='zh',assets=assets,category='中文快讯'))
    return out
class FixedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None
def request_feed(url,etag):
    op=urllib.request.build_opener(FixedRedirect())
    h={'User-Agent':'TidePrivateDashboard/1.0','Accept':'application/json, application/rss+xml'}
    if etag:h['If-None-Match']=etag
    try:
        with op.open(urllib.request.Request(url,headers=h),timeout=11) as resp:
            b=resp.read(MAX_BODY+1)
            if len(b)>MAX_BODY:raise ValueError('public response exceeds limit')
            return b,resp.headers.get('ETag'),0
    except urllib.error.HTTPError as e:
        if e.code==304:return None,etag,0
        if e.code==429:
            retry=e.headers.get('Retry-After','120')
            try:return None,etag,min(1800,max(60,int(retry)))
            except ValueError:
                try:return None,etag,min(1800,max(60,int(parsedate_to_datetime(retry).timestamp()-time.time())))
                except (TypeError,ValueError,OverflowError):return None,etag,120
        raise
def db(path):
    c=sqlite3.connect(path,timeout=4)
    try:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('CREATE TABLE IF NOT EXISTS zh_versions (id TEXT, hash TEXT, event_time INTEGER, observed INTEGER, body TEXT, PRIMARY KEY(id,hash))')
        c.execute('CREATE INDEX IF NOT EXISTS zh_time ON zh_versions(event_time)')
        return c
    except Exception:
        c.close()
        raise
def store(path,rows,now):
    with closing(db(path)) as c,c:
        for row in rows:
            if row['time']>now+300:continue
            b=json.dumps(row,ensure_ascii=False,sort_keys=True,separators=(',',':'))
            h=hashlib.sha256(b.encode()).hexdigest()
            c.execute('INSERT OR IGNORE INTO zh_versions VALUES(?,?,?,?,?)',(row['id'],h,row['time'],now,b))
def norm_title(s):
    return re.sub(r'[\s“”‘’「」『』。！？、；!?;]+','',unicodedata.normalize('NFKC',s).casefold())
def consolidate(rows):
    groups={}
    out=[]
    for r in sorted(rows,key=lambda r:(r['time'],r['available_utc'],r['source'])):
        label=norm_title(r['title'])
        link=r.get('source_url')
        keys=([('url_title',link,label)] if link and label else [])+([('title',label)] if len(label)>=12 else [])
        match=next((groups[k] for k in keys if k in groups and abs(r['time']-groups[k]['time'])<=20*60),None)
        if match is None:
            match=r
            match['representations']=[{'source':r['source'],'url':r['url'],'time':r['time'],'available_utc':r['available_utc']}]
            out.append(match)
        else:
            if not any(x['url']==r['url'] for x in match['representations']):
                match['representations'].append({'source':r['source'],'url':r['url'],'time':r['time'],'available_utc':r['available_utc']})
        for k in keys:groups[k]=match
    return out
def latest(path,symbol,start,end):
    if not Path(path).exists():return []
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
        versions=c.execute('SELECT body,observed FROM zh_versions WHERE event_time>=? AND event_time<? ORDER BY observed DESC,rowid DESC LIMIT 5000',(start,end)).fetchall()
    rows=[];seen=set()
    for text,seen_at in versions:
        r=json.loads(text)
        if r['id'] in seen:continue
        seen.add(r['id'])
        if symbol not in r['assets']:continue
        if macro_news.to_event(r,seen_at):continue
        # Availability is when this local copy of this revision was first seen, not publisher time.
        r['available_utc']=max(r['time'],seen_at)
        r['observed_utc']=seen_at
        rows.append(r)
    return consolidate(rows)
class Collector:
    def __init__(self,path):
        self.path=path
        self.status={name:{'status':'pending'} for name in FEEDS}
        self.etag={}
        self.retry={}
    def step(self,name,request=request_feed,clock=time.time):
        now=int(clock())
        if now<self.retry.get(name,0):return
        url,kind=FEEDS[name]
        try:
            body,etag,retry=request(url,self.etag.get(name))
            if retry:
                self.retry[name]=now+retry
                self.status[name]={**self.status[name],'status':'backoff'}
                return
            if body is not None:
                rows=eqn_items(body, tradfi=name=='eqn_tradfi') if kind=='eqn' else panews_items(body)
                store(self.path,rows,int(clock()))
                self.etag[name]=etag
                self.status[name]={'status':'ok','last':int(clock()),'matched':len(rows),'latest_event':max((r['time'] for r in rows),default=None)}
            else:
                self.status[name]={**self.status[name],'status':'ok','last':int(clock())}
        except (OSError,http.client.HTTPException,ValueError,TypeError,ET.ParseError,sqlite3.Error,RecursionError):
            self.retry[name]=now+120
            self.status[name]={**self.status[name],'status':'stale' if self.status[name].get('last') else 'failed'}
    def run(self,interval=60):
        while True:
            start=time.monotonic()
            for name in FEEDS:self.step(name)
            time.sleep(max(1,interval-(time.monotonic()-start)))
