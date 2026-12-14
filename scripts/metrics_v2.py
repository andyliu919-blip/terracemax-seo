#!/usr/bin/env python3
"""四维指标体系（v2）：30/25/20/25，16 条指标，B2C/B2B 双口径。

每条检查带 audience 字段：
  all  — 两种口径都计入
  b2c  — 仅电商口径计入
  b2b  — 仅询盘口径计入

维度与指标映射：
  维度一 速度 30  : 1 LCP / 2 CLS / 3 图片体积格式 / 4 移动端友好
  维度二 SEO  25  : 5 TDK / 6 H层级 / 7 Alt / 8 技术基建 / 9 死链
  维度三 风格 20  : 10 色彩 / 11 字体字号 / 12 UI组件 / 13 语言纯度
  维度四 转化 25  : 14 转化路径 / 15 信任背书 / 16 政策页面
"""

import re
from collections import Counter
from urllib.parse import urljoin, urlparse

import audit
from audit import fetch, parse_page, check

CATS = [
    ("speed",    "访问性能与速度", 30),
    ("seo",      "SEO 与搜索友好", 25),
    ("style",    "品牌视觉与风格", 20),
    ("convert",  "转化与合规信任", 25),
]

# 16 条指标的名称与所属维度
METRICS = {
    1: ("LCP 最大内容绘制", "speed"),
    2: ("CLS 累积布局偏移", "speed"),
    3: ("首屏图片体积与格式", "speed"),
    4: ("移动端友好度", "speed"),
    5: ("TDK 完整性", "seo"),
    6: ("H 标签层级结构", "seo"),
    7: ("图片 Alt 覆盖率", "seo"),
    8: ("技术基建文件", "seo"),
    9: ("死链检测", "seo"),
    10: ("色彩系统一致性", "style"),
    11: ("字体与字号规范", "style"),
    12: ("UI 组件统一性", "style"),
    13: ("语言本地化纯度", "style"),
  14: ("核心转化路径", "convert"),
  15: ("信任背书要素", "convert"),
  16: ("基础政策页面", "convert"),
  17: ("企业邮箱域名一致性", "convert"),
  18: ("sitemap 有效性与覆盖", "seo"),
  19: ("Canonical 一致性", "seo"),
}


def ck(metric, cid, name, score, maximum, observed, advice="", audience="all", status=None, na=False):
    c = check(cid, name, CATS[[x[0] for x in CATS].index(METRICS[metric][1])][0],
              score, maximum, observed, advice, status=status, na=na)
    c["metric"] = metric
    c["metric_name"] = METRICS[metric][0]
    c["audience"] = audience
    return c


def grade(total):
    return audit.grade(total)


# ------------------------------------------------------- 维度一：速度 ----

def metric_lcp(browser, static):
    """LCP 判定。

    headless + CDP 环境有固定启动开销（实测 example.com 也要 1—6 秒），
    LCP 绝对值不可直接套 2.5s 阈值。因此：
      - 有 HTTP 层数据时，用 HTTP 首屏耗时作代理判定（更准、可移植）
      - 浏览器 LCP 只作展示与参考，并注明环境开销
    """
    d = browser.get("desktop", {})
    lcp = d.get("lcp")
    http_ms = (static.get("fetch").total * 1000) if static and static.get("fetch") else None

    if http_ms is not None:
        v = http_ms / 1000
        if v < 2.5: s = 8
        elif v < 4: s = 5
        elif v < 6: s = 2
        else: s = 0
        obs = f"HTTP 首屏 {v:.2f}s（代理判定，合格 <2.5s）"
        if lcp is not None:
            obs += f"；浏览器 LCP {lcp/1000:.2f}s（含 headless 固定开销，仅参考）"
        return ck(1, "lcp", "LCP 最大内容绘制", s, 8, obs,
                  "压缩首屏主图、减少渲染阻塞 CSS/JS、启用 CDN 与页面缓存。")

    if d.get("available") and lcp is not None:
        v = lcp / 1000
        s = 8 if v < 2.5 else (5 if v < 4 else (2 if v < 6 else 0))
        return ck(1, "lcp", "LCP 最大内容绘制", s, 8,
                  f"浏览器 LCP {v:.2f}s（含 headless 开销，判定偏保守）",
                  "优先压缩首屏主图与渲染阻塞资源。")

    return ck(1, "lcp", "LCP 最大内容绘制", 0, 8,
              "未采集到", "需 Edge 或 HTTP 层数据；LCP 需真实渲染才能测。")


def metric_cls(browser):
    d = browser.get("desktop", {})
    cls = d.get("cls")
    if not d.get("available") or cls is None:
        return ck(2, "cls", "CLS 累积布局偏移", 0, 6,
                  "未采集（云端快速模式无浏览器渲染，已从分母剔除）",
                  "需真实浏览器渲染；检查图片/广告位是否预留尺寸。", na=True)
    if cls < 0.1: s = 6
    elif cls < 0.25: s = 3
    else: s = 0
    return ck(2, "cls", "CLS 累积布局偏移", s, 6,
              f"{cls:.4f}（合格 <0.1）",
              "给图片和嵌入元素显式设置 width/height，避免字体加载导致文字重排。")


