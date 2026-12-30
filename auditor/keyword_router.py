"""
Dual-Site Keyword Intent Router & Coverage Gap Analyzer (LinkChinaMed vs Truexmed)
- Reads weekly keyword radar JSON (e.g. LinkChinaMed/tools/medical_radar/reports/radar_report_*.json)
  or generic CSV (columns: keyword/query, score/volume, category/intent).
- Routes keywords cleanly by commercial intent to prevent cross-site cannibalization:
  * Medical treatment / hospital / surgery / MDT / proxy consultation -> LinkChinaMed (100% exclusive)
  * Drug price / buy / DTP / customs carry / biomarker Rx -> Truexmed (primary)
    + differentiated clinical-visit angle for LinkChinaMed on Tier S blockbuster molecules
- Cross-checks routed keywords against latest full-site crawl JSONs (logs/*-crawl.json)
  to separate:
  1) Existing page optimization opportunities (page exists, but Title/H1 misses exact high-intent terms)
  2) Net-new content/drug coverage gaps
- Outputs structured JSON + Lark/Feishu interactive card payload.
"""

import argparse
import csv
import json
import os
import re
from datetime import datetime, timezone

DRUG_INTENT_RE = re.compile(
    r"\b(?:price|cost|buy|purchase|pharmacy|dtp|prescription|customs|carry|mg|tablet|injection|"
    r"chaperone|medication|drug|dosage|generic|original|box|vial|syringe|pen|kwikpen|"
    r"sunvozertinib|ivonescimab|zanubrutinib|dupixent|mounjaro|tirzepatide|savolitinib|"
    r"cadonilimab|fruquintinib|furmonertinib|aumolertinib|osimertinib|lorlatinib|enhertu)\b",
    re.IGNORECASE,
)

CLINICAL_INTENT_RE = re.compile(
    r"\b(?:hospital|appointment|mdt|consultation|second opinion|surgery|surgeon|valve|lvad|"
    r"cabg|ablation|proton|heavy ion|oncologist|cardiologist|neurologist|orthognathic|"
    r"fuwai|anzhen|tiantan|pumch|union hospital|cancer center|stomatology|car-t|stem cell)\b",
    re.IGNORECASE,
)

TIER_S_BLOCKBUSTERS = {
    "sunvozertinib",
    "ivonescimab",
    "zanubrutinib",
    "cadonilimab",
    "donaperminogene",
    "teprotumumab",
    "savolitinib",
    "fruquintinib",
    "furmonertinib",
    "aumolertinib",
    "disitamab",
    "tislelizumab",
    "dupixent",
    "dupilumab",
}


