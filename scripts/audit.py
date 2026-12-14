#!/usr/bin/env python3
"""独立站健康诊断扫描器 - 纯标准库实现。

用法:
    python audit.py https://sunscene.net --out report.html
    python audit.py https://example.com --old-brand GOODSMANN --lang en --json raw.json

维度权重: 速度25 / SEO20 / 风格20 / 转化20 / 体验15
"""

import argparse
import gzip
import http.client
import json
import re
import socket
import ssl
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

CATEGORIES = [
    ("speed",  "打开速度", 25),
    ("seo",    "SEO 基础", 20),
    ("style",  "风格统一", 20),
    ("convert", "内容转化", 20),
    ("ux",     "体验可信", 15),
]

PAGE_HINTS = {
    "products": ("product", "catalog", "shop", "collections"),
    "factories": ("factor", "supplier", "vendor", "workshop", "partner"),
    "howitworks": ("how-it-works", "how_it_works", "howitworks", "process"),
    "rfq":      ("rfq", "inquiry", "enquiry", "request-a-quote", "get-a-quote"),
    "about":    ("about", "company"),
    "contact":  ("contact",),
    "blog":     ("blog", "news", "insights", "articles", "journal"),
    "faq":      ("faq", "help"),
}

# 产品详情页路径：/product/slug、/products/slug、/collections/x/slug 等。
# 注意：只匹配“列表段 + 至少一段 slug”，不会把 /products 列表页误判成详情页。
_PRODUCT_PATH = re.compile(
    r"/(?:products?|collections?|catalog|shop|store|item|p)/([^/]+)/?$", re.I)
_PRODUCT_NON_SLUG = {"all", "index", "list", "page", "category", "categories",
                     "new", "sale", "search", "brand", "tag"}


def is_product_url(path_or_url):
    """判断是否为产品详情页（而非列表页/分页）。"""
    p = urlparse(path_or_url).path if "://" in path_or_url else path_or_url
    p = (p or "").rstrip("/")
    if not p:
        return False
    m = _PRODUCT_PATH.search(p)
    if not m:
        return False
    return m.group(1).lower() not in _PRODUCT_NON_SLUG


# ---------------------------------------------------------------- HTTP ----

class FetchResult:
    def __init__(self, url):
        self.url = url
        self.final_url = url
        self.status = 0
        self.ttfb = 0.0
        self.total = 0.0
        self.size = 0
        self.headers = {}
        self.body = b""
        self.error = ""
        self.alpn = ""

    @property
    def ok(self):
        return 200 <= self.status < 400 and not self.error


def fetch(url, timeout=15, verify=False, max_redirect=5, method="GET"):
    """发起请求并记录 TTFB / 总耗时 / 响应头 / ALPN。"""
    result = FetchResult(url)
    current = url
    for _ in range(max_redirect + 1):
        p = urlparse(current)
        scheme = p.scheme.lower()
        if scheme not in ("http", "https"):
            result.error = "unsupported scheme: " + scheme
            return result
        host = p.hostname
        port = p.port or (443 if scheme == "https" else 80)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query

        ctx = ssl.create_default_context() if verify else ssl._create_unverified_context()
        # 必须只声明 http/1.1：http.client 不支持 h2，若协商出 h2 服务器会直接断连。
        # HTTP/2 支持另由 probe_alpn() 用独立 socket 检测。
        try:
            ctx.set_alpn_protocols(["http/1.1"])
        except Exception:
            pass

        conn = None
        try:
            if scheme == "https":
                conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)

            t0 = time.perf_counter()
            conn.request(method, path, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "close",
            })
            resp = conn.getresponse()
            result.ttfb = time.perf_counter() - t0
            raw = resp.read()
            result.total = time.perf_counter() - t0
            result.status = resp.status
            result.headers = {k.lower(): v for k, v in resp.getheaders()}
            try:
                result.alpn = conn.sock.selected_alpn_protocol() or ""
            except Exception:
                result.alpn = ""

            enc = result.headers.get("content-encoding", "")
            if "gzip" in enc:
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            result.body = raw
            result.size = len(raw)
            result.final_url = current

            if resp.status in (301, 302, 303, 307, 308) and result.headers.get("location"):
                current = urljoin(current, result.headers["location"])
                continue
            return result
        except Exception as e:
            result.error = type(e).__name__ + ": " + str(e)[:160]
            return result
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    result.error = "too many redirects"
    return result