def metric_images(home, opts):
    p = home["parser"]
    imgs = [i for i in p.imgs if i.get("src") and not i["src"].startswith("data:")]
    base = home["fetch"].final_url
    # 首屏图：取前 8 张，并发 HEAD 取 Content-Length
    def size_of(u):
        r = fetch(u, timeout=8, method="HEAD")
        if not r.ok: return 0
        try: return int(r.headers.get("content-length", r.size))
        except (TypeError, ValueError): return r.size
    sample = [urljoin(base, i["src"]) for i in imgs[:8]]
    sizes = []
    if sample:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=8) as ex:
            for f in as_completed([ex.submit(size_of, u) for u in sample]):
                try: sizes.append(f.result())
                except Exception: pass
    big = [x for x in sizes if x > 200 * 1024]
    modern = sum(1 for i in imgs if re.search(r'\.(webp|avif)(\?|$)', i["src"], re.I))
    ratio = modern / len(imgs) if imgs else 0

    s1 = 4 if not big else (2 if len(big) <= 2 else 0)
    s2 = 4 if ratio >= 0.5 else (2 if ratio > 0 else 0)
    obs = (f"抽样 {len(sizes)} 张：>200KB {len(big)} 张，"
           f"WebP/AVIF {modern}/{len(imgs)} ({ratio*100:.0f}%)")
    return [ck(3, "img_size", "单图体积 <200KB", s1, 4, obs,
               "大图转 WebP 并按显示尺寸输出，DJPEG 质量 75—85 足够。"),
            ck(3, "img_format", "现代图片格式", s2, 4, obs,
               "优先 WebP/AVIF，同等清晰度体积比 JPEG 小 25—40%。")]


def metric_mobile(browser, home):
    d = browser.get("mobile", {})
    static_ok = bool(home["parser"].viewport)
    if not d.get("available"):
        return ck(4, "mobile", "移动端友好度", 0, 8,
                  f"未采集（无浏览器渲染，已从分母剔除）；静态 viewport={'有' if static_ok else '无'}",
                  "需 Edge 渲染手机视口测横向滚动、字号与点击区密度。", na=True)
    m = d.get("mobile", {})
    overflow = m.get("overflowX", False)
    font_min = m.get("fontMin")
    font_p10 = m.get("fontP10")
    small = m.get("smallTargets", 0)
    total = m.get("targetTotal", 0)
    small_ratio = small / total if total else 1

    s_overflow = 3 if not overflow else 0
    s_font = (3 if (font_p10 and font_p10 >= 14) else
              (2 if (font_p10 and font_p10 >= 12) else (1 if font_p10 else 0)))
    s_target = 2 if small_ratio <= 0.3 else (1 if small_ratio <= 0.5 else 0)
    s = s_overflow + s_font + s_target
    obs = (f"横向滚动={'有' if overflow else '无'}；字号最小 {font_min}px / 10分位 {font_p10}px；"
           f"小点击区 {small}/{total} ({small_ratio*100:.0f}%)")
    return ck(4, "mobile", "移动端友好度", s, 8, obs,
              "消除横向滚动；正文字号≥14px；按钮/链接点击区≥44×44px 或留足间距。")


# ---------------------------------------------------------- 维度二：SEO ----

def metric_tdk(home, pages, opts):
    allp = [("首页", home)] + [(k, pages[k]) for k in pages
                               if pages[k].get("fetch") and pages[k]["fetch"].ok]
    issues = []
    good = 0
    for name, item in allp:
        p = item["parser"]
        t = p.title.strip()
        dsc = p.metas.get("description", "").strip()
        tl, dl = len(t), len(dsc)
        if 48 <= tl <= 62 and 118 <= dl <= 162:
            good += 1
        else:
            issues.append(f"{name}:T{tl}/D{dl}")
    total = len(allp)
    ratio = good / total if total else 0
    s = round(6 * ratio)
    obs = f"{good}/{total} 页达标（Title 48—62 / Desc 118—162）" + (
        "；" + ", ".join(issues[:6]) if issues else "")
    return ck(5, "tdk", "TDK 完整性", s, 6, obs,
              "为每个核心页写独立 Title 与 Description，控制字符数，避免全站复用同一句。")


def metric_headings(home, pages, browser):
    checks = []
    p = home["parser"]
    n1 = len(p.h1)
    s1 = 2 if n1 == 1 else (1 if n1 > 1 else 0)
    checks.append(ck(6, "h1", "H1 唯一性", s1, 2,
                     f"H1 数量 {n1}" + (f"：{p.h1[0][:50]}" if p.h1 else ""),
                     "每页保留唯一 H1。"))

    d = browser.get("desktop", {})
    hs = d.get("ui", {}).get("headings", [])
    if not hs:
        checks.append(ck(6, "h_hierarchy", "H2/H3 不跳级", 0, 2,
                         "未采集（需真实浏览器渲染，已从分母剔除）",
                         "标题层级逐级递进，不要从 H2 直接跳 H4。", na=True))
        return checks
    jump = []
    prev = 0
    for h in hs:
        lv = int(h["tag"][1])
        if prev and lv > prev + 1:
            jump.append(f"{prev}→{lv}")
        prev = lv
    sizes = {}
    for h in hs:
        sizes.setdefault(h["tag"], set()).add(h["size"])
    inconsistent = {k: sorted(v) for k, v in sizes.items() if len(v) > 1}
    s2 = 2 if not jump else (1 if len(jump) <= 2 else 0)
    obs2 = (f"{len(hs)} 个标题，跳级 {len(jump)} 处" +
            (f"（{', '.join(jump[:4])}）" if jump else ""))
    checks.append(ck(6, "h_hierarchy", "H2/H3 不跳级", s2, 2, obs2,
                     "标题层级逐级递进，不要从 H2 直接跳 H4。"))
    return checks


