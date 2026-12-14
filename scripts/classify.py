#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TerraceMax 站点分类器 v1.0（零依赖兜底版）

设计原则（对应 docs/行业分类体系-v0.3.md → v1.0）：
  · 只输出「候选 + 置信度 + 证据词」，不假装确定
  · 证据不足一律 candidate，页面不显示行业排名
  · 标签可多值，锚点只一条
  · 服务类站点直接 excluded，不入实体商品库

用法：
  python classify.py --selftest
  python classify.py --text "标题" --text "正文..."   （可多次）
  python classify.py --fetch https://example.com
  python classify.py --json {"title": "...", "text": "..."}
"""

import argparse
import json
import re
import sys
import urllib.request

from taxonomy import (
    INDUSTRIES, TAGS, USAGE, CONF_MIN, GENERIC_ADJ, decide_usage,
    form_schema, bucket_rule, GENERIC_FIELDS,
)

MIN_HITS = 5.0
TITLE_MULT = 3.0

# 跨树标签：锚点在 MACH，但用途在别的树（v1.0 修订 R2）
CROSS_TAGS = [
    ("MACH", ["packaging", "carton", "纸箱", "包装"], "包装机械", "pack-mach"),
    ("MACH", ["food", "食品", "beverage", "饮料"], "食品机械", "food-mach"),
    ("MACH", ["wood", "木材", "家具"], "木工机械", "wood-mach"),
    ("PACK", ["machine", "machinery", "设备"], "疑似整机误归", "pack-machine-suspect"),
]

SERVICE_KW = [
    "travel agency", "tour operator", "visa service", "tour package", "sightseeing",
    "旅游", "旅行社", "签证", "定制游", "地接",
]


def norm(s):
    return re.sub(r"\s+", " ", (s or "").lower())


def is_service(text):
    return any(k in text for k in SERVICE_KW)


def score_industries(title, body):
    """关键词加权打分。标题命中 ×3（泛材料名词 ×2），正文命中 ×1，同一词只计一次。"""
    scores, evidence = {}, {}
    for code, ind in INDUSTRIES.items():
        s, ev = 0.0, []
        for kw, w in ind["kw"].items():
            if kw in title:
                mult = 2.0 if kw in GENERIC_ADJ else TITLE_MULT
                s += w * mult
                ev.append("%s(题)" % kw)
            elif kw in body:
                s += w
                ev.append(kw)
        scores[code] = s
        evidence[code] = ev
    return scores, evidence


def extract_tags(text):
    out = {}
    for group, words in TAGS.items():
        hit = [w for w in words if w.lower() in text]
        if hit:
            out[group] = hit[:6]
    return out


def confidence(top1, top2):
    """0.45 起底 + 领先度 + 差距。可解释，不神秘。"""
    if top1 <= 0:
        return 0.0
    ratio = top1 / (top1 + top2) if top2 > 0 else 1.0
    margin = (top1 - top2) / top1
    return round(min(0.96, 0.45 + 0.35 * ratio + 0.20 * margin), 2)


def classify(title="", body=""):
    t, b = norm(title), norm(body)
    text = (t + " " + b).strip()

    if is_service(text):
        return {
            "title": title, "usage": None, "usage_cn": None,
            "industry": None, "industry_cn": None, "level2": [],
            "confidence": 0.0, "status": "excluded",
            "reason": "服务类站点（旅游/签证等），按第一阶段定位不入实体商品库",
            "tags": {}, "evidence": [], "scores_top": [],
        }

    scores, evidence = score_industries(t, b)
    ranked = sorted(scores.items(), key=lambda x: -x[1])
    top1_code, top1 = ranked[0]
    top2 = ranked[1][1] if len(ranked) > 1 else 0.0

    if top1 < MIN_HITS:
        return {
            "title": title, "usage": None, "usage_cn": None,
            "industry": None, "industry_cn": None, "level2": [],
            "confidence": 0.0, "status": "candidate",
            "reason": "证据不足（最高分 %.1f < %.1f），保持待核实，不猜" % (top1, MIN_HITS),
            "tags": extract_tags(text), "evidence": evidence[top1_code][:6],
            "scores_top": [(c, round(s, 1)) for c, s in ranked[:3] if s > 0],
        }

    conf = confidence(top1, top2)
    tags = extract_tags(text)
    usage, basis, reason = decide_usage(top1_code, _tag_names(tags))
    status = "classified" if conf >= CONF_MIN else "candidate"

    crosses = []
    for ind, kws, label, code in CROSS_TAGS:
        if ind == top1_code and any(k in text for k in kws):
            crosses.append((label, code))
            if label != "疑似整机误归":
                tags.setdefault("application", []).append(label)

    return {
        "title": title,
        "usage": usage, "usage_cn": USAGE.get(usage) if usage else None,
        "usage_basis": basis, "usage_reason": reason,
        "industry": top1_code, "industry_cn": INDUSTRIES[top1_code]["cn"],
        "level2": INDUSTRIES[top1_code]["level2"],
        "confidence": conf,
        "status": status,
        "reason": "关键词证据 %d 个，领先第二名 %.1f 分" % (len(evidence[top1_code]), top1 - top2),
        "tags": tags,
        "cross": [c for _, c in crosses],
        "evidence": evidence[top1_code][:8],
        "scores_top": [(c, round(s, 1)) for c, s in ranked[:3] if s > 0],
    }


def _tag_names(tags):
    flat = []
    for _, vs in tags.items():
        flat.extend(vs)
    if "EN ISO 20345" in flat or "安全鞋" in flat or "工装靴" in flat:
        flat.append("safety")
    if "酒店" in flat or "工程商" in flat:
        flat.append("contract")
    return flat


def fetch(url, timeout=12):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; TerraceMaxBot/1.0)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        html = r.read(600000).decode("utf-8", "ignore")
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()
    body = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    body = re.sub(r"\s+", " ", body)
    return title, body[:20000]


# ---------------------------------------------------------------------------
# 自测：18 个已核实站的公开信息摘要
# ---------------------------------------------------------------------------

FIXTURES = [
    ("norredametal.com",
     "Norreda Metal - Engineering Steel & Custom Metal Solutions",
     "structural steel, steel plate supply, laser cutting service, welding, CNC machining, project supply",
     "METL"),
    ("longonefiltra.com",
     "Longone Filtra - Filter Press & Solid-Liquid Separation",
     "filter press, filter plates, industrial filtration systems, spare parts, automatic discharge",
     "MACH"),
    ("qtech-machinery.com",
     "QTech Machinery - Plastic Extrusion & Pipe Production Lines",
     "extruder, pipe extrusion line, plastic recycling pelletizing line, die head, downstream equipment",
     "MACH"),
    ("yzcranes.com",
     "YZ Cranes - Overhead & Gantry Crane Manufacturer",
     "bridge crane, gantry crane, hoist, industrial lifting equipment, european standard",
     "MACH"),
    ("jt-medical.com",
     "JT Medical - Aesthetic Laser & RF Devices",
     "diode laser, rf skin treatment, body contouring, clinic and distributor supply, ce mdr",
     "MEDI"),
    ("gab-ev.com",
     "GAB EV - Powertrain & Battery Systems for Commercial Vehicles",
     "electric drive unit, battery pack, e-axle, thermal management, oem supply",
     "AUTO"),
    ("qdydmj.com",
     "QDYDmj",
     "",
     None),
    ("nekoan.com",
     "NEKOAN - Pet Beds, Leashes & Travel Gear",
     "dog bed, cat tree, collar, leash, pet carrier, washable cover, pet supplies",
     "PETS"),
    ("liolioluck.com",
     "Liolio Luck",
     "welcome to our store, please contact us for more details",
     None),
    ("orisentea.com",
     "Orisen Tea - Matcha & Hojicha Powder Manufacturer",
     "ceremonial matcha, hojicha powder, custom tea powder blending, haccp certified",
     "FOOD"),
    ("mjssfood.com",
     "MJSS Food - Prepared Meals & Frozen Convenience Food",
     "ready-to-eat meal, frozen dumpling, prepared meal, oem private label",
     "FOOD"),
    ("sayupbag.com",
     "Sayup Bag - Custom Paper Bags & Gift Boxes",
     "kraft paper bag, rigid gift box, offset printing, fsc certified, low moq",
     "PACK"),
    ("senyangpackpack.com",
     "Senyang Pack - Flexible Packaging Pouches & Mailer Bags",
     "stand-up pouch, compostable mailer, flexible packaging, label printing",
     "PACK"),
    ("lvpack.com",
     "LV Pack - Luxury Rigid Gift Boxes",
     "rigid box, magnetic closure box, hot stamping, custom gift box",
     "PACK"),
    ("georgesfurniture.com",
     "Georges Furniture - Solid Wood Dining Tables & Benches",
     "oak dining table, bench, chair, bedroom furniture, kd packing",
     "FURN"),
    ("echomosaic.com",
     "Echo Mosaic - Aluminum Mosaic Tiles & Wall Cladding",
     "mosaic tile, aluminum mosaic, wall panel, decorative surface",
     "CONS"),
    ("zstepoutdoor.com",
     "Z Step Outdoor - Safety Shoes & Work Boots",
     "steel toe safety shoe, en iso 20345 work boot, oil resistant sole, safety footwear",
     "HARD"),
    ("lingluapparel.com",
     "Linglu Apparel - Lingerie, Period Panties & Swimwear",
     "seamless underwear, organic cotton lingerie, period panties, swimwear, oeko-tex",
     "APRL"),
    ("sherosurf.com",
     "Shero Surf - Surf Leashes, Board Bags & Dry Bags",
     "surf board bag, surf poncho, waterproof dry bag, surf leash, fin",
     "SPOR"),
    ("galaxychinese.com",
     "Galaxy Chinese - China Travel Agency & Tour Operator",
     "custom tour package, visa service, sightseeing, travel agency in china",
     None),
]


def selftest():
    ok = 0
    rows = []
    for domain, title, body, expect in FIXTURES:
        r = classify(title, body)
        got = r["industry"]
        if expect is None:
            hit = got is None
        else:
            hit = got == expect
        ok += hit
        rows.append((domain, expect, got, r["confidence"], r["status"], hit))
    w = [max(len(str(r[i])) for r in rows) for i in range(6)]
    print("%-26s %-6s %-6s %6s %-11s %s" % ("domain", "期望", "得到", "置信", "状态", ""))
    print("-" * 74)
    for d, e, g, c, s, hit in rows:
        print("%-26s %-6s %-6s %6.2f %-11s %s" % (d, e or "-", g or "-", c, s, "ok" if hit else "MISS"))
    print("-" * 74)
    n = len(rows)
    print("准确率 %d/%d = %.1f%%" % (ok, n, 100.0 * ok / n))
    return ok, n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--text", action="append", default=[])
    ap.add_argument("--fetch", default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("--schema", default=None, help="输出某行业的表单字段：--schema PACK")
    a = ap.parse_args()

    if a.selftest:
        selftest()
        return
    if a.schema:
        print(json.dumps(form_schema(a.schema), ensure_ascii=False, indent=2))
        return
    if a.json:
        d = json.loads(a.json)
        r = classify(d.get("title", ""), d.get("text", ""))
    elif a.fetch:
        t, b = fetch(a.fetch)
        r = classify(t, b)
    elif a.text:
        r = classify(a.text[0] if len(a.text) == 1 else a.text[0], " ".join(a.text[1:]))
    else:
        ap.print_help()
        return

    print(json.dumps(r, ensure_ascii=False, indent=2))
    if r["industry"]:
        sch = form_schema(r["industry"])
        print("\n该行业需采集 %d 个字段（通用 %d + 专属 %d）" % (
            len(sch["fields"]), len(GENERIC_FIELDS), len(sch["fields"]) - len(GENERIC_FIELDS)))


if __name__ == "__main__":
    main()
