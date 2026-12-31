"""
Cross-Site Anti-Duplication, Brand Isolation & Drug Catalog Diff Guard (v1.0)
- Compares two full-site crawl JSON files (e.g. LinkChinaMed vs Truexmed).
- Detects:
  1) Cross-site Title, Meta Description & Body 3-gram Shingle Jaccard similarity
     across paired drug pages (prevents Google duplicate-content cannibalization).
  2) Cross-brand leakage (Site A brand name appearing on Site B and vice versa).
  3) Drug catalog coverage diff (which molecules exist on Site A only vs Site B only).
- Outputs JSON evidence + standalone HTML dashboard.
- Optional --strict flag exits with code 2 on critical similarity or brand leaks (CI gate).
"""

import argparse
import html
import json
import os
import re
import sys
from datetime import datetime, timezone


TOKEN_RE = re.compile(r"[a-z0-9\u0600-\u06ff\u0400-\u04ff\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall((text or "").lower())


def jaccard_tokens(a: str, b: str) -> float:
    sa, sb = set(tokenize(a)), set(tokenize(b))
    if not sa or not sb:
        return 0.0
    return round(len(sa & sb) / len(sa | sb), 4)


def jaccard_shingles(a: str, b: str, k: int = 3) -> float:
    ta, tb = tokenize(a), tokenize(b)
    if len(ta) < k or len(tb) < k:
        return jaccard_tokens(a, b)
    sa = {tuple(ta[i : i + k]) for i in range(len(ta) - k + 1)}
    sb = {tuple(tb[i : i + k]) for i in range(len(tb) - k + 1)}
    if not sa or not sb:
        return 0.0
    return round(len(sa & sb) / len(sa | sb), 4)


def normalize_molecule_key(slug: str) -> str:
    """Extract canonical leading INN molecule token so 'sunvozertinib-egfr-exon20ins' matches 'sunvozertinib'."""
    if not slug:
        return ""
    s = slug.strip().lower()
    parts = [p for p in re.split(r"[-_]+", s) if p]
    if not parts:
        return s
    # Keep two tokens for short prefixes like 'al-101' or 'bl-b01d1' or 't-dxd'
    if len(parts) >= 2 and (len(parts[0]) <= 3 or parts[1].isdigit()):
        return f"{parts[0]}-{parts[1]}"
    return parts[0]


def index_drug_pages(crawl: dict) -> dict[tuple[str, str], dict]:
    """Map (locale, molecule_key) -> page record for fetch_ok drug pages."""
    idx = {}
    for p in crawl.get("pages", []):
        if not p.get("fetch_ok"):
            continue
        slug = p.get("drug_slug")
        if not slug:
            continue
        loc = p.get("url_locale", "en")
        key = normalize_molecule_key(slug)
        # Prefer exact/shorter slug if multiple exist
        if (loc, key) not in idx or len(slug) < len(idx[(loc, key)]["drug_slug"]):
            idx[(loc, key)] = p
    return idx


def scan_brand_leakage(crawl: dict, forbidden_brand: str) -> list[dict]:
    if not forbidden_brand:
        return []
    # Allow lawful corporate parent-entity disclosures (e.g. "LinkChinaMed Inc.")
    # while still catching unauthorized brand mentions or cross-site domain links.
    pat = re.compile(rf"\b{re.escape(forbidden_brand)}\b(?!\s+Inc\b)", re.IGNORECASE)
    leaks = []
    for p in crawl.get("pages", []):
        if not p.get("fetch_ok"):
            continue
        haystack = " ".join(
            [p.get("title", ""), p.get("meta_description", ""), p.get("text_excerpt", "")]
        )
        m = pat.search(haystack)
        if m:
            leaks.append(
                {
                    "url": p["url"],
                    "leaked_brand": forbidden_brand,
                    "snippet": haystack[max(0, m.start() - 30) : min(len(haystack), m.end() + 40)].strip(),
                }
            )
    return leaks


def compare_sites(
    crawl_a: dict,
    crawl_b: dict,
    title_warn: float = 0.50,
    meta_warn: float = 0.45,
    body_warn: float = 0.20,
    body_crit: float = 0.30,
) -> dict:
    site_a = crawl_a.get("site_id", "site_a")
    site_b = crawl_b.get("site_id", "site_b")
    brand_a = crawl_a.get("brand_name", site_a)
    brand_b = crawl_b.get("brand_name", site_b)

    idx_a = index_drug_pages(crawl_a)
    idx_b = index_drug_pages(crawl_b)

    mols_a = sorted({k for _, k in idx_a.keys()})
    mols_b = sorted({k for _, k in idx_b.keys()})
    set_a, set_b = set(mols_a), set(mols_b)

    shared_keys = sorted(set(idx_a.keys()) & set(idx_b.keys()))
    comparisons = []
    critical_dups = []
    warning_dups = []

    for loc, mol in shared_keys:
        pa = idx_a[(loc, mol)]
        pb = idx_b[(loc, mol)]
        t_sim = jaccard_tokens(pa.get("title", ""), pb.get("title", ""))
        m_sim = jaccard_tokens(pa.get("meta_description", ""), pb.get("meta_description", ""))
        b_sim = jaccard_shingles(pa.get("text_excerpt", ""), pb.get("text_excerpt", ""), k=3)

        status = "Pass"
        if b_sim >= body_crit or (t_sim >= 0.70 and m_sim >= 0.60):
            status = "Critical"
        elif b_sim >= body_warn or t_sim >= title_warn or m_sim >= meta_warn:
            status = "Warning"

        row = {
            "locale": loc,
            "molecule_key": mol,
            "status": status,
            "title_similarity": t_sim,
            "meta_similarity": m_sim,
            "body_shingle_similarity": b_sim,
            "url_a": pa["url"],
            "url_b": pb["url"],
            "title_a": pa.get("title", ""),
            "title_b": pb.get("title", ""),
        }
        comparisons.append(row)
        if status == "Critical":
            critical_dups.append(row)
        elif status == "Warning":
            warning_dups.append(row)

    comparisons.sort(key=lambda x: (-x["body_shingle_similarity"], -x["title_similarity"]))

    leaks_a_on_b = scan_brand_leakage(crawl_b, brand_a)
    leaks_b_on_a = scan_brand_leakage(crawl_a, brand_b)

    avg_body_sim = (
        round(sum(c["body_shingle_similarity"] for c in comparisons) / len(comparisons), 4)
        if comparisons
        else 0.0
    )

    overall_status = "PASS"
    if critical_dups or leaks_a_on_b or leaks_b_on_a:
        overall_status = "FAIL"
    elif warning_dups:
        overall_status = "WARNING"

    return {
        "audited_at_utc": datetime.now(timezone.utc).isoformat(),
        "overall_status": overall_status,
        "site_a": {"site_id": site_a, "brand_name": brand_a, "base_url": crawl_a.get("target_base_url", "")},
        "site_b": {"site_id": site_b, "brand_name": brand_b, "base_url": crawl_b.get("target_base_url", "")},
        "thresholds": {
            "title_warn": title_warn,
            "meta_warn": meta_warn,
            "body_warn": body_warn,
            "body_crit": body_crit,
        },
        "catalog_diff": {
            "site_a_unique_molecules": len(set_a),
            "site_b_unique_molecules": len(set_b),
            "shared_molecules_count": len(set_a & set_b),
            "only_in_site_a": sorted(set_a - set_b),
            "only_in_site_b": sorted(set_b - set_a),
        },
        "similarity_summary": {
            "paired_locale_pages_checked": len(comparisons),
            "avg_body_shingle_similarity": avg_body_sim,
            "critical_collisions": len(critical_dups),
            "warning_collisions": len(warning_dups),
        },
        "brand_isolation": {
            "brand_a_leaked_on_site_b": leaks_a_on_b,
            "brand_b_leaked_on_site_a": leaks_b_on_a,
        },
        "critical_pairs": critical_dups,
        "warning_pairs": warning_dups,
        "all_pairs": comparisons,
    }


def render_html(report: dict, out_html: str):
    sa = report["site_a"]["brand_name"]
    sb = report["site_b"]["brand_name"]
    diff = report["catalog_diff"]
    sim = report["similarity_summary"]
    leaks = report["brand_isolation"]
    total_leaks = len(leaks["brand_a_leaked_on_site_b"]) + len(leaks["brand_b_leaked_on_site_a"])
    status_color = "#059669" if report["overall_status"] == "PASS" else ("#ca8a04" if report["overall_status"] == "WARNING" else "#dc2626")

    pair_rows = "".join(
        f"""<tr>
          <td><code>{html.escape(r['locale'])}</code></td>
          <td><strong>{html.escape(r['molecule_key'])}</strong></td>
          <td style="font-weight:700;color:{'#dc2626' if r['status']=='Critical' else ('#ca8a04' if r['status']=='Warning' else '#059669')}">{html.escape(r['status'])}</td>
          <td>{round(r['body_shingle_similarity']*100, 1)}%</td>
          <td>{round(r['title_similarity']*100, 1)}%</td>
          <td>{round(r['meta_similarity']*100, 1)}%</td>
          <td><a href="{html.escape(r['url_a'])}" target="_blank">{html.escape(sa)}</a> · <a href="{html.escape(r['url_b'])}" target="_blank">{html.escape(sb)}</a></td>
        </tr>"""
        for r in report["all_pairs"][:150]
    )

    only_a = ", ".join(diff["only_in_site_a"][:80]) or "无"
    only_b = ", ".join(diff["only_in_site_b"][:80]) or "无"

    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>Cross-Site SEO Anti-Duplication Guard — {html.escape(sa)} vs {html.escape(sb)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 24px; color: #1e293b; background: #f8fafc; }}
  .wrap {{ max-width: 1180px; margin: 0 auto; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 20px; margin-bottom: 18px; }}
  .hero {{ background: linear-gradient(135deg, #ecfdf5 0%, #ffffff 55%, #d1fae5 100%); border: 1px solid #a7f3d0; border-left: 4px solid #059669; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }}
  .kpi {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; }}
  .kpi .val {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13.5px; }}
  th, td {{ border: 1px solid #e2e8f0; padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #ecfdf5; color: #065f46; border-bottom: 2px solid #10b981; }}
  code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
  a {{ color: #047857; text-decoration: none; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="card hero">
    <h1 style="margin:0 0 8px 0;color:#000000">双站防重复内容与品牌隔离哨兵：{html.escape(sa)} vs {html.escape(sb)}</h1>
    <p style="margin:0;color:#065f46">审计时间（UTC）：{html.escape(report['audited_at_utc'])} · 目标：防止 Google 站群重复内容降权 + 追踪双站药品覆盖差集</p>
  </div>
  <div class="card grid">
    <div class="kpi"><div>总体门禁状态</div><div class="val" style="color:{status_color}">{html.escape(report['overall_status'])}</div></div>
    <div class="kpi"><div>正文高危撞车 / 警告</div><div class="val" style="color:{'#dc2626' if sim['critical_collisions'] else '#059669'}">{sim['critical_collisions']} / {sim['warning_collisions']}</div></div>
    <div class="kpi"><div>跨站品牌串台</div><div class="val" style="color:{'#dc2626' if total_leaks else '#059669'}">{total_leaks} 处</div></div>
    <div class="kpi"><div>平均正文 3-gram 相似度</div><div class="val">{round(sim['avg_body_shingle_similarity']*100, 1)}%</div></div>
  </div>
  <div class="card">
    <h2 style="margin-top:0">双站药品目录覆盖差集（Catalog Diff）</h2>
    <ul>
      <li><strong>{html.escape(sa)} 已收录分子数</strong>：{diff['site_a_unique_molecules']}</li>
      <li><strong>{html.escape(sb)} 已收录分子数</strong>：{diff['site_b_unique_molecules']}</li>
      <li><strong>双站共有分子数</strong>：{diff['shared_molecules_count']}（跨语种配对共检 {sim['paired_locale_pages_checked']} 组）</li>
      <li><strong>仅在 {html.escape(sb)} 存在（{len(diff['only_in_site_b'])} 个，可按需补录到 {html.escape(sa)}）</strong>：<br><small>{html.escape(only_b)}</small></li>
      <li><strong>仅在 {html.escape(sa)} 存在（{len(diff['only_in_site_a'])} 个）</strong>：<br><small>{html.escape(only_a)}</small></li>
    </ul>
  </div>
  <div class="card">
    <h2 style="margin-top:0">配对药品页相似度明细（按正文 3-gram 相似度降序，Top 150）</h2>
    <table>
      <thead><tr><th>语种</th><th>分子键</th><th>状态</th><th>正文 3-gram</th><th>Title 相似</th><th>Meta 相似</th><th>页面对照</th></tr></thead>
      <tbody>{pair_rows or '<tr><td colspan="7">暂无配对药品页</td></tr>'}</tbody>
    </table>
  </div>
</div>
</body>
</html>"""
    os.makedirs(os.path.dirname(os.path.abspath(out_html)), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(doc)


def main():
    parser = argparse.ArgumentParser(description="Cross-site anti-duplication & brand isolation guard")
    parser.add_argument("crawl_a", help="Path to Site A crawl JSON (e.g. logs/linkchinamed-crawl.json)")
    parser.add_argument("crawl_b", help="Path to Site B crawl JSON (e.g. logs/truexmed-crawl.json)")
    parser.add_argument("--out-json", default="logs/cross-site-diff.json", help="Output JSON report path")
    parser.add_argument("--out-html", default="reports/cross-site-diff.html", help="Output HTML report path")
    parser.add_argument("--strict", action="store_true", help="Exit with code 2 if overall_status == FAIL")
    args = parser.parse_args()

    with open(args.crawl_a, "r", encoding="utf-8") as f:
        ca = json.load(f)
    with open(args.crawl_b, "r", encoding="utf-8") as f:
        cb = json.load(f)

    report = compare_sites(ca, cb)
    os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    render_html(report, args.out_html)

    sim = report["similarity_summary"]
    diff = report["catalog_diff"]
    print(
        f"CROSS_SITE_STATUS={report['overall_status']} | PAIRED={sim['paired_locale_pages_checked']} | "
        f"AVG_BODY_SIM={round(sim['avg_body_shingle_similarity']*100,1)}% | "
        f"CRIT={sim['critical_collisions']} | WARN={sim['warning_collisions']} | "
        f"ONLY_A={len(diff['only_in_site_a'])} | ONLY_B={len(diff['only_in_site_b'])}"
    )
    print(f"JSON={args.out_json}")
    print(f"HTML={args.out_html}")
    if args.strict and report["overall_status"] == "FAIL":
        sys.exit(2)


if __name__ == "__main__":
    main()