def metric_alt(home, opts):
    p = home["parser"]
    imgs = [i for i in p.imgs if i.get("src") and not i["src"].startswith("data:")]
    with_alt = [i for i in imgs if i.get("alt", "").strip()]
    cover = len(with_alt) / len(imgs) if imgs else 0
    # 关键词判定：alt 里是否含产品/场景词（至少 2 个实词，非纯 logo/空泛词）
    generic = {"image", "img", "photo", "picture", "logo", "icon", "banner", "product", "1", "2"}
    kw = []
    for i in with_alt:
        words = [w for w in re.findall(r'[a-zA-Z]{3,}', i["alt"].lower()) if w not in generic]
        if len(words) >= 2: kw.append(i)
    kwratio = len(kw) / len(imgs) if imgs else 0

    s1 = round(2 * cover)
    s2 = 2 if kwratio >= 0.8 else (1 if kwratio >= 0.5 else 0)
    obs = (f"Alt 覆盖 {len(with_alt)}/{len(imgs)} ({cover*100:.0f}%)；"
           f"含关键词 {len(kw)}/{len(imgs)} ({kwratio*100:.0f}%)")
    return [ck(7, "alt_cover", "Alt 覆盖率", s1, 2, obs,
               "产品图与核心 Banner 的 Alt 必须填写，装饰图可留空。"),
            ck(7, "alt_keyword", "Alt 含关键词", s2, 2, obs,
               "Alt 写成「low voltage pathway light」这类含品类词的短语，不要只写 img1。")]


def metric_infra(home, cert, opts):
    out = []
    base_home = home["fetch"].final_url
    base = f"{urlparse(base_home).scheme}://{urlparse(base_home).netloc}"
    rb = fetch(base + "/robots.txt", timeout=12)
    out.append(ck(8, "robots", "robots.txt", 1 if rb.ok else 0, 1,
                  f"HTTP {rb.status}", "根目录放 robots.txt 并声明 sitemap。"))

    smi = audit.sitemap_info(base_home)
    if smi["ok"]:
        form = (f"索引 {len(smi['children'])} 子图" if smi["index"] else "单文件")
        sm_obs = f"有（{form} / {len(smi['urls'])} 条 URL）"
    else:
        sm_obs = smi["error"]
    out.append(ck(8, "sitemap", "sitemap 文件", 1 if smi["ok"] else 0, 1, sm_obs,
                  "sitemap 允许是 /sitemap.xml、/sitemap-index.xml，或在 robots.txt 里声明；"
                  "不要只认单一文件名。"))

    https_ok = urlparse(base_home).scheme == "https"
    out.append(ck(8, "https", "全站 HTTPS", 2 if https_ok else 0, 2,
                  base_home, "HTTP 301 跳 HTTPS，页面内不留 http:// 资源。"))

    days = cert.get("days_left")
    if not cert.get("verified"):
        s = 0
    elif days is None:
        s = 2
    elif days > 7:
        s = 2
    elif days > 0:
        s = 1
    else:
        s = 0
    obs = (f"{cert.get('not_after','未知')} · 剩余 {days} 天"
           if days is not None else cert.get("error", "未知")[:120])
    out.append(ck(8, "cert", "SSL 证书有效", s, 2, obs,
                  "证书过期会触发浏览器「不安全」警告，需到主机面板重新签发。"))
    return out


