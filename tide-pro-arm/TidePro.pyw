"""Windows-only launcher and read-only loopback bridge for Tide Pro."""
import ctypes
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
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import arm_pro_link as arm_link

HOST, PORT = "127.0.0.1", 8788
ROOT = Path(__file__).resolve().parent
PAGE = ROOT / "tide-pro-live.html"
MAX_BYTES = 8_000_000
APP = "tide-pro-live"
ARM_ONLY_PRO_RELAY=True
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
    conn = http.client.HTTPConnection(HOST, 8793, timeout=34)
    try:
        conn.request("GET", route, headers={"Host":HOST+":8793","Connection":"close"})
        response=conn.getresponse()
        mime=response.getheader("Content-Type","").split(";",1)[0].strip()
        body=response.read(MAX_BYTES+1)
        if len(body)>MAX_BYTES or mime not in ("application/json","text/html"):
            return None
        return response.status,body,mime+"; charset=utf-8"
    except (OSError,http.client.HTTPException):
        return None
    finally:
        conn.close()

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
        if target.path in ("/","/api/health") and not any((target.query,target.netloc,target.fragment,target.scheme)):
            route=target.path
        else:
            route=query_route(target)
        if route is None:
            return self.as_json(400,{"error":"unsupported_route"})
        response=upstream(route)
        if response is None:
            return self.as_json(502,{"error":"arm_pro_unavailable"})
        return self.out(*response)


def healthy():
    conn=http.client.HTTPConnection(HOST,PORT,timeout=2.5)
    try:
        conn.request("GET","/api/health")
        reply=conn.getresponse()
        return reply.status==200 and json.loads(reply.read(1024)).get("app")==APP
    except (OSError,ValueError,http.client.HTTPException,AttributeError):
        return False
    finally:
        conn.close()

def tunnel_watch():
    while True:
        try:arm_link.connect()
        except (OSError,RuntimeError):pass
        time.sleep(8)

def serve():
    with ThreadingHTTPServer((HOST,PORT),Handler) as server:
        Thread(target=tunnel_watch,daemon=True,name="ArmProTunnel").start()
        server.serve_forever()


def prepare():
    arm_link.connect()
    if not healthy():
        subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"--serve"],**arm_link.HIDDEN)
        until=time.monotonic()+14
        while time.monotonic()<until and not healthy():
            time.sleep(.2)
    if not healthy():
        raise RuntimeError("本机真实数据入口没有启动。请检查 8788 端口后重试。")

def launch():
    prepare()
    arm_link.URL=f"http://{HOST}:{PORT}/"
    arm_link.open_dashboard()

if __name__=="__main__":
    if sys.argv[1:]==["--serve"]:
        serve()
    elif sys.argv[1:]==["--prepare"]:
        prepare()
    else:
        try:launch()
        except (OSError,RuntimeError,KeyError) as exc:
            message=str(exc) if isinstance(exc,RuntimeError) else "连接失败，请检查 Windows WSL 和桌面入口。"
            ctypes.windll.user32.MessageBoxW(None,message,"潮汐 Pro · 真实数据",0x10)
