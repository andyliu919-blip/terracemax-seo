#!/usr/bin/env python3
"""v2 报告：四维雷达 + B2C/B2B 双口径 + 16 条指标明细。"""

import html
import math

STATUS_LABEL = {"pass": "通过", "warn": "部分", "fail": "未通过", "na": "未采集"}
GRADE_COLOR = {"A": "#2e7d4f", "B": "#5b8c3a", "C": "#c98a1e", "D": "#d2691e", "E": "#c0392b"}
AUDIENCE_LABEL = {"all": "通用", "b2c": "B2C", "b2b": "B2B"}


def esc(s):
    return html.escape(str(s or ""))


def radar_svg(scores, scores2=None):
    keys = list(scores.keys())
    n = len(keys)
    labels = [scores[k]["name"] for k in keys]
    vals1 = [scores[k]["percent"] / 100 for k in keys]
    vals2 = [scores2[k]["percent"] / 100 for k in keys] if scores2 else None
    cx, cy, R = 170, 150, 100

    def pt(i, r):
        a = -math.pi / 2 + 2 * math.pi * i / n
        return cx + r * math.cos(a), cy + r * math.sin(a)

    parts = []
    for ring in (0.25, 0.5, 0.75, 1.0):
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, R * ring) for i in range(n)))
        parts.append(f'<polygon points="{poly}" fill="none" stroke="#dfe5ec" stroke-width="1"/>')
    for i in range(n):
        x, y = pt(i, R)
        parts.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="#e6ebf1"/>')

    def polygon(vals, color, fill):
        p = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, R * v) for i, v in enumerate(vals)))
        dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"/>'
                       for x, y in (pt(i, R * v) for i, v in enumerate(vals)))
        return (f'<polygon points="{p}" fill="{fill}" stroke="{color}" stroke-width="2"/>{dots}')

    if vals2:
        parts.append(polygon(vals2, "#d2691e", "rgba(210,105,30,.10)"))
    parts.append(polygon(vals1, "#1f487c", "rgba(31,72,124,.16)"))

    for i, label in enumerate(labels):
        x, y = pt(i, R + 26)
        anchor = "middle"
        if x < cx - 10: anchor = "end"
        elif x > cx + 10: anchor = "start"
        parts.append(f'<text x="{x:.1f}" y="{y+4:.1f}" text-anchor="{anchor}" '
                     f'font-size="11" fill="#5b6b7c">{esc(label)}</text>')
    return f'<svg viewBox="0 0 340 310" width="100%" style="max-width:340px">{"".join(parts)}</svg>'


def score_card(v, label, sub):
    g = v["grade"]
    c = GRADE_COLOR.get(g, "#1f487c")
    return f'''
    <div class="scorecard">
      <div class="sc-label">{esc(label)}</div>
      <div class="sc-num" style="color:{c}">{v['total']}</div>
      <div class="sc-grade" style="background:{c}">{g} · {esc(v['grade_name'])}</div>
      <div class="sc-sub">{esc(sub)}</div>
    </div>'''


def dim_table(s1, s2):
    rows = []
    for k in s1:
        a, b = s1[k], s2[k]
        a_pct = f"{a['percent']}%" if a.get("max") else "—"
        b_pct = f"{b['percent']}%" if b.get("max") else "—"
        a_sc = f"{a['weighted']}/{a['weight']}" if a.get("max") else "未采集"
        b_sc = f"{b['weighted']}/{b['weight']}" if b.get("max") else "未采集"
        rows.append(f'''
        <tr>
          <td>{esc(a['name'])}</td>
          <td class="num">{a_pct}</td>
          <td class="num">{a_sc}</td>
          <td class="num">{b_pct}</td>
          <td class="num">{b_sc}</td>
        </tr>''')
    return "".join(rows)


def check_rows(checks):
    order = {"fail": 0, "warn": 1, "pass": 2}
    items = sorted(checks, key=lambda x: (x["metric"],
                                          order.get(x["status"], 3),
                                          -(x["max"] - x["score"])))
    rows = []
    for c in items:
        st = c["status"]
        aud = c.get("audience", "all")
        aud_tag = (f'<span class="aud {aud}">{AUDIENCE_LABEL.get(aud, aud)}</span>'
                   if aud != "all" else "")
        detail = ""
        if c["observed"]:
            detail += f'<div class="obs">{esc(c["observed"])}</div>'
        if c["advice"] and st != "pass":
            detail += f'<div class="advice">建议：{esc(c["advice"])}</div>'
        rows.append(f'''
        <tr class="row-{st}">
          <td class="num">{c['metric']:02d}</td>
          <td><strong>{esc(c['metric_name'])}</strong><div class="subname">{esc(c['name'])}</div></td>
          <td>{aud_tag}</td>
          <td><span class="pill {st}">{STATUS_LABEL.get(st, st)}</span></td>
          <td><div class="answer">{esc(c['observed'][:120])}</div>{detail}</td>
          <td class="num">{'—' if c.get('na') else f"{c['score']}/{c['max']}"}</td>
        </tr>''')
    return "".join(rows)


