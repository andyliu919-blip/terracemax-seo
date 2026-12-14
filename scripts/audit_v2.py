#!/usr/bin/env python3
"""独立站健康诊断 v2 — 四维权重 + B2C/B2B 双口径。

用法：
    python audit_v2.py https://sunscene.net --old-brand GOODSMANN --out report_v2.html
    python audit_v2.py https://example.com --no-browser --json raw.json
"""

import argparse
import json
import sys
import time
from datetime import datetime

import audit
import browser_probe
import metrics_v2 as mv
from audit import fetch, parse_page, discover_pages, check_cert


def run(url, opts):
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    started = datetime.now().isoformat(timespec="seconds")

    print(f"[1/5] 抓取首页 {url} ...", file=sys.stderr)
    hr = fetch(url, timeout=opts.timeout)
    hp = parse_page(hr.body)
    home = {"fetch": hr, "parser": hp}

    print("[2/5] 检查 SSL 证书 ...", file=sys.stderr)
    host = audit.urlparse(url).hostname
    cert = (check_cert(host, timeout=opts.timeout)
            if audit.urlparse(hr.final_url).scheme == "https"
            else {"host": host, "verified": False, "not_after": "",
                  "days_left": None, "error": "未启用 HTTPS"})

    print("[3/5] 发现主要页面（导航 + sitemap 分层抽样）...", file=sys.stderr)
    found = discover_pages(hp, hr.final_url)
    pages = {}
    for key, u in found.items():
        r = fetch(u, timeout=opts.timeout)
        pages[key] = {"fetch": r, "parser": parse_page(r.body)}
        print(f"  {key:9} {r.status} {u}", file=sys.stderr)

    # 导航只覆盖顶层页面；深层的产品/文章/工厂页从 sitemap 里按类型抽样补齐，
    # 让 TDK / Alt / 语言纯度这些逐页指标有真实分母。
    smi = audit.sitemap_info(hr.final_url)
    extra = audit.pick_sample_pages(smi["urls"], list(found.values()),
                                    limit=max(0, opts.max_pages - len(pages)),
                                    base=hr.final_url)
    for label, u in extra:
        r = fetch(audit._rebase(u, hr.final_url), timeout=opts.timeout)
        pages[label] = {"fetch": r, "parser": parse_page(r.body)}
        print(f"  {label:9} {r.status} {u}", file=sys.stderr)
    if smi["ok"]:
        print(f"  sitemap: {len(smi['urls'])} 条 URL，"
              f"{'索引' if smi['index'] else '单文件'}，补样 {len(extra)} 页",
              file=sys.stderr)

    browser = {}
    if not opts.no_browser:
        print("[4/5] 浏览器层采集（LCP/CLS/移动端/UI，桌面+手机并发）...", file=sys.stderr)
        from concurrent.futures import ThreadPoolExecutor, as_completed
        def _probe(mode):
            t0 = time.time()
            data = browser_probe.probe(hr.final_url, timeout=opts.timeout,
                                       wait=opts.wait, mobile=(mode == "mobile"))
            return mode, data, time.time() - t0
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures = [ex.submit(_probe, m) for m in ("desktop", "mobile")]
            for fut in as_completed(futures):
                mode, data, elapsed = fut.result()
                browser[mode] = data
                print(f"  {mode:8} {'OK' if data.get('available') else 'FAIL'} "
                      f"({elapsed:.1f}s) LCP={data.get('lcp')} CLS={data.get('cls')}",
                      file=sys.stderr)
    else:
        print("[4/5] 跳过浏览器层（--no-browser）", file=sys.stderr)
        browser = {"desktop": {"available": False}, "mobile": {"available": False}}

    print("[5/5] 计算四维指标 ...", file=sys.stderr)
    checks = mv.build_checks(home, pages, cert, browser, opts)
    b2c = mv.summarize(checks, "b2c")
    b2b = mv.summarize(checks, "b2b")

    return {
        "url": url, "final_url": hr.final_url, "host": host,
        "started": started, "cert": cert, "browser": browser,
        "home_status": hr.status, "home_error": hr.error,
        "pages": {k: {"url": v["fetch"].final_url, "status": v["fetch"].status}
                  for k, v in pages.items()},
        "checks": checks, "b2c": b2c, "b2b": b2b,
        "meta": {"ttfb_ms": round(hr.ttfb * 1000),
                 "total_ms": round(hr.total * 1000),
                 "html_kb": round(hr.size / 1024),
                 "server": hr.headers.get("server", ""),
                 "encoding": hr.headers.get("content-encoding", "")},
        "version": "2.0",
    }


def main():
    ap = argparse.ArgumentParser(description="独立站健康诊断 v2（四维 + 双口径）")
    ap.add_argument("url", help="要诊断的网址")
    ap.add_argument("--out", default="", help="输出 HTML 报告路径")
    ap.add_argument("--json", default="", help="输出原始 JSON")
    ap.add_argument("--old-brand", action="append", default=[], help="旧品牌名，可重复")
    ap.add_argument("--lang", default="en", help="目标语言")
    ap.add_argument("--timeout", type=int, default=15, help="单请求超时秒数")
    ap.add_argument("--wait", type=float, default=1.5, help="浏览器页面加载等待秒数")
    ap.add_argument("--no-browser", action="store_true", help="跳过浏览器层（更快但未采集 LCP/CLS/UI）")
    ap.add_argument("--max-pages", type=int, default=12, help="最多抓取的页面数（含 sitemap 抽样）")
    opts = ap.parse_args()

    result = run(opts.url, opts)
    print(json.dumps({
        "B2C": {"total": result["b2c"]["total"], "grade": result["b2c"]["grade"]},
        "B2B": {"total": result["b2b"]["total"], "grade": result["b2b"]["grade"]},
        "dims": {k: result["b2c"]["scores"][k]["percent"] for k in result["b2c"]["scores"]},
    }, ensure_ascii=False))

    if opts.json:
        with open(opts.json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    if opts.out:
        import report_v2
        report_v2.render(result, opts.out)
        print(f"报告已生成：{opts.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