def probe_alpn(host, port=443, timeout=8):
    """独立 socket 探测服务器是否支持 HTTP/2，不影响实际请求。"""
    try:
        ctx = ssl._create_unverified_context()
        ctx.set_alpn_protocols(["h2", "http/1.1"])
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as s:
                return s.selected_alpn_protocol() or ""
    except Exception:
        return ""


def check_cert(host, port=443, timeout=10):
    """返回证书有效期、颁发者，以及严格校验是否通过。"""
    out = {"host": host, "valid": False, "verified": False,
           "not_before": "", "not_after": "", "issuer": "",
           "days_left": None, "error": ""}

    def read(verify):
        ctx = ssl.create_default_context() if verify else ssl._create_unverified_context()
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as s:
                return s.getpeercert(), s.getpeercert(binary_form=True)

    try:
        cert, _ = read(True)
        out["verified"] = True
        out["valid"] = True
    except ssl.SSLCertVerificationError as e:
        out["error"] = str(e)[:200]
        try:
            _, der = read(False)
            # CERT_NONE 下 getpeercert() 返回空 dict，需用内置解码器解 DER
            import tempfile, os, base64, textwrap
            pem = ("-----BEGIN CERTIFICATE-----\n"
                   + "\n".join(textwrap.wrap(base64.b64encode(der).decode(), 64))
                   + "\n-----END CERTIFICATE-----\n")
            fd, tmp = tempfile.mkstemp(suffix=".pem")
            try:
                os.write(fd, pem.encode())
                os.close(fd)
                cert = ssl._ssl._test_decode_cert(tmp)
            finally:
                try:
                    os.unlink(tmp)
                except Exception:
                    pass
        except Exception as e2:
            out["error"] += " | " + str(e2)[:120]
            return out
    except Exception as e:
        out["error"] = type(e).__name__ + ": " + str(e)[:160]
        return out

    out["not_before"] = cert.get("notBefore", "")
    out["not_after"] = cert.get("notAfter", "")
    issuer = cert.get("issuer", ())
    out["issuer"] = ", ".join(
        v for item in issuer for k, v in item if k in ("organizationName", "commonName")
    )[:120]
    try:
        fmt = "%b %d %H:%M:%S %Y %Z"
        na = datetime.strptime(out["not_after"], fmt).replace(tzinfo=timezone.utc)
        out["days_left"] = int((na - datetime.now(timezone.utc)).total_seconds() // 86400)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- HTML ----

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self.metas = {}
        self.h1 = []
        self._in_h1 = False
        self._h1_buf = ""
        self.canonical = ""
        self.lang = ""
        self.viewport = ""
        self.imgs = []
        self.links = []
        self.forms = 0
        self.texts = []
        self.styles = []
        self._style_depth = 0
        self._script_depth = 0
        self.og = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
            self._h1_buf = ""
        elif tag == "meta":
            key = a.get("name") or a.get("property")
            val = a.get("content", "")
            if key:
                self.metas[key.lower()] = val
                if key.lower().startswith("og:"):
                    self.og[key.lower()] = val
            if a.get("name", "").lower() == "viewport":
                self.viewport = val
        elif tag == "link":
            rel = (a.get("rel") or "").lower()
            if "canonical" in rel:
                self.canonical = a.get("href", "")
        elif tag == "img":
            self.imgs.append({"src": a.get("src", ""), "alt": a.get("alt", ""),
                              "loading": a.get("loading", "")})
        elif tag == "a":
            self.links.append({"href": a.get("href", ""), "text": ""})
        elif tag == "form":
            self.forms += 1
        elif tag == "style":
            self._style_depth += 1
        elif tag == "script":
            self._script_depth += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False
            if self._h1_buf.strip():
                self.h1.append(self._h1_buf.strip())
        elif tag == "style" and self._style_depth:
            self._style_depth -= 1
        elif tag == "script" and self._script_depth:
            self._script_depth -= 1

    def handle_data(self, data):
        s = data.strip()
        if not s:
            return
        if self._in_title:
            self.title += s
        if self._in_h1:
            self._h1_buf += (" " if self._h1_buf else "") + s
        if self._style_depth:
            self.styles.append(s)
        if not self._script_depth and not self._style_depth:
            self.texts.append(s)
            if self.links:
                self.links[-1]["text"] = (self.links[-1]["text"] + " " + s).strip()[:80]


def parse_page(html, encoding="utf-8"):
    p = PageParser()
    try:
        text = html.decode(encoding, "replace")
    except Exception:
        text = html.decode("utf-8", "replace")
    try:
        p.feed(text)
    except Exception:
        pass
    # 从 meta charset 兜底
    m = re.search(r'charset\s*=\s*["\']?\s*([\w-]+)', text[:3000], re.I)
    if m and m.group(1).lower() not in ("utf-8", encoding.lower()):
        try:
            p2 = PageParser()
            p2.feed(html.decode(m.group(1), "replace"))
            p = p2
        except Exception:
            pass
    return p


def discover_pages(home_parser, base_url):
    """从首页导航链接里猜出主要页面。"""
    found = {}
    for link in home_parser.links:
        href = link.get("href", "")
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(base_url, href)
        if urlparse(full).netloc != urlparse(base_url).netloc:
            continue
        path = urlparse(full).path.lower().strip("/")
        for key, hints in PAGE_HINTS.items():
            if key in found:
                continue
            if any(h in path for h in hints):
                found[key] = full
    return found


# ------------------------------------------------------------- sitemap ----

_SITEMAP_CACHE = {}


def _rebase(url, base):
    """把 sitemap 里指向其他主机的 URL 改写到当前评审站点（仅用于抓取）。"""
    pu, pb = urlparse(url), urlparse(base)
    if pu.netloc and pu.netloc.lower() != pb.netloc.lower():
        return f"{pb.scheme}://{pb.netloc}{pu.path}" + (f"?{pu.query}" if pu.query else "")
    return url


def sitemap_info(base_url, timeout=12):
    """发现并解析 sitemap。

    不再硬编码 /sitemap.xml：依次尝试 robots.txt 里的 Sitemap: 声明、
    /sitemap.xml、/sitemap-index.xml、/sitemap_index.xml，并展开一级索引。
    结果按站点缓存，避免多处调用重复抓取。
    """
    parsed = urlparse(base_url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    if base in _SITEMAP_CACHE:
        return _SITEMAP_CACHE[base]

    info = {"ok": False, "index": False, "children": [], "urls": [],
            "source": "", "error": ""}
    cands = []
    rb = fetch(base + "/robots.txt", timeout=timeout)
    if rb.ok and not rb.error:
        for line in rb.body.decode("utf-8", "replace").splitlines():
            low = line.strip().lower()
            if low.startswith("sitemap:"):
                u = line.split(":", 1)[1].strip()
                if u:
                    cands.append(u)
    for p in ("/sitemap.xml", "/sitemap-index.xml", "/sitemap_index.xml"):
        cands.append(base + p)

    seen = set()
    for cand in cands:
        if cand in seen:
            continue
        seen.add(cand)
        r = fetch(_rebase(cand, base), timeout=timeout)
        if not r.ok or r.error or not r.body:
            continue
        text = r.body.decode("utf-8", "replace")
        if "<urlset" in text:
            urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text)
            info.update(ok=True, index=False, urls=urls, source=cand)
            break
        if "<sitemapindex" in text:
            kids = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text)
            all_urls = []
            for k in kids[:5]:
                # 索引里的子图常写成生产域名；在预发/localhost 上评审时按当前主机重写，
                # 否则一律抓不到，会误报“sitemap 有 0 条 URL”。
                kr = fetch(_rebase(k, base), timeout=timeout)
                if kr.ok and kr.body:
                    all_urls += re.findall(
                        r"<loc>\s*([^<\s]+)\s*</loc>",
                        kr.body.decode("utf-8", "replace"))
            info.update(ok=True, index=True, children=kids,
                        urls=all_urls, source=cand)
            break

    if not info["ok"]:
        info["error"] = "未找到 sitemap.xml / sitemap-index.xml，robots.txt 也未声明"
    _SITEMAP_CACHE[base] = info
    return info