def priority_list(checks):
    fails = [c for c in checks if c["status"] == "fail"]
    order = {id: 0 for id in ("cert", "lcp", "conversion_b2c", "conversion_b2b",
                              "policies", "oldbrand", "lang", "deadlinks",
                              "email_domain")}
    fails.sort(key=lambda c: (order.get(c["id"], 5), -(c["max"] - c["score"])))
    items = []
    for c in fails[:10]:
        items.append(f'<li><strong>{esc(c["metric_name"])}</strong>（{esc(c["name"])}，'
                     f'-{c["max"]-c["score"]} 分）：{esc(c["observed"][:90])}</li>')
    return "".join(items) or "<li>未发现严重缺项。</li>"


# 每日一言：按中国时区取星期，只读索引，不修改列表（避免 Streamlit 重跑时错位）
from datetime import datetime
try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("Asia/Shanghai")
except Exception:
    from datetime import timedelta, timezone
    _TZ = timezone(timedelta(hours=8))

DAILY_VIBES = [
    ("周一 · 开局", "把首页 TDK 写准，是收录的第一步。"),
    ("周二 · 打磨", "一张好主图，胜过十句形容词。"),
    ("周三 · Trust", "买家看资质，就像你看评价。"),
    ("周四 · 速度", "慢一秒，询盘就少一截。"),
    ("周五 · 收口", "页脚四个政策页，一个都别少。"),
    ("周六 · 复盘", "企业邮箱和官网同域，是免费的信任。"),
    ("周日 · 蓄力", "把今天改的一处，变成明天的常量。"),
]


def daily_vibe_block():
    idx = datetime.now(_TZ).weekday()  # 周一=0 ... 周日=6
    day, quote = DAILY_VIBES[idx]
    return f'''<div class="vibe">
  <div class="vibe-day">✨ {esc(day)}</div>
  <div class="vibe-quote">{esc(quote)}</div>
  <div class="vibe-foot">每天都有新气象 · 祝您的外贸事业蒸蒸日上，订单源源不断</div>
</div>'''


def issue_pass_blocks(checks):
    """把检查结果拆成「需要改进」与「表现良好」两栏。"""
    issues = [c for c in checks if c["status"] in ("fail", "warn")]
    passes = [c for c in checks if c["status"] == "pass"]

    # 问题项：扣分多的排前面；良好项：按指标编号
    issues.sort(key=lambda c: (0 if c["status"] == "fail" else 1,
                               -(c["max"] - c["score"])))
    passes.sort(key=lambda c: c["metric"])

    def row(c, good=False):
        aud = c.get("audience", "all")
        tag = (f'<span class="aud {aud}">{AUDIENCE_LABEL.get(aud, aud)}</span>'
               if aud != "all" else "")
        if good:
            body = f'{esc(c["observed"][:100])}'
        else:
            body = (f'{esc(c["observed"][:100])}'
                    + (f'<br><span class="advice">→ {esc(c["advice"][:80])}</span>'
                       if c["advice"] else ""))
        return (f'<li><strong>{esc(c["metric_name"])}</strong> · {esc(c["name"])} '
                f'{tag}<div class="ip-obs">{body}</div></li>')

    issue_html = "".join(row(c) for c in issues[:12]) or "<li>无</li>"
    pass_html = "".join(row(c, True) for c in passes[:12]) or "<li>无</li>"
    return f'''
<div class="issue-pass">
  <div class="ip-col ip-bad">
    <h3>🔧 需要改进 <span>{len(issues)} 项</span></h3>
    <ul>{issue_html}</ul>
  </div>
  <div class="ip-col ip-good">
    <h3>🏆 表现良好 <span>{len(passes)} 项</span></h3>
    <ul>{pass_html}</ul>
  </div>
</div>'''