def load_keywords(path: str) -> list[dict]:
    ext = os.path.splitext(path)[1].lower()
    items = []
    if ext == ".json":
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Support medical_radar v2 JSON format
        for key, default_cat in (
            ("cardiac_leads_top", "cardiac"),
            ("chaperone_leads_top", "chaperone"),
            ("proxy_leads_top", "proxy"),
            ("all_qualified", "general"),
            ("keywords", "general"),
        ):
            for row in data.get(key, []) or []:
                if isinstance(row, dict) and row.get("query"):
                    items.append(
                        {
                            "query": str(row["query"]).strip(),
                            "score": float(row.get("score", 0) or 0),
                            "category": str(row.get("category") or row.get("pillar") or default_cat),
                            "is_new": bool(row.get("is_new_this_week", False)),
                        }
                    )
        # Deduplicate by lowercased query keeping highest score
        dedup = {}
        for it in items:
            k = it["query"].lower()
            if k not in dedup or it["score"] > dedup[k]["score"]:
                dedup[k] = it
        return sorted(dedup.values(), key=lambda x: (-x["score"], x["query"]))

    with open(path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            q = (row.get("query") or row.get("keyword") or row.get("Keyword") or "").strip()
            if not q:
                continue
            sc = row.get("score") or row.get("volume") or row.get("Search Volume") or "0"
            try:
                score_val = float(str(sc).replace(",", "").strip())
            except ValueError:
                score_val = 0.0
            cat = (row.get("category") or row.get("intent") or row.get("pillar") or "general").strip()
            items.append({"query": q, "score": score_val, "category": cat, "is_new": False})
    return sorted(items, key=lambda x: (-x["score"], x["query"]))


def classify_keyword(item: dict) -> dict:
    q = item["query"]
    ql = q.lower()
    cat = item.get("category", "").lower()

    is_drug = ("chaperone" in cat) or ("drug" in cat) or bool(DRUG_INTENT_RE.search(ql))
    is_clinical = ("cardiac" in cat) or ("proxy" in cat) or bool(CLINICAL_INTENT_RE.search(ql))
    matched_blockbuster = next((m for m in TIER_S_BLOCKBUSTERS if m in ql), None)

    if is_clinical and not is_drug:
        primary = "linkchinamed"
        secondary = None
        angle = "LinkChinaMed: 医院/专病/专家代问诊与赴华手术主攻页（Truexmed 不介入）"
    elif is_drug:
        primary = "truexmed"
        if matched_blockbuster:
            secondary = "linkchinamed"
            angle = (
                f"Truexmed 主攻（药价/DTP/海关清单）；LinkChinaMed 仅做差异化辅助页"
                f"（北京三甲肿瘤专家门诊评估 + 处方路径，严禁复用 Truexmed 文案）"
            )
        else:
            secondary = None
            angle = "Truexmed 独享主攻（官方报价/DTP陪同购药/90天海关清单）"
    else:
        primary = "linkchinamed"
        secondary = None
        angle = "LinkChinaMed: 综合赴华就医指南/FAQ承接"

    return {
        **item,
        "primary_site": primary,
        "secondary_site": secondary,
        "matched_blockbuster": matched_blockbuster,
        "strategy_note": angle,
    }


def match_against_crawl(query: str, crawl: dict | None) -> dict:
    if not crawl:
        return {"status": "crawl_unavailable", "matched_url": None, "title_hit": False}
    tokens = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) >= 3 and t not in {"the", "for", "and", "china", "cost", "price", "buy"}]
    if not tokens:
        return {"status": "gap", "matched_url": None, "title_hit": False}

    best = None
    best_overlap = 0.0
    for p in crawl.get("pages", []):
        if not p.get("fetch_ok"):
            continue
        hay_title = f"{p.get('title', '')} {p.get('h1_text', '')} {p.get('url', '')}".lower()
        hits = sum(1 for t in tokens if t in hay_title)
        ratio = hits / len(tokens)
        if ratio > best_overlap:
            best_overlap = ratio
            best = p

    if best and best_overlap >= 0.75:
        return {"status": "covered", "matched_url": best["url"], "title_hit": True, "overlap": round(best_overlap, 2)}
    if best and best_overlap >= 0.40:
        return {"status": "optimize_existing", "matched_url": best["url"], "title_hit": False, "overlap": round(best_overlap, 2)}
    return {"status": "gap", "matched_url": None, "title_hit": False, "overlap": round(best_overlap, 2)}


def route_keywords(
    keywords: list[dict],
    lcm_crawl: dict | None = None,
    tx_crawl: dict | None = None,
) -> dict:
    routed = []
    for kw in keywords:
        r = classify_keyword(kw)
        target_crawl = lcm_crawl if r["primary_site"] == "linkchinamed" else tx_crawl
        cov = match_against_crawl(r["query"], target_crawl)
        r["coverage"] = cov
        routed.append(r)

    lcm_items = [x for x in routed if x["primary_site"] == "linkchinamed"]
    tx_items = [x for x in routed if x["primary_site"] == "truexmed"]
    dual_items = [x for x in routed if x["secondary_site"] is not None]

    optimize_queue = [x for x in routed if x["coverage"]["status"] == "optimize_existing"][:15]
    gap_queue = [x for x in routed if x["coverage"]["status"] == "gap"][:15]

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total_keywords": len(routed),
            "routed_to_linkchinamed": len(lcm_items),
            "routed_to_truexmed": len(tx_items),
            "dual_site_differentiated": len(dual_items),
            "optimize_existing_count": sum(1 for x in routed if x["coverage"]["status"] == "optimize_existing"),
            "new_gap_count": sum(1 for x in routed if x["coverage"]["status"] == "gap"),
        },
        "optimize_existing_top": optimize_queue,
        "new_gaps_top": gap_queue,
        "linkchinamed_top": lcm_items[:15],
        "truexmed_top": tx_items[:15],
        "all_routed": routed,
    }