def pick_sample_pages(sitemap_urls, known_urls, limit=6, base=""):
    """从 sitemap 按页面类型分层抽样，补足导航里发现不到的深页。"""
    if not sitemap_urls:
        return []
    known = {(urlparse(u).path or "/").rstrip("/") for u in known_urls if u}
    base_path = (urlparse(base).path or "/").rstrip("/") if base else ""
    buckets = {"产品": [], "文章": [], "工厂": [], "页面": []}
    for u in sitemap_urls:
        uu = u.rstrip("/")
        if not uu:
            continue
        path = (urlparse(uu).path or "/").rstrip("/")
        if path == base_path or path in known:
            continue
        if is_product_url(path):
            buckets["产品"].append(uu)
        elif re.search(r"/(blog|news|insights?|articles?|posts?|journal)/", path, re.I):
            buckets["文章"].append(uu)
        elif re.search(r"/(factor|supplier|vendor|workshop)", path, re.I):
            buckets["工厂"].append(uu)
        else:
            buckets["页面"].append(uu)

    quota = {"产品": 3, "文章": 2, "工厂": 1}
    out = []
    for kind, n in quota.items():
        for i, u in enumerate(buckets[kind][:n], 1):
            if len(out) >= limit:
                return out
            out.append((f"{kind}{i}", u))
    return out