def render(result, path):
    b2c, b2b = result["b2c"], result["b2b"]
    n_metrics = len({c["metric"] for c in result["checks"] if c.get("metric")}) or 19
    cert = result.get("cert", {})
    meta = result.get("meta", {})
    days = cert.get("days_left")
    cert_ok = bool(cert.get("verified"))
    cert_desc = cert.get("not_after", cert.get("error", "未知"))
    if days is not None:
        cert_desc += f" · {'剩余 ' + str(days) + ' 天' if days > 0 else '已过期 ' + str(-days) + ' 天'}"

    browser = result.get("browser", {})
    bstat = []
    for mode in ("desktop", "mobile"):
        d = browser.get(mode, {})
        lcp = d.get("lcp")
        bstat.append(f'{mode}: {"OK" if d.get("available") else "FAIL"} '
                     + (f'LCP {lcp/1000:.2f}s' if lcp else ''))

    na_count = sum(1 for c in result["checks"] if c.get("na"))
    na_note = ""
    if na_count:
        na_note = (f'<div class="na-note">快速模式：{na_count} 项需真实浏览器渲染的检查'
                   '（CLS 布局偏移 / 移动端友好度 / UI 组件一致性 / 标题字号）本次未采集，'
                   '已从分母剔除，总分按已采集项归一化，可与完整诊断横向比较。</div>')

    doc = f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>独立站健康诊断 v2 · {esc(result['host'])}</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#f4f6f9;color:#1d2b3a;font:14px/1.65 -apple-system,"Segoe UI",Roboto,"Microsoft YaHei",sans-serif}}
