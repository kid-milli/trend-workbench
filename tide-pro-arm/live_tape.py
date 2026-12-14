"""Bounded headline tape for Tide. Separate from symbol-specific news and OHLC."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
import ctypes
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
import hashlib
from html import unescape
import http.client
import json
import re
import sqlite3
from threading import Lock
import time
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit
import xml.etree.ElementTree as ET

FEEDS={
 'wsc':('华尔街见闻','world','https://dedicated.wallstreetcn.com/rss.xml'),
 'sina':('新浪财经 · 股市','cn','https://rss.sina.com.cn/finance/stock/jsy.xml'),
 'rthk':('香港电台 · 财经','world','https://rthk9.rthk.hk/rthk/news/rss/c_expressnews_cfinance.xml'),
 'hkex':('港交所','hk','https://www.hkex.com.hk/Services/RSS-Feeds/News-Releases?sc_lang=zh-hk'),
 'cnbc':('CNBC · 市场','us','https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839135'),
 'panews':('PANews','crypto','https://www.panewslab.com/rss.xml?lang=zh&type=NEWS'),
 'openai':('OpenAI','ai','https://openai.com/news/rss.xml'),
 'deepmind':('Google DeepMind','ai','https://deepmind.google/blog/rss.xml'),
 'fed':('美联储','macro','https://www.federalreserve.gov/feeds/press_all.xml'),
}
MARKETS=('crypto','cn','us','hk','ai','macro','world')
TAG={
 'ai':re.compile(r'(?<![A-Za-z])AI(?![A-Za-z])|人工智能|人工智慧|大模型|[语語]言模型|生成式|算力|智算|推理模型|模型[权權]重|AI[ ]?芯片|OpenAI|ChatGPT|DeepMind|DeepSeek|Anthropic|(?<![A-Za-z])Claude(?![A-Za-z])|Gemini|GPT[-–]\d|Hugging Face|月之暗面|智谱|智譜|英伟达|輝達|NVIDIA',re.I),
 'crypto':re.compile(r'比特币|比特幣|以太坊|加密货币|加密貨幣|稳定币|穩定幣|幣安|币安|Solana|Hyperliquid|\bBTC\b|\bETH\b',re.I),
 'cn':re.compile(r'A股|沪深|滬深|上证|上證|深证|深證|北交所|上交所|深交所|创业板|創業板|科创板|科創板|北向资金|中证|中證',re.I),
 'us':re.compile(r'美股|纳斯达克|納斯達克|标普|標普|道指|纽交所|紐交所|英伟达|輝達|Nvidia|Nasdaq|S&P\s?500|Wall Street|法拉第未来',re.I),
 'hk':re.compile(r'港股|港交所|恒生|恆生|恒指|恆指|南向资金|南向資金|香港上市|Hong Kong stocks|Hang Seng|恒生科技',re.I),
 'macro':re.compile(r'央行|美联储|聯儲|联储|非农|非農|通胀|通脹|FOMC|CPI|PPI|PCE|利率决议|利率決議|降息|加息|失业率|失業率|国债收益率|國債收益率|Federal Reserve',re.I),
}
CJK=re.compile(r'[\u3400-\u9fff]')
MAX=3_500_000
KEEP=3*86400
class FixedRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self, req, fp, code, message, headers, newurl):
  a,b=urlsplit(req.full_url),urlsplit(newurl)
  if b.scheme=='https' and b.hostname==a.hostname and not b.username and b.port in (None,443):
   return super().redirect_request(req,fp,code,message,headers,newurl)
  return None


# Use the system ICU converter; display only, leaving stored text and URLs intact.
def _simplifier():
 lib=ctypes.CDLL('libicui18n.so.74')
 def bind(name, result, *args):
  f=getattr(lib,name+'_74');f.restype=result;f.argtypes=args;return f
 I=ctypes.c_int32
 P=ctypes.POINTER(I)
 U=ctypes.c_uint16
 UP=ctypes.POINTER(U)
 op=bind('utrans_openU',ctypes.c_void_p,UP,I,I,UP,I,ctypes.c_void_p,P)
 go=bind('utrans_transUChars',None,ctypes.c_void_p,UP,P,I,I,P,P)
 name='Traditional-Simplified'
 err=I(0)
 handle=op((U*len(name))(*map(ord,name)),len(name),0,None,0,None,ctypes.byref(err))
 if err.value>0 or not handle:raise RuntimeError('ICU converter unavailable')
 lock=Lock()
 def convert(value):
  raw=value.encode('utf-16-le');n=len(raw)//2;cap=n*4+32
  buf=(U*cap)()
  ctypes.memmove(buf,raw,len(raw))
  length,end,err=I(n),I(n),I(0)
  with lock:go(handle,buf,ctypes.byref(length),cap,0,ctypes.byref(end),ctypes.byref(err))
  if err.value>0 or not 0<=length.value<=cap:return value
  return ctypes.string_at(buf,length.value*2).decode('utf-16-le')
 return convert

try:_to_simplified=_simplifier()
except (OSError,AttributeError,RuntimeError):_to_simplified=lambda value:value

@lru_cache(maxsize=2048)
def simplified(value):
 if not CJK.search(value):return value
 try:return _to_simplified(value)
 except UnicodeError:return value

def display_text(row):
 return {key:simplified(value) if key in ('title','source','summary','description') and isinstance(value,str) else value for key,value in row.items()}

def title_text(s):
 return re.sub(r'\s+',' ',unescape(re.sub(r'<[^>]{0,300}>','',s or ''))).strip()[:260]

def secure_url(s):
 try:
  if not isinstance(s,str) or len(s)>1600 or '\\' in s or any(ord(c)<33 or ord(c)==127 for c in s):return None
  u=urlsplit(s)
  if u.scheme!='https' or not u.hostname or u.username is not None or u.port not in (None,443):return None
  return urlunsplit(u._replace(fragment=''))
 except ValueError:return None

def get_time(s):
 if not s:return None
 try:d=parsedate_to_datetime(s)
 except (ValueError,TypeError,OverflowError):
  try:d=datetime.fromisoformat(s.replace('Z','+00:00'))
  except (ValueError,TypeError):return None
 if d is None or d.tzinfo is None:return None
 try:return int(d.timestamp())
 except (ValueError,OverflowError,OSError):return None

def groups(title,default):
 tags=[k for k,v in TAG.items() if v.search(title)]
 if default!='world' and default not in tags:tags.insert(0,default)
 return tags or ['world']

def headline(src,default,t,title,url,observed):
 title=title_text(title);url=secure_url(url)
 if not title or not url or type(t) is not int or t>observed+120 or t<observed-KEEP:return None
 ident=hashlib.sha256((url+'\n'+title).encode()).hexdigest()[:24]
 shown=simplified(title)
 return dict(id=ident,time=t,title=shown,source=simplified(src),url=url,markets=list(dict.fromkeys(groups(shown,default)+[v for v in groups(title,default) if v!="world"])),lang='zh' if CJK.search(title) else 'en')

def parse(raw, source, default, now):
 if len(raw)>MAX or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('unsupported XML')
 root=ET.fromstring(raw)
 if root.tag.split('}')[-1] not in ('rss','feed','RDF'):raise ValueError('not a feed')
 out=[]
 def name(n):return n.tag.split('}')[-1]
 for x in [e for e in root.iter() if name(e) in ('item','entry')][:140]:
  fields={name(e):e for e in x}
  def field(*keys):
   return next((fields[k].text for k in keys if k in fields and fields[k].text),None)
  link=field('link')
  if not link and 'link' in fields:link=fields['link'].get('href')
  row=headline(source,default,get_time(field('pubDate','published','updated','date')),field('title'),link,now)
  if row:out.append(row)
 return out

def read_feed(url, etag, modified):
 h={'User-Agent':'TideDashboard/1.1 (private headlines reader)','Accept':'application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9'}
 if etag:h['If-None-Match']=etag
 if modified:h['If-Modified-Since']=modified
 try:
  opener=urllib.request.build_opener(FixedRedirect())
  with opener.open(urllib.request.Request(url,headers=h),timeout=7) as f:
   body=f.read(MAX+1)
   if len(body)>MAX:raise ValueError('oversize')
   return body,f.headers.get('ETag'),f.headers.get('Last-Modified')
 except urllib.error.HTTPError as e:
  with e:
   if e.code==304:return None,etag,modified
  raise

def norm(s):
 return re.sub(r'[\s“”‘’「」『』。！？、；!?;]+','',unicodedata.normalize('NFKC',s).casefold())

def merge(rows, limit=14):
 picked=[];titles={};urls={};counts={}
 for item in sorted(rows,key=lambda x:(x['time'], x['lang']=='zh', x['source']),reverse=True):
  r={**item,'markets':list(item['markets'])}
  t=norm(r['title']); u=r['url']
  other=urls.get(u) or (titles.get(t) if len(t)>=9 else None)
  if other and abs(r['time']-other['time'])<=6*3600:
   for k in r['markets']:
    if k not in other['markets'] and counts.get(k,0)<limit:
     other['markets'].append(k);counts[k]=counts.get(k,0)+1
   continue
  r['markets']=[k for k in r['markets'] if counts.get(k,0)<limit]
  if not r['markets']:continue
  picked.append(r);titles[t]=r;urls[u]=r
  for k in r['markets']:counts[k]=counts.get(k,0)+1
 return picked[:100]

class Tape:
 def __init__(self):
  self.lock=Lock();self.cached={};self.status={};self.due={};self.errs={}
 def step(self,key,load=read_feed,clock=time.time):
  source,kind,url=FEEDS[key]; now=int(clock())
  with self.lock:
   if now<self.due.get(key,0):return
   prev,etag,modified=self.cached.get(key,([],None,None))
   self.due[key]=now+75
  try:
   raw,etag,modified=load(url,etag,modified)
   rows=prev if raw is None else parse(raw,source,kind,int(clock()))
   with self.lock:
    self.cached[key]=(rows,etag,modified)
    self.errs[key]=0
    self.status[key]=dict(source=source,state='ok' if rows else 'no_recent',checked=int(clock()),latest=max((r['time'] for r in rows),default=None))
  except (OSError,ValueError,ET.ParseError,http.client.HTTPException) as e:
   with self.lock:
    n=min(self.errs.get(key,0)+1,5);self.errs[key]=n
    retry=0
    if isinstance(e,urllib.error.HTTPError) and e.code==429:
     val=e.headers.get('Retry-After','')
     retry=min(3600,int(val)) if val.isdigit() and len(val)<8 else max(0,min(3600,(get_time(val) or now)-now))
    self.due[key]=now+max(75*2**n,retry)
    self.status[key]=dict(source=source,state='unavailable',checked=int(clock()),latest=max((r['time'] for r in prev),default=None))
 def run(self):
  with ThreadPoolExecutor(max_workers=3) as ex:
   while True:
    list(ex.map(self.step,FEEDS))
    time.sleep(12)
 def snapshot(self, now):
  with self.lock:
   return ([r for rows,e,m in self.cached.values() for r in rows if now-KEEP<=r['time']<=now],dict(self.status))

def stored_news(db,now):
 if not db.exists():return []
 with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as c:
  records=c.execute('SELECT body FROM zh_versions WHERE event_time>=? AND event_time<=? ORDER BY event_time DESC, observed DESC,rowid DESC LIMIT 900',(now-KEEP,now)).fetchall()
 rows=[];seen=set()
 for (raw,) in records:
  x=json.loads(raw);url=x.get('url')
  if not url or url in seen:continue
  seen.add(url)
  tradfi=x.get('category')=='宏观快讯'
  tags=groups(str(x.get('title','')),'world')
  k='world' if tradfi else 'crypto'
  if tradfi and 'macro' in tags:k='macro'
  r=headline(str(x.get('source') or '中文快讯')[:60],k,x.get('time'),x.get('title'),url,now)
  if r:rows.append(r)
 return rows

def public_positions(rows,coin,now):
 out=[]
 seen=set()
 def amount(v):
  try:
   x=Decimal(str(v))
   return x if x.is_finite() else Decimal(0)
  except (InvalidOperation,ValueError):return Decimal(0)
 for r in rows:
  if r.get('venue')=='hyperliquid':
   for trader in r.get('traders',[]):
    for m in trader.get('moves',[]):
     a,b,n=map(amount,(m.get('before'),m.get('after'),m.get('notional')))
     t=m.get('ms')
     if a==b or type(t) is not int or n<1 or (coin=='BTC' and max(abs(a),abs(b))<=20) or (coin=='ETH' and n<100_000):continue
     key=(coin,trader.get('wallet'),m.get('segment'),t,str(a),str(b))
     if key in seen:continue
     seen.add(key)
     out.append(dict(time=t//1000,asset=coin,source='Hype Top 100',rank=trader.get('rank'),_wallet=trader.get('wallet'),action=m.get('action'),
                  before=str(a),after=str(b),notional=float(n),type='position',price=m.get('price')))
  elif isinstance(r.get('fills'),list):
   n=amount((r.get('fill_summary') or {}).get('notional'))
   t=max((f['ms']//1000 for f in r['fills'] if type(f.get('ms')) is int),default=0)
   if n<25_000:continue
   out.append(dict(time=t,asset=coin,source='熬鹰 · 币安',action=r.get('title','').removeprefix('熬鹰 · '),notional=float(n),type='fills'))
 # One meaningful item per venue, asset and 5-minute slot. Never display turnover as a Hype position change.
 eligible=sorted((r for r in out if now-3600<=r['time']<=now),key=lambda r:r['notional'],reverse=True)
 grouped={}
 for r in eligible:grouped.setdefault((r['source'],r['asset'],r['time']//300),r)
 return sorted(grouped.values(),key=lambda r:r['time'],reverse=True)[:16]