def check(cid, name, cat, score, maximum, observed, advice="", status=None, na=False):
    if na:
        status = "na"
    elif status is None:
        status = "pass" if score >= maximum else ("warn" if score > 0 else "fail")
    return {"id": cid, "name": name, "cat": cat, "score": score, "max": maximum,
            "status": status, "observed": str(observed)[:220], "advice": advice,
            "na": bool(na)}


def grade(total):
    if total >= 90: return "A", "优秀"
    if total >= 80: return "B", "良好"
    if total >= 70: return "C", "及格"
    if total >= 60: return "D", "待改进"
    return "E", "需重做"


def scan_speed(home, cert, pages, opts):
    c = []
    r = home["fetch"]
    # TTFB
    t = r.ttfb * 1000
    if t < 200: s = 6
    elif t < 500: s = 5
    elif t < 1000: s = 4
    elif t < 2000: s = 2
    else: s = 0
    c.append(check("ttfb", "首字节时间 TTFB", "speed", s, 6,
                   f"{t:.0f} ms",
                   "TTFB 超过 1 秒通常说明主机响应慢或后端处理重；优先查主机性能与缓存。"))

    t = r.total * 1000
    if t < 1000: s = 6
    elif t < 2000: s = 5
    elif t < 3000: s = 4
    elif t < 5000: s = 2
    else: s = 0
    c.append(check("loadtime", "首屏总耗时", "speed", s, 6,
                   f"{t:.0f} ms",
                   "压缩图片、减少阻塞脚本、启用页面缓存可显著改善。"))

    # 页面体积：首页 HTML + 抽样静态资源
    assets = []
    for img in home["parser"].imgs[:12]:
        src = img.get("src", "")
        if src and not src.startswith("data:"):
            assets.append(urljoin(home["fetch"].final_url, src))
    for tag in re.findall(r'<(?:script|link)[^>]+(?:src|href)\s*=\s*["\']([^"\']+)',
                          r.body.decode("utf-8", "replace"), re.I)[:12]:
        assets.append(urljoin(home["fetch"].final_url, tag))
    assets = list(dict.fromkeys(assets))[:24]

    def head(u):
        rr = fetch(u, timeout=8, method="HEAD")
        if not rr.ok:
            return 0
        try:
            return int(rr.headers.get("content-length", rr.size))
        except (TypeError, ValueError):
            return rr.size

    asset_bytes = 0
    if assets:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for fut in as_completed([ex.submit(head, u) for u in assets]):
                try:
                    asset_bytes += fut.result()
                except Exception:
                    pass
    total_kb = (r.size + asset_bytes) / 1024
    if total_kb < 500: s = 4
    elif total_kb < 1024: s = 3
    elif total_kb < 2048: s = 2
    else: s = 0
    c.append(check("pagesize", "页面总体积（抽样）", "speed", s, 4,
                   f"{total_kb:.0f} KB（HTML {r.size/1024:.0f} KB + {len(assets)} 个资源）",
                   "图片通常是体积大头；转 WebP/AVIF 并按显示尺寸输出。"))

    enc = r.headers.get("content-encoding", "")
    s = 4 if enc else 0
    c.append(check("gzip", "传输压缩", "speed", s, 4,
                   enc or "未启用 gzip/br",
                   "在主机或 CDN 开启 Gzip / Brotli，文本资源可缩小 60% 以上。"))

    p = home["parser"]
    n = len(p.imgs)
    lazy = sum(1 for i in p.imgs if i.get("loading") == "lazy")
    modern = sum(1 for i in p.imgs if re.search(r'\.(webp|avif)(\?|$)', i.get("src", ""), re.I))
    ratio = (lazy + modern) / n if n else 0
    s = 3 if ratio >= 0.6 else (2 if ratio >= 0.3 else (1 if ratio > 0 else 0))
    c.append(check("imgopt", "图片优化", "speed", s, 3,
                   f"{n} 张图，lazy {lazy}，WebP/AVIF {modern}",
                   "给非首屏图片加 loading=\"lazy\"，并优先输出 WebP。"))

    alpn = probe_alpn(urlparse(r.final_url).hostname,
                      urlparse(r.final_url).port or 443).lower()
    s = 2 if "h2" in alpn else (1 if "http/1.1" in alpn else 0)
    c.append(check("http2", "HTTP/2 支持", "speed", s, 2,
                   alpn or "未知",
                   "HTTP/2 多路复用能减少连接开销，通常由主机或 CDN 提供。"))
    return c


