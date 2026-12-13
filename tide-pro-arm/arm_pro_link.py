"""Run with Windows Python 3.11 pythonw. WSL default distribution must be configured."""
import ctypes
import http.client
import json
import os
from pathlib import Path
import subprocess
import time

URL = "http://127.0.0.1:8793/"
HIDDEN = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, creationflags=0x08000000)
FORWARD = r"""
exec ssh -N -T -n -a -x -o StrictHostKeyChecking=yes \
  -o UpdateHostKeys=no -o BatchMode=yes -o ExitOnForwardFailure=yes \
  -o ConnectTimeout=8 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
  -L 127.0.0.1:8793:127.0.0.1:8793 tide-arm
"""


def healthy():
    conn = http.client.HTTPConnection("127.0.0.1", 8793, timeout=0.6)
    try:
        conn.request("GET", "/api/health", headers={"Connection":"close"})
        response = conn.getresponse()
        if response.status != 200:
            return False
        raw = response.read(16385)
        if len(raw) > 16384:
            return False
        data = json.loads(raw)
        return isinstance(data, dict) and data.get("app") == "tide-pro-live" and data.get("backend") == "tokyo-arm"
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return False
    finally:
        conn.close()


def connect():
    if healthy():
        return
    wsl = Path(os.environ["SystemRoot"]) / "System32" / "wsl.exe"
    proc = subprocess.Popen([str(wsl), "--exec", "/bin/bash", "--noprofile",
                             "--norc", "-c", FORWARD], **HIDDEN)
    deadline = time.monotonic() + 22
    while time.monotonic() < deadline:
        time.sleep(0.3)
        if healthy():
            return
        code = proc.poll()
        if code == 42:
            raise RuntimeError("默认 WSL 中没有找到匹配的 SSH 密钥对，请检查所选发行版。")
        if code is not None:
            # An earlier double-click may be establishing the same tunnel.
            for _ in range(5):
                time.sleep(0.3)
                if healthy():
                    return
            raise RuntimeError("连接失败。请检查 WSL、SSH 主机指纹与登录权限，以及 8793 端口是否被占用。")
    raise RuntimeError("未收到 Tide 健康确认。请检查东京服务、WSL 的本机端口转发及 8793 端口，再双击重试。")


def open_dashboard():
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if not os.environ.get(key):
            continue
        edge = Path(os.environ[key]) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if edge.is_file():
            try:
                subprocess.Popen([str(edge), "--app=" + URL], **HIDDEN)
                return
            except OSError:
                continue
    os.startfile(URL)


def main():
    try:
        connect()
        open_dashboard()
    except (KeyError, OSError, RuntimeError) as exc:
        message = (str(exc) if isinstance(exc, RuntimeError)
                   else "无法启动 WSL 或浏览器。请检查默认 WSL 发行版和默认浏览器。")
        ctypes.windll.user32.MessageBoxW(None, message, "Tide · 行情看板", 0x10)


if __name__ == "__main__":
    main()