def build_lark_card(result: dict, lcm_score: float | None = None, tx_score: float | None = None) -> dict:
    s = result["summary"]
    score_line = f"LinkChinaMed: **{lcm_score if lcm_score is not None else 'N/A'}** · Truexmed: **{tx_score if tx_score is not None else 'N/A'}**"

    def fmt(rows):
        if not rows:
            return "暂无"
        out = []
        for r in rows[:5]:
            site = "Truexmed" if r["primary_site"] == "truexmed" else "LinkChinaMed"
            out.append(f"• [{site}] `{r['query']}` (分:{int(r['score'])})")
        return "\n".join(out)

    return {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": "🧭 双站 SEO/GEO 每周关键词路由与优化行动卡"},
                "template": "green",
            },
            "elements": [
                {
                    "tag": "div",
                    "fields": [
                        {"is_short": True, "text": {"tag": "lark_md", "content": f"🏥 **LinkChinaMed 主攻词**\n**{s['routed_to_linkchinamed']}** 条"}},
                        {"is_short": True, "text": {"tag": "lark_md", "content": f"💊 **Truexmed 主攻词**\n**{s['routed_to_truexmed']}** 条"}},
                        {"is_short": True, "text": {"tag": "lark_md", "content": f"🔧 **存量页微调 / 新词缺口**\n**{s['optimize_existing_count']}** / **{s['new_gap_count']}**"}},
                        {"is_short": True, "text": {"tag": "lark_md", "content": f"📊 **双站技术健康分**\n{score_line}"}},
                    ],
                },
                {"tag": "hr"},
                {"tag": "div", "text": {"tag": "lark_md", "content": f"🔧 **本周优先微调存量页 Top 5：**\n{fmt(result['optimize_existing_top'])}"}},
                {"tag": "div", "text": {"tag": "lark_md", "content": f"🆕 **本周高意向新词缺口 Top 5：**\n{fmt(result['new_gaps_top'])}"}},
                {
                    "tag": "note",
                    "elements": [
                        {"tag": "plain_text", "content": f"双站差异化共存词: {s['dual_site_differentiated']} 条（已强制隔离 Title/正文角度）"}
                    ],
                },
            ],
        },
    }


def main():
    ap = argparse.ArgumentParser(description="Route weekly keywords across LinkChinaMed & Truexmed and find coverage gaps")
    ap.add_argument("keywords_file", help="Path to medical_radar JSON or keyword CSV")
    ap.add_argument("--lcm-crawl", help="Path to logs/linkchinamed-crawl.json")
    ap.add_argument("--tx-crawl", help="Path to logs/truexmed-crawl.json")
    ap.add_argument("--out-json", default="logs/weekly-keyword-plan.json", help="Output routing plan JSON")
    ap.add_argument("--out-lark-card", default="logs/weekly-lark-card.json", help="Output Lark interactive card JSON")
    args = ap.parse_args()

    kws = load_keywords(args.keywords_file)
    lcm = json.load(open(args.lcm_crawl, "r", encoding="utf-8")) if args.lcm_crawl and os.path.exists(args.lcm_crawl) else None
    tx = json.load(open(args.tx_crawl, "r", encoding="utf-8")) if args.tx_crawl and os.path.exists(args.tx_crawl) else None

    res = route_keywords(kws, lcm, tx)
    os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)

    card = build_lark_card(res)
    os.makedirs(os.path.dirname(os.path.abspath(args.out_lark_card)), exist_ok=True)
    with open(args.out_lark_card, "w", encoding="utf-8") as f:
        json.dump(card, f, ensure_ascii=False, indent=2)

    s = res["summary"]
    print(
        f"ROUTED={s['total_keywords']} | LCM={s['routed_to_linkchinamed']} | TX={s['routed_to_truexmed']} | "
        f"DUAL={s['dual_site_differentiated']} | OPTIMIZE={s['optimize_existing_count']} | GAPS={s['new_gap_count']}"
    )


if __name__ == "__main__":
    main()