def scan_seo(home, cert, pages, opts):
    c = []
    p = home["parser"]
    r = home["fetch"]

    days = cert.get("days_left")
    if cert.get("verified") and days is not None and days > 0:
        s = 5
    elif cert.get("verified"):
        s = 5
    else:
        s = 0
    observed = (f"{cert.get('not_after','未知')} · 剩余 {days} 天" if days is not None
                else cert.get("error", "未知")[:120])
    c.append(check("cert", "HTTPS 证书有效", "seo", s, 5, observed,
                   "证书过期会让访客看到「不安全」警告，直接损失询盘；需到主机面板重新签发。"))

    scheme = urlparse(r.url).scheme
    redirected_https = urlparse(r.final_url).scheme == "https"
    s = 2 if (scheme == "https" and redirected_https) else (1 if redirected_https else 0)
    c.append(check("https", "HTTP 跳转 HTTPS", "seo", s, 2,
                   f"{r.url} → {r.final_url}",
                   "配置 301 把 HTTP 全量跳到 HTTPS，避免重复内容。"))

    title = p.title.strip()
    L = len(title)
    s = 2 if 30 <= L <= 65 else (1 if 10 <= L < 30 or 65 < L <= 80 else 0)
    c.append(check("title", "Title 标签", "seo", s, 2,
                   f"{L} 字：{title[:70]}",
                   "标题建议 30—65 字符，含核心关键词与品牌名。"))

    desc = p.metas.get("description", "").strip()
    L = len(desc)
    s = 2 if 70 <= L <= 165 else (1 if 30 <= L < 70 or 165 < L <= 200 else 0)
    c.append(check("desc", "Meta description", "seo", s, 2,
                   f"{L} 字：{desc[:70]}",
                   "描述建议 70—165 字符，写成一句能促成点击的价值说明。"))

    n = len(p.h1)
    s = 2 if n == 1 else (1 if n > 1 else 0)
    c.append(check("h1", "H1 唯一性", "seo", s, 2,
                   f"H1 数量 {n}" + (f"：{p.h1[0][:50]}" if p.h1 else ""),
                   "每页保留唯一一个 H1，作为主题主标题。"))

    s = 2 if p.canonical else 0
    c.append(check("canonical", "Canonical 标签", "seo", s, 2,
                   p.canonical or "缺失",
                   "多域名或带参数的页面需要 canonical 指向主版本。"))

    s = 2 if p.viewport else 0
    c.append(check("viewport", "移动端 viewport", "seo", s, 2,
                   p.viewport or "缺失",
                   "必须声明 <meta name=\"viewport\">，否则移动端按桌面宽度渲染。"))

    s = 1 if len(p.og) >= 3 else (1 if p.og else 0)
    c.append(check("og", "Open Graph 标签", "seo", s, 1,
                   f"{len(p.og)} 个 og:* 标签",
                   "补齐 og:title / og:description / og:image 改善社交分享。"))

    base = f"{urlparse(r.final_url).scheme}://{urlparse(r.final_url).netloc}"
    sm = fetch(base + "/sitemap.xml", timeout=12)
    c.append(check("sitemap", "sitemap.xml", "seo", 1 if sm.ok else 0, 1,
                   f"HTTP {sm.status}" + (f"（{sm.error[:40]}）" if sm.error else ""),
                   "提交 sitemap 到 Google Search Console 加快收录。"))

    rb = fetch(base + "/robots.txt", timeout=12)
    c.append(check("robots", "robots.txt", "seo", 1 if rb.ok else 0, 1,
                   f"HTTP {rb.status}" + (f"（{rb.error[:40]}）" if rb.error else ""),
                   "robots.txt 至少允许抓取并声明 sitemap 位置。"))
    return c


