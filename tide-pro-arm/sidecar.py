"""Windows-only launcher and read-only loopback bridge for Tide Pro."""
from datetime import date
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread
import sqlite3
import chinese_news
import macro_news
import live_tape
from tape_current_positions import CurrentPositions
import aoying_positions
import binance_fills
import hype_top100
import hype_position_audit
import time
from urllib.parse import parse_qs, urlencode, urlsplit

HOST, PORT = "127.0.0.1", 8793
ROOT = Path(__file__).resolve().parent
PAGE = ROOT / "tide-pro-live.html"
MAX_BYTES = 8_000_000
APP = "tide-pro-live"
CN_DB=ROOT / "chinese-news.sqlite3"
cn=chinese_news.Collector(CN_DB)
tape=live_tape.Tape()
current_positions=CurrentPositions()
AO_DB=ROOT / "aoying-positions.sqlite3"
aoying=aoying_positions.Collector(AO_DB)
FILL_DB=ROOT / "binance-public-fills.sqlite3"
fills=binance_fills.Collector(FILL_DB,ROOT / "binance_history_seed.json")
HYPE_DB=ROOT / "hype-top100.sqlite3"
hype=hype_top100.Collector(HYPE_DB)
HYPE_AUDIT_DB=ROOT / "hype-position-audit.sqlite3"
hype_audit=hype_position_audit.PositionAudit(HYPE_DB,HYPE_AUDIT_DB)
PAGES = {"1", "5", "15", "60", "240", "1440", "10080"}
CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; font-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"

def query_route(target):
    if target.scheme or target.netloc or target.fragment or len(target.query) > 256:
        return None
    if target.path != "/api/snapshot":
        return None
    try:
        fields = parse_qs(target.query, keep_blank_values=True, strict_parsing=True, max_num_fields=3)
        if set(fields) - {"symbol", "minutes", "date"} or any(len(v) != 1 for v in fields.values()):
            return None
        symbol, interval = fields.get("symbol", [""])[0], fields.get("minutes", [""])[0]
        day = fields.get("date", [""])[0]
        if symbol not in {"BTC", "ETH"} or interval not in PAGES:
            return None
        if day:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
                return None
            date.fromisoformat(day)
        return "/api/snapshot?" + urlencode({"symbol":symbol,"minutes":interval,**({"date":day} if day else {})})
    except ValueError:
        return None

def upstream(route):
    conn = http.client.HTTPConnection(HOST, 8787, timeout=34)
    try:
        conn.request("GET", route, headers={"Host":HOST+":8787","Accept":"application/json","Connection":"close"})
        response = conn.getresponse()
        if response.status != 200 or "application/json" not in response.getheader("Content-Type",""):
            return None
        body = response.read(MAX_BYTES+1)
        return body if len(body) <= MAX_BYTES else None
    except (OSError,http.client.HTTPException):
        return None
    finally:
        conn.close()

