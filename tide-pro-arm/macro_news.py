"""Read-only US macro flashes, sourced exclusively from already-ingested EQN TradFi."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
from urllib.parse import urlsplit

US = re.compile(r'美国|全美|美(?:国)?(?:劳工部|联储|商务部)|(?:^|\s)美(?=\d{1,2}月|CPI|PCE|非农|初请)|\bU\.?S\.?A?\b|\bFOMC\b|\bFED\b', re.I)
FOREIGN = re.compile(r'日本|中国|澳大利亚|澳洲|韩国|英国|法国|德国|加拿大|欧元区|欧洲央行|新西兰|瑞士|印度|西班牙|意大利|巴西|香港|台湾|新加坡|俄罗斯|土耳其|墨西哥|荷兰')
METRIC = re.compile(
    r'(?P<cpi>(?:核心)?(?:CPI(?![A-Za-z])|(?:消费者(?:物价|价格)指数|居民消费价格指数)(?:\s*\(\s*CPI\s*\))?))'
    r'|(?P<pce>(?:核心)?(?:PCE(?![A-Za-z])|个人消费支出(?:物价|价格)指数))'
    r'|(?P<claims>初请(?:失业(?:救济金|金|救济)?)?(?:人数|人次)?|首次(?:申请|申领|领取)失业(?:救济金|金|救济)(?:人数|人次)?)'
    r'|(?P<unemployment>失业率)'
    r'|(?P<jobs>非农(?:部门)?(?:就业)?(?:人口|人数|岗位|数据)?)'
    r'|(?P<fed>(?:联邦基金(?:目标)?|基准|政策|目标)?利率(?:目标区间|区间|决议|决定)?|(?:加息|降息|维持利率不变|按兵不动))', re.I)
FED = re.compile(r'美联储|联邦公开市场委员会|联邦基金|\bFOMC\b|\bFED\b', re.I)
CORRECT = re.compile(r'更正|纠正|勘误|修正错误|撤回|澄清误报')
PREVIEW = re.compile(r'将于|即将|尚未公布|将公布|公布前|预告|前瞻|倒计时|预计(?:本|将|美)|市场押注|降息概率|加息概率|预测|预估|预期美国')
ANALYSIS = re.compile(r'点评|解读|评论|分析师|公布后|数据出炉后|报告发布后|受.{0,12}影响|交易员|经济学家')
MONTH = re.compile(r'(?:(20\d\d)年)?(1[0-2]|0?[1-9])月(?!\d+日)')
WEEK = re.compile(r'(?:截至|至)?(\d{1,2})月(\d{1,2})日(?:当?周|当周|止|结束)')
LABELS = {'unemployment':'失业率','jobs':'非农就业','claims':'初请失业金','fed':'联邦基金利率','cpi':'CPI','pce':'PCE'}
NUM = r'[+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
RATE = NUM + r'\s*%?(?:\s*[-–—~至]\s*' + NUM + r')?\s*%'
COUNT = NUM + r'\s*(?:万人(?:次)?|万|千人|人(?:次)?|[kK])'
META = re.compile(r'(?P<expected>(?:市场|一致|调查)?预期(?:值)?|预估(?:值)?|预计)|(?P<previous>前值|上次(?:公布)?值|上月值|上期值)|(?P<actual>公布值|实际(?:值)?|公布)')
OFFICIAL = re.compile(r'(?:官方公布时间|官方发布时间|官方公布于)\s*:?\s*(20\d\d-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d))')

def norm(text):
    return unicodedata.normalize('NFKC', text).strip()

def identify(text):
    text = norm(text)
    if not US.search(text) or FOREIGN.search(text) or re.search(r'小非农|\bADP\b|非农生产率|非农单位劳动力成本',text,re.I):
        return None
    kinds = {m.lastgroup for m in METRIC.finditer(text)}
    if 'fed' in kinds and (not FED.search(text) or not re.search(r'利率(?:决议|决定|目标|区间)|联邦基金利率|宣布.{0,12}(?:加息|降息|维持)|维持.{0,10}利率|按兵不动|美联储(?:决定|如期|意外)?(?:加息|降息)',text)):
        kinds.discard('fed')
    types = {'jobs' if k=='unemployment' else k for k in kinds}
    if len(types)>1:
        # Monetary policy commentary is context, not a second data release.
        types.discard('fed')
    return next(iter(types)) if len(types)==1 else None

def fields(text, kind):
    """Parse only nearby, explicitly scoped values. Never fill an unlabelled consensus."""
    text=norm(text)
    if kind=='fed' and not re.search(r'可能|预计|或将|预期美联储|概率|若|假如|有望|预期将|预测|将加息|将降息',text):
        action=re.search(r'美联储\s*(?:宣布|决定|如期|意外)?\s*(加息|降息)\s*(\d{1,3})\s*个?基点\s*至\s*(\d{1,2}(?:\.\d{1,3})?%?\s*[-–—~至]\s*\d{1,2}(?:\.\d{1,3})?%)(?![\d.])',text)
        if action:
            return [dict(label=action[1],actual=action[2]+'个基点',expected=None,previous=None),
                    dict(label='联邦基金利率',actual=re.sub(r'\s+','',action[3]),expected=None,previous=None)]
    hits=list(METRIC.finditer(text))
    out=[]
    for idx,m in enumerate(hits):
        k=m.lastgroup
        if ('jobs' if k=='unemployment' else k)!=kind:continue
        if k=='fed' and '利率' not in m[0]:continue
        section=text[m.end():hits[idx+1].start() if idx+1<len(hits) else None][:150]
        section=re.split(r'[。；;！!?？\n]',section,1)[0]
        label=LABELS[k]
        if k in ('cpi','pce'):
            if '核心' in m[0]:label='核心'+label
            basis=re.search(r'(?:同比|年率|环比|月率)',section[:16])
            if basis:label+=' '+basis[0]
            # A second basis cannot donate its consensus or previous value.
            if basis:section=section[:basis.end()]+re.split(r'同比|年率|环比|月率',section[basis.end():],1)[0]
        rx=RATE if k not in ('jobs','claims') else COUNT
        f={'label':label,'actual':None,'expected':None,'previous':None}
        pieces=list(META.finditer(section))
        current=section[:pieces[0].start()] if pieces else section
        stub=r'\s*(?:(?:价格指数|物价指数|指数|季调后|未季调|季调|年率|月率|环比|同比|初值|终值|录得|报|为|达|增长|上涨|增加|新增|升至|降至|维持在|保持在|维持|调整至|在|人数|人口|不变|目标|区间|为|:|,|\s){0,12})'
        match=re.match(stub+'('+rx+')',current)
        if match:f['actual']=re.sub(r'\s+','',match[1])
        for i,tag in enumerate(pieces):
            rest=section[tag.end():pieces[i+1].start() if i+1<len(pieces) else None]
            match=re.match(r'\s*(?:[:为是,]|录得|报|达|增加|新增|\s){0,8}('+rx+')',rest)
            if match and not f[tag.lastgroup]:f[tag.lastgroup]=re.sub(r'\s+','',match[1])
        if any(f[x] is not None for x in ('actual','expected','previous')) and f not in out:out.append(f)
    return out

def to_event(r, observed):
    if r.get('source')!='方程式新闻' or r.get('category')!='宏观快讯':return None
    url=urlsplit(r['url'])
    if url.scheme!='https' or url.netloc not in ('eqn.news','www.eqn.news'):return None
    title=r['title']; body=r.get('text') or title
    text=body if title in body else title+' '+body
    kind=identify(text)
    if not kind:return None
    n=norm(text)
    when=flash=r['time']
    basis='flash'
    correction=bool(CORRECT.search(n))
    stage='correction' if correction else 'preview' if PREVIEW.search(n) else 'analysis' if ANALYSIS.search(n) else 'release'
    stamp=OFFICIAL.search(n)
    if stamp and stage=='release':
        try:
            verified=int(datetime.fromisoformat(stamp[1].replace('Z','+00:00')).timestamp())
            if 0<=flash-verified<=3600:when=verified;basis='official'
        except (ValueError,OverflowError):pass
    f=fields(n,kind) if stage in ('release','correction') else []
    for field in f:field['available_utc']=max(flash,observed)
    return dict(id='macro:'+r['id'],time=when,flash_utc=flash,time_basis=basis,title=title,text=body,
                source=r['source'],url=r['url'],event_type=kind,observed_utc=observed,available_utc=max(flash,observed),
                fields=f,updates=[],correction=correction,stage=stage,category='美国宏观',lang='zh')

def period(e):
    text=norm(e['text'])
    match=(WEEK if e['event_type']=='claims' else MONTH).search(text)
    return tuple(int(x or 0) for x in match.groups()) if match else None

def related(a,b):
    if a['event_type']!=b['event_type']:return False
    if a['url']==b['url']:return True
    dt=abs(a['flash_utc']-b['flash_utc'])
    if dt>3600:return False
    if norm(a['text'])==norm(b['text']):return True
    if a['stage']!='release' or b['stage']=='preview':return False
    left,right=period(a),period(b)
    if left and right and left!=right:return False
    # Require the same explicit period for follow-ups, or simultaneous releases.
    return (left is not None and left==right) or dt<=90 or (b['correction'] and dt<=900)

def group(events):
    out=[]
    for e in sorted(events,key=lambda x:(x['flash_utc'],x['observed_utc'],x['id'])):
        base=next((p for p in reversed(out) if related(p,e)),None)
        if base is None:
            out.append(e)
            continue
        if any(norm(x['text'])==norm(e['text']) for x in [base,*base['updates']]):continue
        if base['url']==e['url'] and not e['correction']:e['stage']='revision'
        base['updates'].append({k:v for k,v in e.items() if k!='updates'})
        if e['stage']=='release':
            known={f['label'] for f in base['fields']}
            base['fields'].extend(f for f in e['fields'] if f['label'] not in known)
    return out

def latest(path,start,end):
    """No re-fetches: existing first-seen versions only, retaining correction times."""
    if not Path(path).exists():return []
    events=[]
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        for body,observed in db.execute("""SELECT body,observed FROM zh_versions
            WHERE event_time>=? AND event_time<? AND (id LIKE 'https://eqn.news/%' OR id LIKE 'https://www.eqn.news/%')
            ORDER BY event_time,observed,rowid""",(start-3600,end)):
            try:
                event=to_event(json.loads(body),observed)
                if event:events.append(event)
            except (ValueError,TypeError,KeyError,AttributeError):continue
    return [e for e in group(events) if start<=e['time']<end]