def scan_style(home, pages, opts):
    c = []
    p = home["parser"]
    all_pages = [("首页", home)] + [(k, pages[k]) for k in pages if pages[k].get("fetch", FetchResult("")).ok]

    # Logo 一致性
    logos = []
    for name, item in all_pages:
        pp = item["parser"]
        for img in pp.imgs:
            src = img.get("src", "")
            alt = img.get("alt", "")
            if "logo" in src.lower() or "logo" in alt.lower():
                logos.append((name, src))
    # 归一化：logo-white / logo-light / logo-dark 属同一标识的深浅配色，不算不一致
    uniq = set()
    for _, src in logos:
        name = urlparse(src).path.split("/")[-1].split("?")[0].lower()
        name = re.sub(r'(logo).*(white|light|dark|black|blue|inverse|su)', r'\1', name)
        uniq.add(name)
    s = 5 if len(uniq) == 1 and len(logos) >= 2 else (3 if len(uniq) == 1 else (1 if logos else 0))
    c.append(check("logo", "Logo 跨页一致", "style", s, 5,
                   f"{len(logos)} 处引用，{len(uniq)} 种标识：" + ", ".join(sorted(uniq)[:4]),
                   "深浅配色版本可接受，但不同页面应指向同一 Logo 资源，避免版本混用。"))

    # 主色一致性：统计各页 hex 颜色 Top3 重合度
    tops = []
    for name, item in all_pages:
        text = item["fetch"].body.decode("utf-8", "replace")
        colors = [x.lower() for x in re.findall(r'#(?:[0-9a-f]{6}|[0-9a-f]{3})\b', text, re.I)]
        ignore = {"#fff", "#ffffff", "#000", "#000000", "#333", "#666", "#999", "#ccc", "#eee"}
        cnt = Counter(x for x in colors if x not in ignore)
        tops.append(set(k for k, _ in cnt.most_common(3)))
    if tops:
        common = set.intersection(*tops) if len(tops) > 1 else tops[0]
        s = 5 if common else (3 if max(len(x) for x in tops) > 0 else 0)
        observed = f"{len(tops)} 个页面，公有主色：{', '.join(sorted(common)[:5]) or '无'}"
    else:
        s = 0
        observed = "无数据"
    c.append(check("palette", "主色一致性", "style", s, 5, observed,
                   "把品牌色写成 CSS 变量全站复用，避免每页各写一套色值。"))

    # 字体家族数量
    fonts = set()
    for name, item in all_pages:
        text = item["fetch"].body.decode("utf-8", "replace")
        for decl in re.findall(r'font-family\s*:\s*([^;}"\']+)', text, re.I):
            first = decl.strip().split(",")[0].strip().strip('"\'')
            if first:
                fonts.add(first.lower())
    nf = len(fonts)
    s = 4 if nf <= 2 else (3 if nf <= 4 else (1 if nf <= 6 else 0))
    c.append(check("fonts", "字体家族收敛", "style", s, 4,
                   f"{nf} 种：" + ", ".join(sorted(fonts)[:6]),
                   "正文字体建议不超过 2 种（标题 + 正文），过多会显得杂乱。"))

    # 旧品牌残留
    text_all = " ".join(i["fetch"].body.decode("utf-8", "replace") for _, i in all_pages)
    hits = []
    for brand in opts.old_brand:
        n = len(re.findall(re.escape(brand), text_all, re.I))
        if n:
            hits.append(f"{brand}×{n}")
    s = 4 if not hits else 0
    c.append(check("oldbrand", "旧品牌名残留", "style", s, 4,
                   ", ".join(hits) or "未检出",
                   "旧品牌字样会稀释信任感；用模板过滤器或批量替换清干净。",
                   status="pass" if not hits else "fail"))

    # Favicon
    has_favicon = bool(re.search(r'rel\s*=\s*["\']?[^"\'>]*icon', p.final_html, re.I)) if hasattr(p, "final_html") else False
    if not has_favicon:
        has_favicon = bool(re.search(r'rel\s*=\s*["\']?[^"\'>]*icon', home["fetch"].body.decode("utf-8", "replace"), re.I))
    c.append(check("favicon", "Favicon", "style", 2 if has_favicon else 0, 2,
                   "已设置" if has_favicon else "未检出",
                   "补一个 32×32 的 favicon，浏览器标签和搜索结果会显示。"))
    return c