def tape_payload():
    now=int(time.time())
    news,sources=tape.snapshot(now)
    try: news.extend(live_tape.stored_news(CN_DB,now))
    except (sqlite3.Error,OSError,ValueError,TypeError,AttributeError):pass
    try:macro=macro_news.latest(CN_DB,now-3*86400,now)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError):macro=[]
    positions=[]
    for coin in ('BTC','ETH'):
        for fn,db in ((binance_fills.latest,FILL_DB),(hype_position_audit.render_positions,HYPE_AUDIT_DB)):
            try:positions.extend(live_tape.public_positions(fn(db,coin,now-3600,now,5),coin,now))
            except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,ArithmeticError):pass
    positions.sort(key=lambda r:r['time'],reverse=True)
    return {"generated_at":now,"news":live_tape.merge(news),"macro":[live_tape.display_text(x) for x in sorted(macro,key=lambda x:x['time'],reverse=True)[:12]],"positions":current_positions.annotate(positions[:18],dict(aoying.status),now),"sources":sources}

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def out(self,status,body,mime):
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy",CSP)
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass
    def as_json(self,status,obj):
        return self.out(status,json.dumps(obj,separators=(",",":")).encode(),"application/json; charset=utf-8")
    def do_GET(self):
        own=f"{HOST}:{self.server.server_address[1]}"
        if self.headers.get("Host") != own or self.headers.get("Sec-Fetch-Site") not in (None,"none","same-origin") or self.headers.get("Origin") not in (None,"http://"+own):
            return self.as_json(403,{"error":"local_only"})
        try:target=urlsplit(self.path)
        except ValueError:return self.as_json(400,{"error":"bad_path"})
        if target.path == "/" and not any((target.query,target.netloc,target.fragment,target.scheme)):
            try:return self.out(200,PAGE.read_bytes(),"text/html; charset=utf-8")
            except OSError:return self.as_json(503,{"error":"page_unavailable"})
        if target.path == "/api/health" and not any((target.query,target.netloc,target.fragment,target.scheme)):
            return self.as_json(200,{"app":APP,"backend":"tokyo-arm","schema":1})
        if target.path == "/api/live-tape" and not any((target.query,target.netloc,target.fragment,target.scheme)):
            return self.as_json(200,tape_payload())
        route=query_route(target)
        if route is None:
            return self.as_json(400,{"error":"unsupported_route"})
        body=upstream(route)
        if body is None:return self.as_json(502,{"error":"arm_snapshot_unavailable"})
        try:
            src=json.loads(body)
            units=parse_qs(urlsplit(route).query)
            bars=src.get('candles',[])
            arm=src.get('arm') or {}
            start=src.get('start') if 'date' in units else arm.get('start')
            end=src.get('end') if 'date' in units else arm.get('end')
            if not isinstance(start,int):start=bars[0]['time'] if bars else int(time.time())-2*86400
            if not isinstance(end,int):end=bars[-1]['time']+60*int(units['minutes'][0]) if bars else int(time.time())
            try:src['cn_news']=chinese_news.latest(CN_DB,units['symbol'][0],start,end)
            except (sqlite3.Error,OSError,ValueError):src['cn_news']=[]
            coin=units['symbol'][0]
            try:
                if bars:
                    start=min(start,bars[0]['time'])
                    end=max(end,bars[-1]['time']+60*int(units['minutes'][0]))
                src['trader_events']=binance_fills.latest(FILL_DB,coin,start,end,int(units['minutes'][0]))
                src['trader_day']=binance_fills.latest_day(FILL_DB,coin)
            except (sqlite3.Error,OSError,ValueError,KeyError):
                src['trader_events']=[]
            try:
                src['trader_events'].extend(hype_position_audit.render_positions(HYPE_AUDIT_DB,coin,start,end,int(units['minutes'][0])))
            except (sqlite3.Error,OSError,ValueError,KeyError):
                pass
            try:src['macro']=macro_news.latest(CN_DB,start,end)
            except (sqlite3.Error,OSError,ValueError,KeyError,TypeError):
                src['macro']=[]
                src['macro_status']='unavailable'
            for field in ('cn_news','macro'):
                src[field]=[live_tape.display_text(row) for row in src[field]]
            if coin=='BTC' and units['minutes']==['5'] and 'date' not in units:
                src['live_tape']=tape_payload()
            src['tide_pro_backend']='tokyo-arm'
            src['hype_source']={**hype.status,'position_audit':dict(hype_audit.status)}
            src['trader_source']=dict(fills.status)
            src['trader_position']=dict(aoying.status)
            src['cn_sources']={name:dict(status) for name,status in cn.status.items()}
            return self.out(200,json.dumps(src,ensure_ascii=False,separators=(",",":")).encode(),"application/json; charset=utf-8")
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            return self.as_json(502,{"error":"invalid_arm_snapshot"})

def healthy():
    conn=http.client.HTTPConnection(HOST,PORT,timeout=.65)
    try:
        conn.request("GET","/api/health")
        reply=conn.getresponse()
        return reply.status==200 and json.loads(reply.read(1024)).get("app")==APP
    except (OSError,ValueError,http.client.HTTPException,AttributeError):
        return False
    finally:
        conn.close()

def serve():
    with ThreadingHTTPServer((HOST,PORT),Handler) as server:
        Thread(target=tape.run,daemon=True,name="GlobalHeadlineTape").start()
        Thread(target=current_positions.run,daemon=True,name="TapeCurrentPositions").start()
        Thread(target=cn.run,daemon=True,name="ChineseNews").start()
        Thread(target=aoying.run,daemon=True,name="AoYingPositions").start()
        Thread(target=fills.run,daemon=True,name="BinancePublicFills").start()
        Thread(target=hype.run,daemon=True,name="HyperliquidTop100").start()
        Thread(target=hype_audit.run,daemon=True,name="HyperliquidPositionAudit").start()
        server.serve_forever()

if __name__=="__main__":
    serve()