.wrap{{max-width:1120px;margin:0 auto;padding:30px 20px 64px}}
header{{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap;margin-bottom:20px}}
h1{{font-size:22px;margin:0 0 4px;color:#16345a}}
.sub{{color:#708096;font-size:13px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:22px;margin-bottom:18px}}
.dual{{display:grid;grid-template-columns:1fr 1fr 260px;gap:20px;align-items:center}}
.scorecard{{text-align:center;border:1px solid #e8edf3;border-radius:10px;padding:16px}}
.sc-label{{font-size:13px;color:#16345a;font-weight:600}}
.sc-num{{font-size:52px;line-height:1.1;font-weight:700;margin-top:6px}}
.sc-grade{{display:inline-block;margin-top:6px;padding:2px 12px;border-radius:16px;color:#fff;font-size:12px}}
.sc-sub{{font-size:11px;color:#9aa7b5;margin-top:6px}}
.facts{{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}}
.fact{{background:#f2f5f9;border-radius:6px;padding:5px 9px;font-size:11px;color:#42536a}}
.fact b{{color:#16345a}}
.cert{{border-left:4px solid #c0392b}} .cert.ok{{border-left-color:#2e7d4f}}
.cert .t{{font-weight:600;color:#16345a}} .cert .d{{font-size:11px;color:#6b7a8c;word-break:break-all}}
.section-title{{font-size:16px;font-weight:600;color:#16345a;margin:0 0 14px}}
.dims{{display:grid;grid-template-columns:1fr 340px;gap:24px;align-items:start}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th{{text-align:left;color:#7b8a9b;font-weight:500;font-size:12px;padding:8px 10px;border-bottom:1px solid #e6ebf1}}
td{{padding:9px 10px;border-bottom:1px solid #f0f3f7;vertical-align:top}}
td.num{{text-align:center;white-space:nowrap;color:#5b6b7c}}
.pill{{display:inline-block;padding:2px 8px;border-radius:12px;font-size:11px;white-space:nowrap}}
.pill.pass{{background:#e7f4ec;color:#2e7d4f}}
.pill.warn{{background:#fdf3df;color:#a8761a}}
.pill.fail{{background:#fdeaea;color:#c0392b}}
.pill.na{{background:#eef1f5;color:#7b8794}}
.na-note{{background:#f4f7fb;border:1px solid #dbe4f0;border-left:4px solid #7b8794;border-radius:8px;padding:10px 14px;margin:0 0 16px;font-size:12px;color:#54637a;line-height:1.7}}
.aud{{display:inline-block;padding:1px 7px;border-radius:10px;font-size:10px}}
.aud.b2c{{background:#eaf2fb;color:#2e6ba8}} .aud.b2b{{background:#f3ecfa;color:#7b4fa8}}
.subname{{color:#9aa7b5;font-size:11px;margin-top:1px}}
.obs{{color:#8a98a8;font-size:11px;margin-top:3px;word-break:break-all}}
.answer{{color:#42536a;font-size:12px;max-width:260px}}
.advice{{color:#2e6ba8;font-size:11px;margin-top:3px}}
.prio{{background:#fff8f2;border:1px solid #f3dfc8;border-radius:10px;padding:14px 18px;margin-bottom:18px}}
.prio ol{{margin:6px 0 0;padding-left:20px}} .prio li{{margin:4px 0;font-size:12px}}
.legend{{font-size:11px;color:#8a98a8;margin-top:6px}}
.vibe{{background:linear-gradient(135deg,#eef4ff,#f7f0ff);border:1px solid #dce6f7;border-radius:10px;padding:14px 18px;margin-bottom:18px;text-align:center}}
.vibe-day{{font-size:14px;font-weight:600;color:#16345a}}
.vibe-quote{{font-size:15px;color:#42536a;margin:6px 0}}
.vibe-foot{{font-size:11px;color:#9aa7b5}}
.issue-pass{{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-bottom:18px}}
.ip-col{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:18px 20px}}
.ip-bad{{border-top:3px solid #c0392b}} .ip-good{{border-top:3px solid #2e7d4f}}
.ip-col h3{{font-size:15px;margin:0 0 10px;color:#16345a}}
.ip-col h3 span{{font-size:11px;font-weight:400;color:#9aa7b5;margin-left:6px}}
.ip-col ul{{margin:0;padding-left:18px}}
.ip-col li{{font-size:12px;margin:7px 0;color:#42536a}}
.ip-obs{{font-size:11px;color:#8a98a8;margin-top:2px;word-break:break-all}}
footer{{text-align:center;color:#9aa7b5;font-size:12px;margin-top:26px}}
@media(max-width:800px){{.dual{{grid-template-columns:1fr}}.dims{{grid-template-columns:1fr}}.issue-pass{{grid-template-columns:1fr}}}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <div><h1>独立站健康诊断 v2</h1><div class="sub">{esc(result['url'])} · 扫描于 {esc(result['started'])}</div></div>
  <div class="sub">四维权重 30/25/20/25 · {n_metrics} 条指标 · {len(result['checks'])} 项检查</div>
</header>

{na_note}

<div class="card dual">
  {score_card(b2c, 'B2C 电商口径', '价格 / 加购 / 支付图标 / 客户评价')}
  {score_card(b2b, 'B2B 询盘口径', '询价按钮 / 交期 MOQ / 资质案例')}  <div>
    <div class="cert {'ok' if cert_ok else ''}" style="border-left-width:4px;padding-left:12px">
      <div class="t">HTTPS 证书：{'有效' if cert_ok else '无效 / 已过期'}</div>
      <div class="d">{esc(cert_desc)}</div>
    </div>
    <div class="facts">
      <span class="fact">TTFB <b>{meta.get('ttfb_ms','-')} ms</b></span>
      <span class="fact">首屏 <b>{meta.get('total_ms','-')} ms</b></span>
      <span class="fact">服务器 <b>{esc(meta.get('server') or '-')}</b></span>
      <span class="fact">压缩 <b>{esc(meta.get('encoding') or '无')}</b></span>
    </div>
    <div class="facts"><span class="fact">浏览器层：{esc(' / '.join(bstat))}</span></div>
  </div>
</div>

{daily_vibe_block()}

<div class="prio">
  <strong>优先处理</strong>
  <ol>{priority_list(result['checks'])}</ol>
</div>

{issue_pass_blocks(result['checks'])}

<div class="card">
  <h2 class="section-title">四维得分对比</h2>
  <div class="dims">
    <table>
      <thead><tr><th>维度</th><th class="num">B2C %</th><th class="num">B2C 分</th>
      <th class="num">B2B %</th><th class="num">B2B 分</th></tr></thead>
      <tbody>{dim_table(b2c['scores'], b2b['scores'])}</tbody>
    </table>
    <div>
      {radar_svg(b2c['scores'], b2b['scores'])}
      <div class="legend"><span style="color:#1f487c">■</span> B2C 电商　
      <span style="color:#d2691e">■</span> B2B 询盘</div>
    </div>
  </div>
</div>

<div class="card">
  <h2 class="section-title">{n_metrics} 条指标明细</h2>
  <table>
    <thead><tr><th style="width:34px">#</th><th style="width:150px">指标</th>
    <th style="width:44px">口径</th><th style="width:60px">状态</th>
    <th>观察结果与建议</th><th style="width:50px">得分</th></tr></thead>
    <tbody>{check_rows(result['checks'])}</tbody>
  </table>
</div>

<footer>v2.2 · 四维权重 + B2C/B2B 双口径 · {n_metrics} 条指标（含 sitemap 有效性与 canonical 一致性）· LCP/CLS/移动端/UI 由 Edge 真实渲染采集</footer>
</div>
</body>
</html>'''
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return path