def scan_convert(home, pages, opts):
    c = []
    text_all = home["fetch"].body.decode("utf-8", "replace")
    p = home["parser"]
    fulltext = " ".join(p.texts) + " " + text_all

    has_mail = bool(re.search(r'mailto:|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}', fulltext))
    c.append(check("email", "邮箱联系方式", "convert", 4 if has_mail else 0, 4,
                   "已找到" if has_mail else "未找到",
                   "在页脚和 Contact 页放可点击邮箱，别只放表单。"))

    has_wa = bool(re.search(r'wa\.me|whatsapp|api\.whatsapp', fulltext, re.I))
    has_tel = bool(re.search(r'tel:|\+\d[\d\s-]{7,}', fulltext))
    s = 4 if has_wa else (3 if has_tel else 0)
    c.append(check("im", "WhatsApp / 电话", "convert", s, 4,
                   "WhatsApp+电话" if has_wa and has_tel else ("WhatsApp" if has_wa else ("电话" if has_tel else "无")),
                   "海外客户偏好即时沟通；WhatsApp 按钮能明显提升询盘率。"))

    has_form = p.forms > 0
    c.append(check("form", "询盘表单", "convert", 4 if has_form else 0, 4,
                   f"{p.forms} 个 form",
                   "保留一个简短询盘表单（姓名/邮箱/需求），字段越少转化越高。"))

    for key, label, maxv in [("about", "About 页面", 2), ("products", "产品/案例页", 2),
                             ("blog", "博客/资讯页", 2)]:
        ok = bool(pages.get(key) and pages[key].get("fetch", FetchResult("")).ok)
        c.append(check(key, label, "convert", maxv if ok else 0, maxv,
                       pages.get(key, {}).get("fetch", FetchResult("")).final_url or "未发现",
                       f"补齐 {label}，让客户能快速了解你和验证能力。"))

    faq_hit = bool(re.search(r'\bfaq\b|frequently asked', text_all, re.I))
    if not faq_hit and pages.get("faq"):
        faq_hit = True
    c.append(check("faq", "FAQ 区块", "convert", 2 if faq_hit else 0, 2,
                   "已找到" if faq_hit else "未找到",
                   "FAQ 能提前解答交付、MOQ、合规等疑虑，减少来回沟通。"))
    return c


def scan_ux(home, pages, opts):
    c = []
    p = home["parser"]
    all_pages = [("首页", home)] + [(k, pages[k]) for k in pages if pages[k].get("fetch", FetchResult("")).ok]

    # 语言一致性：中文字符
    zh_counts = []
    for name, item in all_pages:
        text = " ".join(item["parser"].texts)
        zh = len(re.findall(r'[\u4e00-\u9fff]', text))
        zh_counts.append((name, zh))
    total_zh = sum(n for _, n in zh_counts)
    want = opts.lang.lower()
    if want.startswith("en"):
        s = 4 if total_zh == 0 else (2 if total_zh < 20 else 0)
        obs = f"可见中文字符 {total_zh} 个" + ("：" + ", ".join(f"{n}×{c}" for n, c in zh_counts if c)[:60] if total_zh else "")
        advice = "面向海外客户的站点正文应全英文；中文残留多来自主题默认文案或正文旧稿。"
    else:
        s = 4
        obs = "语言检查已按指定语言跳过"
        advice = ""
    c.append(check("lang", "语言一致性", "ux", s, 4, obs, advice))

    # alt 覆盖率
    n = len(p.imgs)
    with_alt = sum(1 for i in p.imgs if i.get("alt", "").strip())
    ratio = with_alt / n if n else 0
    s = 3 if ratio >= 0.9 else (2 if ratio >= 0.6 else (1 if ratio > 0 else 0))
    c.append(check("alt", "图片 alt 覆盖", "ux", s, 3,
                   f"{with_alt}/{n} ({ratio*100:.0f}%)",
                   "alt 关系到无障碍与图片搜索流量，装饰图可留空但内容图要写。"))

    # 内链抽样有效性
    base = urlparse(home["fetch"].final_url)
    internal = []
    for link in p.links:
        href = link.get("href", "")
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        u = urlparse(urljoin(home["fetch"].final_url, href))
        if u.netloc == base.netloc and u.path not in ("", "/"):
            internal.append(f"{u.scheme}://{u.netloc}{u.path}")
    sample = list(dict.fromkeys(internal))[:12]

    def probe(u):
        rr = fetch(u, timeout=8, method="HEAD")
        return u, rr.status, rr.error

    bad = []
    if sample:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for fut in as_completed([ex.submit(probe, u) for u in sample]):
                try:
                    u, st, err = fut.result()
                    if err or st >= 400:
                        bad.append((u, st or err))
                except Exception:
                    pass
    rate = 1 - len(bad) / len(sample) if sample else 0
    s = 3 if rate >= 0.95 else (2 if rate >= 0.85 else (1 if rate >= 0.6 else 0))
    c.append(check("links", "内链有效性", "ux", s, 3,
                   f"抽样 {len(sample)} 条，失效 {len(bad)} 条" + ("：" + str(bad[0][0].split('/')[-1]) if bad else ""),
                   "定期巡检内链，失效页面会伤害用户体验和收录。"))

    # 公司/版权信息
    has_info = bool(re.search(r'©|copyright|\bInc\b|\bLtd\b|\bCo\.,?|address', fulltext_all(home, pages), re.I))
    c.append(check("legal", "公司/版权信息", "ux", 2 if has_info else 0, 2,
                   "已找到" if has_info else "未找到",
                   "页脚放公司主体和地址， overseas 买家会据此判断你是不是真实供应商。"))

    # html lang
    lang = p.lang.strip()
    want_prefix = "zh" if want.startswith("zh") else "en"
    s = 3 if lang.lower().startswith(want_prefix) else (1 if lang else 0)
    c.append(check("htmllang", "HTML lang 声明", "ux", s, 3,
                   lang or "缺失",
                   f"<html lang=\"{want_prefix}\"> 帮助搜索引擎和读屏软件识别语言。"))
    return c


