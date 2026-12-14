#!/usr/bin/env python3
"""浏览器层指标采集：LCP / CLS / 移动端友好 / UI 组件统一。

用 Edge headless + CDP（Chrome DevTools Protocol）采集真实渲染指标。
纯标准库实现最小 WebSocket 客户端，无需安装依赖。
"""

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlparse

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/microsoft-edge",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]


def find_edge():
    for p in EDGE_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


class WS:
    """最小 WebSocket 客户端（RFC6455 文本帧）。"""

    def __init__(self, url, timeout=20):
        u = urlparse(url)
        self.host = u.hostname
        self.port = u.port or 80
        self.path = u.path + ("?" + u.query if u.query else "")
        self.sock = socket.create_connection((self.host, self.port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {self.path} HTTP/1.1\r\n"
               f"Host: {self.host}:{self.port}\r\n"
               "Upgrade: websocket\r\n"
               "Connection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        if b"101" not in buf.split(b"\r\n")[0]:
            raise RuntimeError("WebSocket handshake failed: " + buf[:200].decode("latin1"))
        self.buf = buf.split(b"\r\n\r\n", 1)[1]
        self.msg_id = 0

    def _recv_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError()
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, obj):
        payload = json.dumps(obj, ensure_ascii=False).encode()
        mask = os.urandom(4)
        n = len(payload)
        head = bytearray([0x81])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        head += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(head) + masked)

    def recv(self):
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            if b2 & 0x80:
                mask = self._recv_exact(4)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._recv_exact(n)))
            else:
                data = self._recv_exact(n)
            if opcode == 0x8:
                raise EOFError("ws closed")
            if opcode == 0x9:
                continue
            if opcode in (0x1, 0x2):
                return json.loads(data.decode("utf-8", "replace"))

    def call(self, method, params=None, timeout=30):
        self.msg_id += 1
        mid = self.msg_id
        self.send({"id": mid, "method": method, "params": params or {}})
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self.recv()
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"])[:200])
                return msg.get("result", {})
        raise TimeoutError(method)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


# 注入页面的采集脚本：在 load 后等 1.2 秒收集 CLS，并测量 UI 一致性
PROBE_JS = r"""
(() => {
  const out = {lcp: null, cls: null, mobile: {}, ui: {}, err: ''};
  try {
    const nav = performance.getEntriesByType('navigation')[0] || {};
    out.nav = {
      duration: nav.duration || null,
      domContentLoaded: nav.domContentLoadedEventEnd || null,
      startTime: nav.startTime || 0,
      responseEnd: nav.responseEnd || null,
      timeOrigin: performance.timeOrigin
    };

    const lcpEntries = performance.getEntriesByType('largest-contentful-paint');
    let lcpRaw = null;
    if (lcpEntries.length) lcpRaw = lcpEntries[lcpEntries.length - 1].startTime;
    else if (window.__lcpLast) lcpRaw = window.__lcpLast;
    // LCP 相对导航起点：排除 CDP 连接等浏览器进程级固定开销
    out.lcp = (lcpRaw !== null) ? Math.max(0, lcpRaw - (nav.startTime || 0)) : null;
    out.lcpRaw = lcpRaw;

    const clsEntries = performance.getEntriesByType('layout-shift');
    let cls = 0;
    for (const e of clsEntries) if (!e.hadRecentInput) cls += e.value;
    out.cls = cls;

    const de = document.documentElement;
    out.mobile.scrollW = de.scrollWidth;
    out.mobile.clientW = de.clientWidth;
    out.mobile.overflowX = de.scrollWidth > de.clientWidth + 2;
    out.mobile.viewport = document.querySelector('meta[name=viewport]')?.content || '';

    const all = Array.from(document.querySelectorAll('body *')).filter(el => {
      const s = getComputedStyle(el);
      return s.display !== 'none' && s.visibility !== 'hidden' && el.getBoundingClientRect().width > 0;
    });
    const fs = all.map(el => parseFloat(getComputedStyle(el).fontSize)).filter(x => x > 0 && x < 100);
    fs.sort((a,b)=>a-b);
    out.mobile.fontMin = fs.length ? fs[0] : null;
    out.mobile.fontP10 = fs.length ? fs[Math.floor(fs.length*0.1)] : null;

    const clickable = Array.from(document.querySelectorAll('a,button')).filter(el => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.width < window.innerWidth;
    });
    const rts = clickable.map(el => { const r = el.getBoundingClientRect(); return r.width*r.height; });
    out.mobile.smallTargets = rts.filter(a => a < 44*44).length;
    out.mobile.targetTotal = rts.length;

    const samples = {};
    for (const sel of ['.card','.product','article','.item','li']) {
      const els = Array.from(document.querySelectorAll(sel)).slice(0,12);
      if (els.length >= 2) {
        samples[sel] = els.map(el => { const r = el.getBoundingClientRect(); return +(r.width/r.height).toFixed(3); });
        break;
      }
    }
    out.ui.cardRatios = samples;

    const buttons = Array.from(document.querySelectorAll('button,.btn,a.button,a[class*=btn]')).slice(0,20);
    out.ui.btnRadius = Array.from(new Set(buttons.map(el => getComputedStyle(el).borderRadius))).slice(0,12);
    out.ui.btnBorder = Array.from(new Set(buttons.map(el => getComputedStyle(el).borderWidth))).slice(0,12);

    const imgs = Array.from(document.querySelectorAll('img')).slice(0,30).filter(i => i.naturalWidth > 0);
    out.ui.imgNatural = imgs.map(i => +(i.naturalWidth/i.naturalHeight).toFixed(3));
    out.ui.imgRendered = imgs.map(i => { const r = i.getBoundingClientRect(); return r.height>0 ? +(r.width/r.height).toFixed(3) : null; }).filter(Boolean);
    out.ui.imgCount = imgs.length;

    const hs = Array.from(document.querySelectorAll('h1,h2,h3'));
    out.ui.headings = hs.slice(0,40).map(el => ({
      tag: el.tagName.toLowerCase(),
      size: getComputedStyle(el).fontSize,
      lh: getComputedStyle(el).lineHeight,
      family: getComputedStyle(el).fontFamily.split(',')[0].trim().replace(/["']/g,'')
    }));
  } catch (e) { out.err = String(e); }
  return out;
})()
"""