def metric_sitemap_health(home, opts):
    """18 sitemap 有效性与覆盖：文件存在≠可用，要抽样确认 URL 都是 200。"""
    smi = audit.sitemap_info(home["fetch"].final_url)
    if not smi["ok"]:
        return ck(18, "sitemap_urls", "sitemap 有效性与覆盖", 0, 4,
                  smi["error"],
                  "先产出 sitemap；Astro/Next 生成的是 sitemap-index.xml，"
                  "要在 robots.txt 里写 Sitemap: 指向它。")

    urls = smi["urls"]
    sample = urls[:8]
    bad = []
    base_home = home["fetch"].final_url
    for u in sample:
        target = audit._rebase(u, base_home)
        r = fetch(target, timeout=8, method="HEAD")
        if not r.ok:
            r = fetch(target, timeout=10)
            if not r.ok:
                bad.append((u, r.status or r.error))

    def _host(u):
        h = (urlparse(u).netloc or "").lower()
        return h[4:] if h.startswith("www.") else h

    # 参照域名优先取首页 canonical：本地/预发评审时站点自己的域名才是正确答案
    canon = (home["parser"].canonical or "").strip()
    ref_host = _host(canon) if canon else _host(base_home)
    hosts = {_host(u) for u in urls if urlparse(u).scheme in ("http", "https")}
    s1 = 1 if len(urls) >= 10 else 0
    s2 = 2 if not bad else (1 if len(bad) <= 1 else 0)
    s3 = 1 if hosts <= {ref_host} else 0

    obs = (f"{len(urls)} 条 URL（{'索引' if smi['index'] else '单文件'}）；"
           f"抽样 {len(sample)} 条，失效 {len(bad)} 条")
    if bad:
        obs += "：" + bad[0][0].split("/")[-1]
    if not s3:
        obs += f"；域名不一致 {sorted(hosts)[:3]}"
    return ck(18, "sitemap_urls", "sitemap 有效性与覆盖", s1 + s2 + s3, 4, obs,
              "sitemap 只放返回 200 的规范 URL，数量应与实际页面数一致，"
              "且不要混用 www 与非 www——否则会被当成两套站点。")


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def _same_page(canonical, page_url):
    """canonical 是否指向页面自身。

    允许 www/apex 互换（同站收敛不算错），也允许在 localhost/预发上评审时
    忽略主机差异（否则每页都会被误判）；但路径必须一致——/a 与 /a.html
    是两个 URL，这种分歧正是 canonical 与 sitemap 打架的典型原因。
    """
    a, b = urlparse(canonical), urlparse(page_url)
    ha = (a.hostname or "").lower().replace("www.", "")
    hb = (b.hostname or "").lower().replace("www.", "")
    same_host = ha == hb or ha in _LOCAL_HOSTS or hb in _LOCAL_HOSTS
    pa = (a.path or "/").rstrip("/") or "/"
    pb = (b.path or "/").rstrip("/") or "/"
    return same_host and pa == pb


def metric_canonical(home, pages, opts):
    """19 Canonical 一致性：缺失或与自身 URL 不一致，会把权重分散到重复页上。"""
    items = [("首页", home)] + [(k, v) for k, v in pages.items()
                                if v.get("fetch") and v["fetch"].ok]
    items = items[:6]
    good, bad = 0, []
    for name, item in items:
        got = (item["parser"].canonical or "").strip()
        if not got:
            bad.append(f"{name}缺")
        elif _same_page(got, item["fetch"].final_url):
            good += 1
        else:
            bad.append(f"{name}→{urlparse(got).path}")
    total = len(items)
    s = round(4 * good / total) if total else 0
    obs = f"{good}/{total} 页 canonical 自指"
    if bad:
        obs += "；异常：" + ", ".join(bad[:4])
    return ck(19, "canonical", "Canonical 一致性", s, 4, obs,
              "每页输出自指 canonical，并与 sitemap 里的 URL 完全同形"
              "（别一个写 /about、一个写 /about.html）。")