def fulltext_all(home, pages):
    parts = [home["fetch"].body.decode("utf-8", "replace")]
    for k, v in pages.items():
        if v.get("fetch") and v["fetch"].ok:
            parts.append(v["fetch"].body.decode("utf-8", "replace"))
    return " ".join(parts)


# ------------------------------------------------------------------ main --

def run(url, opts):
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    host = urlparse(url).hostname
    started = datetime.now().isoformat(timespec="seconds")

    print(f"[1/5] 抓取首页 {url} ...", file=sys.stderr)
    home_r = fetch(url, timeout=opts.timeout)
    if not home_r.ok and home_r.error:
        print(f"  抓取失败：{home_r.error}", file=sys.stderr)
    home_p = parse_page(home_r.body)
    home = {"fetch": home_r, "parser": home_p}

    print("[2/5] 检查 SSL 证书 ...", file=sys.stderr)
    cert = check_cert(host, timeout=opts.timeout) if urlparse(home_r.final_url).scheme == "https" else {
        "host": host, "valid": False, "verified": False, "not_after": "",
        "days_left": None, "error": "站点未启用 HTTPS"}

    print("[3/5] 发现主要页面 ...", file=sys.stderr)
    found = discover_pages(home_p, home_r.final_url)
    pages = {}
    for key, u in found.items():
        rr = fetch(u, timeout=opts.timeout)
        pages[key] = {"fetch": rr, "parser": parse_page(rr.body)}
        print(f"  {key:9} {rr.status} {u}", file=sys.stderr)

    print("[4/5] 计算指标 ...", file=sys.stderr)
    checks = []
    checks += scan_speed(home, cert, pages, opts)
    checks += scan_seo(home, cert, pages, opts)
    checks += scan_style(home, pages, opts)
    checks += scan_convert(home, pages, opts)
    checks += scan_ux(home, pages, opts)

    scores = {}
    for key, name, weight in CATEGORIES:
        items = [x for x in checks if x["cat"] == key]
        got = sum(x["score"] for x in items)
        mx = sum(x["max"] for x in items)
        scores[key] = {"name": name, "weight": weight, "score": got, "max": mx,
                       "percent": round(got / mx * 100) if mx else 0,
                       "weighted": round(got / mx * weight, 1) if mx else 0}
    total = round(sum(v["weighted"] for v in scores.values()), 1)
    g, gname = grade(total)

    return {
        "url": url, "final_url": home_r.final_url, "host": host,
        "started": started, "cert": cert,
        "pages": {k: {"url": v["fetch"].final_url, "status": v["fetch"].status}
                  for k, v in pages.items()},
        "scores": scores, "checks": checks,
        "total": total, "grade": g, "grade_name": gname,
        "meta": {"ttfb_ms": round(home_r.ttfb * 1000),
                 "total_ms": round(home_r.total * 1000),
                 "html_kb": round(home_r.size / 1024),
                 "server": home_r.headers.get("server", ""),
                 "encoding": home_r.headers.get("content-encoding", "")},
    }


def main():
    ap = argparse.ArgumentParser(description="独立站健康诊断")
    ap.add_argument("url", help="要诊断的网址")
    ap.add_argument("--out", default="", help="输出 HTML 报告路径")
    ap.add_argument("--json", default="", help="输出原始 JSON 路径")
    ap.add_argument("--old-brand", action="append", default=[], help="旧品牌名，可重复")
    ap.add_argument("--lang", default="en", help="目标语言，默认 en")
    ap.add_argument("--timeout", type=int, default=15, help="单请求超时秒数")
    opts = ap.parse_args()

    result = run(opts.url, opts)
    print(json.dumps({"total": result["total"], "grade": result["grade"],
                      "scores": {k: v["percent"] for k, v in result["scores"].items()}},
                     ensure_ascii=False))

    if opts.json:
        with open(opts.json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    if opts.out:
        import report
        report.render(result, opts.out)
        print(f"报告已生成：{opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