def probe(url, timeout=20, wait=2.0, mobile=False):
    """返回 LCP/CLS/移动端/UI 采集结果。失败时返回带 error 的结构。"""
    edge = find_edge()
    if not edge:
        return {"error": "Edge not found", "available": False}

    tmp = tempfile.mkdtemp(prefix="siteaudit_")
    # 端口随机化：同一进程内连续探测不能撞车
    import random
    port = 10000 + random.randint(1000, 30000)
    profile = os.path.join(tmp, "profile")
    cmd = [edge, "--headless=new", "--disable-gpu", "--no-first-run",
           "--no-default-browser-check", f"--user-data-dir={profile}",
           f"--remote-debugging-port={port}", "--disable-extensions",
           "--ignore-certificate-errors", "--disable-web-security",
           "--window-size=390,844" if mobile else "--window-size=1365,900",
           "about:blank"]
    proc = None
    ws = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ver = None
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                raw = urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2).read()
                ver = json.loads(raw)
                break
            except Exception:
                time.sleep(0.3)
        if not ver:
            return {"error": "CDP not ready", "available": False}

        wsurl = ver.get("webSocketDebuggerUrl")
        if not wsurl:
            return {"error": "no webSocketDebuggerUrl", "available": False}
        ws = WS(wsurl, timeout=timeout)

        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{url}",
                                     data=b"", method="PUT")
        target = json.loads(urllib.request.urlopen(req, timeout=5).read())
        tid = target["id"]
        tws = WS(target["webSocketDebuggerUrl"], timeout=timeout)
        try:
            tws.call("Page.enable")
            tws.call("Runtime.enable")
            tws.call("Performance.enable")
            tws.call("Emulation.setDeviceMetricsOverride", {
                "width": 390 if mobile else 1365,
                "height": 844 if mobile else 900,
                "deviceScaleFactor": 1,
                "mobile": mobile,
            })
            # Page.navigate 的响应要等 load 事件，慢站会超时。
            # 这里发请求后关闭 socket，重开新连接——避开挂起的导航响应。
            try:
                tws.call("Page.navigate", {"url": url}, timeout=6)
            except Exception:
                pass
            tws.close()
            time.sleep(1.2)  # 等导航上下文重建完成
            for attempt in range(3):
                try:
                    tws = WS(target["webSocketDebuggerUrl"], timeout=timeout)
                    tws.call("Runtime.enable", timeout=10)
                    break
                except Exception:
                    try: tws.close()
                    except Exception: pass
                    tws = None
                    time.sleep(1.0)
            if tws is None:
                return {"error": "reconnect after navigate failed", "available": False}

            def eval_safe(expr, timeout=8):
                try:
                    return tws.call("Runtime.evaluate",
                                    {"expression": expr, "returnByValue": True},
                                    timeout=timeout)
                except Exception:
                    return None

            ready = False
            deadline = time.time() + 25
            while time.time() < deadline:
                rr = eval_safe("document.readyState", timeout=5)
                state = (rr or {}).get("result", {}).get("value", "")
                if state == "complete":
                    ready = True
                    break
                time.sleep(0.5)
            time.sleep(1.0)  # 让字体/图片布局稳定

            # 注入 LCP/CLS 观察器（buffered 能拿到导航期间已发生的指标）
            obs_js = """
            window.__lcpLast = 0; window.__clsTotal = 0;
            try {
              new PerformanceObserver(list => {
                for (const e of list.getEntries()) window.__lcpLast = e.startTime;
              }).observe({type:'largest-contentful-paint', buffered:true});
              new PerformanceObserver(list => {
                for (const e of list.getEntries()) if (!e.hadRecentInput) window.__clsTotal += e.value;
              }).observe({type:'layout-shift', buffered:true});
            } catch(e) {}
            'ok'
            """
            eval_safe(obs_js)
            time.sleep(0.4)

            r = eval_safe(PROBE_JS, timeout=20)
            if r is None:
                return {"error": "probe evaluate failed (page not ready)",
                        "available": False, "ready": ready}
            data = r.get("result", {}).get("value") or {}
            if not isinstance(data, dict):
                data = {"error": "probe returned non-object"}
            data["available"] = True
            data["viewport_mode"] = "mobile" if mobile else "desktop"
            return data
        finally:
            tws.close()
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/json/close/{tid}", timeout=3).read()
            except Exception:
                pass
    except Exception as e:
        return {"error": type(e).__name__ + ": " + str(e)[:200], "available": False}
    finally:
        if ws:
            ws.close()
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


if __name__ == "__main__":
    u = sys.argv[1] if len(sys.argv) > 1 else "https://sunscene.net"
    print(json.dumps(probe(u), ensure_ascii=False, indent=2))