def metric_deadlinks(home, pages, opts):
    """覆盖导航、页脚、产品详情页三类链接。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    base_netloc = urlparse(home["fetch"].final_url).netloc
    buckets = {}

    # 导航：首页前 25 条内链
    nav = []
    for l in home["parser"].links[:25]:
        href = l.get("href", "")
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")): continue
        u = urlparse(urljoin(home["fetch"].final_url, href))
        if u.netloc == base_netloc: nav.append(f"{u.scheme}://{u.netloc}{u.path}")
    buckets["导航"] = list(dict.fromkeys(nav))[:15]

    # 页脚：从 HTML 尾部 15000 字符里抽链接
    tail = home["fetch"].body.decode("utf-8", "replace")[-15000:]
    foot = []
    for href in re.findall(r'href\s*=\s*["\']([^"\']+)', tail, re.I):
        if href.startswith(("#", "mailto:", "tel:", "javascript:")): continue
        u = urlparse(urljoin(home["fetch"].final_url, href))
        if u.netloc == base_netloc: foot.append(f"{u.scheme}://{u.netloc}{u.path}")
    buckets["页脚"] = list(dict.fromkeys(foot))[:15]

    # 产品详情页：取产品列表页前 10 个产品链接
    prod = pages.get("products", {}).get("fetch")
    plinks = []
    if prod and prod.ok:
        pp = parse_page(prod.body)
        for l in pp.links:
            href = l.get("href", "")
            u = urlparse(urljoin(prod.final_url, href))
            if u.netloc == base_netloc and audit.is_product_url(u.path):
                plinks.append(f"{u.scheme}://{u.netloc}{u.path}")
    buckets["产品页"] = list(dict.fromkeys(plinks))[:10]

    all_urls = list(dict.fromkeys(sum(buckets.values(), [])))[:35]

    def probe(u):
        r = fetch(u, timeout=8, method="HEAD")
        return u, r.status, r.error

    bad = []
    if all_urls:
        with ThreadPoolExecutor(max_workers=10) as ex:
            for f in as_completed([ex.submit(probe, u) for u in all_urls]):
                try:
                    u, st, err = f.result()
                    if err or st >= 400: bad.append((u, st or err))
                except Exception: pass

    rate = 1 - len(bad) / len(all_urls) if all_urls else 0
    s = round(5 * rate)
    detail = ", ".join(f"{k} {len(v)}" for k, v in buckets.items())
    obs = (f"抽样 {len(all_urls)} 条（{detail}），失效 {len(bad)} 条" +
           ("：" + bad[0][0].split("/")[-1] if bad else ""))
    return ck(9, "deadlinks", "死链检测", s, 5, obs,
              "巡检导航、页脚与产品详情页链接；下架产品做 301 而不是直接删。")


# ---------------------------------------------------------- 维度三：风格 ----

def metric_colors(home, pages, browser):
    p = home["parser"]
    text = home["fetch"].body.decode("utf-8", "replace")
    ignore = {"#fff", "#ffffff", "#000", "#000000", "#333", "#666",
              "#999", "#ccc", "#eee", "#f5f5f5"}
    colors = [c.lower() for c in re.findall(r'#(?:[0-9a-f]{6}|[0-9a-f]{3})\b', text, re.I)
              if c.lower() not in ignore]
    cnt = Counter(colors)
    total = sum(cnt.values()) or 1
    top3 = cnt.most_common(3)
    top3share = sum(v for _, v in top3) / total

    d = browser.get("desktop", {})
    btn_radius = d.get("ui", {}).get("btnRadius", [])
    # CTA 色：从含 btn/button/cta 的元素内联样式或邻近 CSS 里找
    cta = set()
    for m in re.finditer(r'(?:btn|button|cta)[^{}]{0,120}\{([^}]*)\}', text, re.I):
        for c in re.findall(r'#[0-9a-f]{6}\b|#[0-9a-f]{3}\b', m.group(1), re.I):
            cta.add(c.lower())
    cta |= set(r for r in btn_radius if r.startswith("#"))

    s1 = 3 if top3share >= 0.6 else (2 if top3share >= 0.4 else (1 if top3share > 0 else 0))
    s2 = 3 if len(cta) <= 2 else (2 if len(cta) <= 4 else (1 if cta else 0))
    obs = (f"Top3 色占 {top3share*100:.0f}% ("
           + ", ".join(f"{c}×{n}" for c, n in top3[:3]) + ")；CTA 色 " + str(len(cta)) + " 种")
    return [ck(10, "color_system", "主辅色 60-30-10", s1, 3, obs,
               "把主色/辅色/强调色收敛成 CSS 变量，避免每页散写色值。"),
            ck(10, "cta_color", "CTA 按钮色统一", s2, 3, obs,
               "所有购买/询价按钮用同一种强调色，别混用蓝绿橙。")]


def metric_fonts(home, pages, browser):
    fam = set()
    for item in [home] + [pages[k] for k in pages if pages.get(k, {}).get("fetch")]:
        text = item["fetch"].body.decode("utf-8", "replace")
        for decl in re.findall(r'font-family\s*:\s*([^;}"\']+)', text, re.I):
            first = decl.strip().split(",")[0].strip().strip('"\'')
            if first: fam.add(first.lower())
    s1 = 4 if len(fam) <= 2 else (3 if len(fam) <= 4 else (1 if len(fam) <= 6 else 0))

    d = browser.get("desktop", {})
    hs = d.get("ui", {}).get("headings", [])
    sizes = {}
    for h in hs:
        sizes.setdefault(h["tag"], set()).add(h["size"])
    inconsistent = {k: sorted(v) for k, v in sizes.items() if len(v) > 1}
    s2 = 2 if not inconsistent else (1 if len(inconsistent) == 1 else 0)
    obs = (f"{len(fam)} 种字体：" + ", ".join(sorted(fam)[:5]) +
           "；同级标题字号不一致：" + (str(inconsistent) if inconsistent else "无"))
    return [ck(11, "font_family", "字体种类收敛", s1, 4, obs,
               "标题+正文控制在 2 种字体内。"),
            ck(11, "font_size", "同级字号行距一致", s2, 2, obs,
               "同一级标题在各页保持相同字号与行高，写成 CSS 类复用。",
               na=not hs)]


def metric_ui(browser):
    d = browser.get("desktop", {})
    ui = d.get("ui", {})
    if not d.get("available"):
        return ck(12, "ui", "UI 组件统一性", 0, 6,
                  "未采集（云端快速模式无浏览器渲染，已从分母剔除）",
                  "需 Edge 测按钮圆角/边框、卡片比例与图片拉伸。", na=True)

    radius = ui.get("btnRadius", [])
    border = ui.get("btnBorder", [])
    ratios = ui.get("cardRatios", {})
    natural = ui.get("imgNatural", [])
    rendered = ui.get("imgRendered", [])

    s1 = 3 if len(radius) <= 2 else (2 if len(radius) <= 4 else (1 if radius else 0))
    s2 = 1 if len(border) <= 2 else 0
    vals = []
    for arr in ratios.values(): vals.extend(arr)
    spread = (max(vals) - min(vals)) if vals else 9
    s3 = 2 if spread <= 0.05 else (1 if spread <= 0.15 else 0)

    stretch = 0
    for n, r in zip(natural, rendered):
        if n and r and abs(n - r) > 0.12: stretch += 1
    s4 = 0 if stretch == 0 else (1 if stretch <= 1 else 0)
    # 总上限 6：s1(3)+s2(1)+s3(2) = 6；图片拉伸作为扣分项并入 s3
    s3 = max(0, s3 - (1 if stretch > 1 else 0))

    obs = (f"按钮圆角 {len(radius)} 种 {radius[:4]}；边框 {len(border)} 种；"
           f"卡片比例 {vals[:4]}；图片拉伸 {stretch}/{len(natural)}")
    return ck(12, "ui", "UI 组件统一性", s1 + s2 + s3, 6, obs,
              "统一按钮圆角与边框；产品卡固定 1:1 或 4:5；图片用 object-fit:cover 防拉伸。")


def metric_lang(home, pages, opts):
    allp = [("首页", home)] + [(k, pages[k]) for k in pages
                               if pages[k].get("fetch") and pages[k]["fetch"].ok]
    zh = []
    zh_total = 0
    chars_total = 0
    for name, item in allp:
        t = " ".join(item["parser"].texts)
        n = len(re.findall(r'[\u4e00-\u9fff]', t))
        chars_total += len(re.sub(r"\s+", "", t))
        zh_total += n
        if n:
            zh.append((name, n))
    want = opts.lang.lower()
    if want.startswith("en"):
        # 用比例而不是绝对字数：17 个中文出现在几千字符的英文站里是术语，
        # 不是“语言不纯”；旧版按绝对字数判会误伤 “营业执照（business licence）” 这类写法。
        ratio = zh_total / chars_total if chars_total else 0
        if zh_total == 0 or ratio < 0.005:
            s = 4
        elif ratio < 0.02:
            s = 2
        else:
            s = 0
        obs = (f"中文 {zh_total} 字 / {chars_total} 字符（{ratio*100:.2f}%）"
               + ("：" + ", ".join(f"{n}×{c}" for n, c in zh[:5]) if zh else ""))
        advice = "面向欧美的站正文须全英文；残留多来自主题默认文案或旧稿。"
    else:
        s = 4
        obs = "按目标语言跳过"
        advice = ""
    return ck(13, "lang", "语言本地化纯度", s, 4, obs, advice)


# ---------------------------------------------------------- 维度四：转化 ----

def metric_conversion(home, pages, opts):
    """14 转化路径：B2C 与 B2B 两套口径。"""
    prod = pages.get("products", {}).get("fetch")
    p = prod and prod.ok and parse_page(prod.body) or home["parser"]
    text = (prod.body if prod and prod.ok else home["fetch"].body).decode("utf-8", "replace")
    ptext = " ".join(p.texts) + " " + text
    base = (prod.final_url if prod and prod.ok else home["fetch"].final_url)
    first_prod = None
    for l in p.links:
        u = urlparse(urljoin(base, l.get("href", "")))
        if audit.is_product_url(u.path):
            first_prod = f"{u.scheme}://{u.netloc}{u.path}"
            break
    # 列表页本身可能不含产品链接（JS 渲染/懒加载），退回 sitemap 里找一个详情页
    if not first_prod:
        for su in audit.sitemap_info(home["fetch"].final_url)["urls"]:
            if audit.is_product_url(su):
                first_prod = su
                break
    detail = None
    if first_prod:
        dr = fetch(first_prod, timeout=opts.timeout)
        if dr.ok:
            detail = (dr.body.decode("utf-8", "replace"), " ".join(parse_page(dr.body).texts))
    dtext = (detail[0] + " " + detail[1]) if detail else ptext

    # B2C：主图 + 价格 + 规格 + 加购按钮 + 物流退换
    has_img = bool(p.imgs)
    has_price = bool(re.search(r'(?:\$|USD|€|£)\s?\d|\bprice\b', dtext, re.I))
    has_spec = bool(re.search(r'\b(size|spec|color|model|variant|sku)\b', dtext, re.I))
    has_cart = bool(re.search(r'add to cart|buy now|add to basket|checkout', dtext, re.I))
    has_ship = bool(re.search(r'shipping|delivery|return|refund|warranty', dtext, re.I))
    b2c = sum([has_img, has_price, has_spec, has_cart, has_ship])
    obs_b2c = (f"主图={'有' if has_img else '无'} 价格={'有' if has_price else '无'} "
               f"规格={'有' if has_spec else '无'} 加购={'有' if has_cart else '无'} "
               f"物流退换={'有' if has_ship else '无'}")
    # B2B：询价按钮 + 规格 + 交期/物流 + 主图 + 联系方式
    has_inquiry = bool(re.search(r'inquir|quote|request a quote|send message|contact us', dtext, re.I))
    has_lead = bool(re.search(r'lead time|delivery time|MOQ|minimum order|shipping', dtext, re.I))
    has_contact = bool(re.search(r'mailto:|wa\.me|whatsapp|\+\d[\d\s-]{7,}', dtext, re.I))
    b2b = sum([has_img, has_inquiry, has_spec, has_lead, has_contact])
    obs_b2b = (f"主图={'有' if has_img else '无'} 询价={'有' if has_inquiry else '无'} "
               f"规格={'有' if has_spec else '无'} 交期MOQ={'有' if has_lead else '无'} "
               f"联系={'有' if has_contact else '无'}")

    return [
        ck(14, "conversion_b2c", "转化路径 · B2C", round(8 * b2c / 5), 8, obs_b2c,
           "电商站产品页首屏需含高清主图、价格、规格选择、醒目加购按钮与物流退换简述。",
           audience="b2c"),
        ck(14, "conversion_b2b", "转化路径 · B2B", round(8 * b2b / 5), 8, obs_b2b,
           "询盘站产品页首屏需含高清主图、醒目询价按钮、规格、交期/MOQ 与直接联系方式。",
           audience="b2b"),
    ]


def metric_trust(home, pages, opts):
    """15 信任背书：静态可查 Reviews / 支付 / 社媒 / 联系方式；B2B 换资质背书。"""
    text = audit.fulltext_all(home, pages)
    has_review = bool(re.search(r'\breviews?\b|testimonial|customer (feedback|rating)|\d+\.\d\s*/\s*5', text, re.I))
    has_pay = bool(re.search(r'visa|mastercard|paypal|amex|alipay|western union|\bT/?T\b', text, re.I))
    has_social = bool(re.search(r'facebook\.com|instagram\.com|linkedin\.com|youtube\.com|twitter\.com|x\.com/', text, re.I))
    has_contact = bool(re.search(r'mailto:|wa\.me|whatsapp|\+\d[\d\s-]{7,}', text, re.I))
    has_addr = bool(re.search(r'\baddress\b|\bRM\d|street|avenue|district|road\b', text, re.I))

    # B2C 口径
    b2c = sum([has_review, has_pay, has_social, has_contact, has_addr])
    obs_b2c = (f"评价={'有' if has_review else '无'} 支付图标={'有' if has_pay else '无'} "
               f"社媒={'有' if has_social else '无'} 联系={'有' if has_contact else '否'} "
               f"地址={'有' if has_addr else '无'}")
    # B2B 口径：资质/认证/案例/对公/联系（替换电商的支付图标与 C 端评价）
    # 行业认证按 UL/ETL/CE/ISO 四大类检测，覆盖欧美买家最常索要的证书。
    has_cert = bool(re.search(
        r'\bISO\s?9001|\bCE\b|\bROHS\b|\bUL\b|\bETL\b|certificat|compliance|certified',
        text, re.I))
    has_case = bool(re.search(r'\bcases?\b|project gallery|our clients|success stor|portfolio', text, re.I))
    has_company = bool(re.search(r'\bCo\.,?\s?Ltd|\bInc\b|\bLLC\b|company profile|about us', text, re.I))
    b2b = sum([has_cert, has_case, has_company, has_contact, has_addr])
    obs_b2b = (f"资质认证={'有' if has_cert else '无'} 案例客户={'有' if has_case else '无'} "
               f"公司主体={'有' if has_company else '无'} 联系={'有' if has_contact else '否'} "
               f"地址={'有' if has_addr else '无'}")
    return [
        ck(15, "trust_b2c", "信任背书 · B2C", round(7 * b2c / 5), 7, obs_b2c,
           "补真实客户评价、支付图标（Visa/Mastercard/PayPal）、社媒链接与实体地址。",
           audience="b2c"),
        ck(15, "trust_b2b", "信任背书 · B2B", round(7 * b2b / 5), 7, obs_b2b,
           "B2B 买家看资质认证（ISO/CE/RoHS）、项目案例、公司主体、对公联系方式与地址。",
           audience="b2b"),
    ]


def metric_policies(home, pages, opts):
    """16 四大政策页面：必须真有链接且真能打开。

    旧版对整页正文做正则，页脚随便一句 "shipping" 就算有 Shipping Policy，
    是典型的假阳性；这里改成「页脚/正文里有链接 → 实际请求一次 → 200 才算」。
    """
    base = home["fetch"].final_url
    p = home["parser"]
    patterns = {
        "Privacy Policy": r'privacy[\s_-]?policy|privacy',
        "Terms of Service": r'terms[\s_-]?(of\s?service|and\s?conditions)|\bterms\b',
        "Shipping Policy": r'shipping[\s_-]?policy|delivery[\s_-]?policy',
        "Refund Policy": r'refund[\s_-]?policy|return[\s_-]?policy|returns?\s?&\s?refund',
    }
    found, broken = {}, []
    for name, pat in patterns.items():
        target = None
        for l in p.links:
            href = l.get("href", "")
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            if re.search(pat, (l.get("text", "") + " " + href), re.I):
                target = urljoin(base, href)
                break
        ok = False
        if target:
            r = fetch(target, timeout=10)
            ok = bool(r.ok and not r.error)
            if not ok:
                broken.append(name)
        found[name] = ok
    s = round(10 * sum(found.values()) / 4)
    obs = "；".join(f"{k}={'有' if v else '无'}" for k, v in found.items())
    if broken:
        obs += "（链接存在但打不开：" + ", ".join(broken) + "）"
    return ck(16, "policies", "四大政策页面", s, 10, obs,
              "页脚补齐 Privacy Policy / Terms of Service / Shipping Policy / Refund Policy，"
              "并且每个链接都要能打开；只写文字不算。")


def metric_email_domain(home, pages, opts):
    """17 企业邮箱域名一致性（B2B 专属）。

    海外买家判断「这是不是正规供应商」的关键信号：
    邮箱域名是否与网站主域名一致。用 gmail/qq/163 等免费邮箱
    做唯一联系邮箱会显著削弱询盘信任。
    """
    text = audit.fulltext_all(home, pages)
    emails = re.findall(r'[\w.+-]+@([\w.-]+\.[A-Za-z]{2,})', text)
    domains = [d.lower() for d in emails]

    site_host = urlparse(home["fetch"].final_url).hostname or ""
    site_host = site_host.lower()
    # 本地/预发评审时 localhost 不是真实域名，改以首页 canonical 的主机为准
    canon_host = (urlparse((home["parser"].canonical or "").strip()).hostname or "")
    if canon_host and canon_host.lower() not in _LOCAL_HOSTS:
        site_host = canon_host.lower()
    # 取主域名：去掉 www. 及二级前缀，取最后两段
    parts = [p for p in site_host.split(".") if p]
    site_root = ".".join(parts[-2:]) if len(parts) >= 2 else site_host

    free_mail = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com",
                 "live.com", "aol.com", "icloud.com", "qq.com", "163.com",
                 "126.com", "sina.com", "sohu.com", "foxmail.com", "139.com",
                 "yandex.com", "mail.ru", "protonmail.com"}

    if not domains:
        return ck(17, "email_domain", "企业邮箱域名一致性", 0, 4,
                  "未找到任何邮箱地址",
                  "B2B 询盘站需在页脚/Contact 页留企业邮箱，且域名与官网一致。",
                  audience="b2b")

    unique = list(dict.fromkeys(domains))
    matched = [d for d in unique if d == site_root or d.endswith("." + site_root)]
    free_used = [d for d in unique if d in free_mail]
    other = [d for d in unique if d not in matched and d not in free_mail]

    if matched:
        s = 4
    elif not free_used:
        s = 2  # 用了企业邮箱但与官网不同域，可能是集团/母公司地址
    else:
        s = 0  # 只有免费邮箱

    obs = (f"站点主域 {site_root}；邮箱域名 {len(unique)} 个："
           + ", ".join(unique[:6])
           + (f"；同域 {len(matched)}" if matched else "")
           + (f"；免费邮箱 {len(free_used)}" if free_used else ""))
    return ck(17, "email_domain", "企业邮箱域名一致性", s, 4, obs,
              "把 sales@/info@ 换成与官网同域的企业邮箱；"
              "若必须用 gmail，至少同时在官网留一个同域邮箱。",
              audience="b2b")


# --------------------------------------------------------------- 汇总 ----

def build_checks(home, pages, cert, browser, opts):
    checks = []
    checks.append(metric_lcp(browser, home))
    checks.append(metric_cls(browser))
    checks += metric_images(home, opts)
    checks.append(metric_mobile(browser, home))
    checks.append(metric_tdk(home, pages, opts))
    checks += metric_headings(home, pages, browser)
    checks += metric_alt(home, opts)
    checks += metric_infra(home, cert, opts)
    checks.append(metric_sitemap_health(home, opts))
    checks.append(metric_canonical(home, pages, opts))
    checks.append(metric_deadlinks(home, pages, opts))
    checks += metric_colors(home, pages, browser)
    checks += metric_fonts(home, pages, browser)
    checks.append(metric_ui(browser))
    checks.append(metric_lang(home, pages, opts))
    checks += metric_conversion(home, pages, opts)
    checks += metric_trust(home, pages, opts)
    checks.append(metric_policies(home, pages, opts))
    checks.append(metric_email_domain(home, pages, opts))
    return checks


def summarize(checks, audience):
    """按口径汇总：audience 为 b2c 或 b2b。

    未采集（na）的检查不参与分母：云端快速模式没有浏览器内核，
    CLS / 移动端 / UI 等渲染类指标测不了，把它们按 0 分算会把总分
    白白拉低十几分。所以按「已采集项的权重和」归一化回 100 分制。
    """
    scores = {}
    active_weight = 0
    for key, name, weight in CATS:
        items = [c for c in checks if c["cat"] == key and c["audience"] in ("all", audience)]
        measured = [c for c in items if not c.get("na")]
        got = sum(c["score"] for c in measured)
        mx = sum(c["max"] for c in measured)
        if mx:
            active_weight += weight
            scores[key] = {"name": name, "weight": weight, "score": got, "max": mx,
                           "percent": round(got / mx * 100),
                           "weighted": round(got / mx * weight, 1),
                           "measured": len(measured),
                           "na": len(items) - len(measured)}
        else:
            scores[key] = {"name": name, "weight": weight, "score": 0, "max": 0,
                           "percent": 0, "weighted": 0.0,
                           "measured": 0, "na": len(items)}
    raw = sum(v["weighted"] for v in scores.values())
    total = round(raw / active_weight * 100, 1) if active_weight else 0.0
    g, gn = grade(total)
    na_total = sum(v["na"] for v in scores.values())
    return {"total": total, "grade": g, "grade_name": gn, "scores": scores,
            "na_checks": na_total, "active_weight": active_weight}
