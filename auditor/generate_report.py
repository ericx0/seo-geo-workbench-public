"""
Dynamic Evidence-Driven SEO/GEO & Medical Compliance Report Generator (v3.0.0)
- Reads live full-sitemap crawl JSON + versioned scoring_rules_v3.json (or v2),
  computes all scores dynamically via dynamic_scorer.py, and renders an interactive
  HTML dashboard + CSV + scored JSON.
- Adds Route-Bucket Breakdown (Specialty Drugs / Hospitals / Treatments / Guides)
  and Business Compliance Redline Alerts.
"""

import csv
import html
import json
import os
import sys

AUDITOR_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AUDITOR_DIR)

import dynamic_scorer


def _color(score: float) -> str:
    if score >= 80:
        return "#059669"
    if score >= 50:
        return "#ca8a04"
    return "#dc2626"


def render_html(scored: dict, out_html: str):
    cov = scored["coverage"]
    dims = scored["objective_dimensions"]
    untested = scored["untested_dimensions"]
    subj = scored["subjective_evaluation"]
    sw = scored["sitewide_failures"]
    p404 = scored.get("page_404_hygiene") or {}
    buckets = scored.get("route_bucket_summary") or []
    comp_hits = sw.get("compliance_violations") or []

    dim_rows = []
    for d in dims:
        ded_html = ""
        if d["deductions"]:
            items = "".join(
                f"<li><code>{html.escape(x['rule_id'])}</code> (-{x['penalty']}): {html.escape(str(x['evidence']))}"
                + (
                    f"<br><small>Samples: {html.escape(', '.join(str(s) for s in x.get('samples', [])[:3]))}</small>"
                    if x.get("samples")
                    else ""
                )
                + "</li>"
                for x in d["deductions"]
            )
            ded_html = f"<ul style='margin:6px 0 0 18px;padding:0'>{items}</ul>"
        else:
            ded_html = "<span style='color:#059669;font-weight:600'>No deductions</span>"

        dim_rows.append(
            f"""<tr>
              <td><strong>{html.escape(d['category'])}</strong><br><small>Weight: {int(round(d['weight']*100))}%</small></td>
              <td style="font-weight:700;color:{_color(d['score'])}">{d['score']}/100</td>
              <td>{html.escape(d['status'])}</td>
              <td>{html.escape(d['evidence_summary'])}{ded_html}</td>
            </tr>"""
        )

    bucket_rows = "".join(
        f"""<tr>
          <td><strong>{html.escape(b['label'])}</strong> <code>{html.escape(b['bucket_id'])}</code></td>
          <td>{b['ok_urls']} / {b['total_urls']}</td>
          <td>{b['avg_word_count']}</td>
          <td>{b['thin_content_count']}</td>
          <td>{html.escape(str(b['medical_schema_ok']))}</td>
          <td>{b['geo_extractable_count']}</td>
          <td style="color:{'#dc2626' if b['compliance_violations'] else '#059669'};font-weight:600">{b['compliance_violations']}</td>
        </tr>"""
        for b in buckets
    )

    comp_section = ""
    if comp_hits:
        comp_items = "".join(
            f"<tr><td><code>{html.escape(h['rule_id'])}</code></td><td>{html.escape(h['severity'].upper())}</td>"
            f"<td><a href='{html.escape(h['url'])}' target='_blank'>{html.escape(h['url'])}</a></td>"
            f"<td>{html.escape(h['description'])}<br><small>Match: <code>{html.escape(h['match'])}</code> — {html.escape(h['snippet'][:120])}</small></td></tr>"
            for h in comp_hits[:30]
        )
        comp_section = f"""
        <div class="card" style="border-left:4px solid #dc2626">
          <h2 style="margin-top:0;color:#dc2626">合规红线告警（共 {len(comp_hits)} 处，须立即修复）</h2>
          <table>
            <thead><tr><th style="width:16%">规则</th><th style="width:10%">级别</th><th style="width:34%">页面 URL</th><th>命中详情</th></tr></thead>
            <tbody>{comp_items}</tbody>
          </table>
        </div>"""

    untested_rows = "".join(
        f"<tr><td><strong>{html.escape(u['name'])}</strong></td><td><span style='background:#e5e7eb;padding:2px 8px;border-radius:10px;font-size:12px'>{html.escape(u['status'])}</span></td><td>{html.escape(u['reason'])}</td></tr>"
        for u in untested
    )

    langs_str = ", ".join(f"{k}: {v}" for k, v in sorted(cov["languages_covered"].items()))
    sampled = cov.get("sitemap_urls_sampled", cov["sitemap_urls_discovered"])
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>SEO/GEO Technical Audit — {html.escape(scored.get('brand_name', scored['target_base_url']))}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 24px; color: #1e293b; background: #f8fafc; }}
  .wrap {{ max-width: 1180px; margin: 0 auto; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 20px; margin-bottom: 18px; }}
  .hero {{ background: linear-gradient(135deg, #ecfdf5 0%, #ffffff 55%, #d1fae5 100%); border: 1px solid #a7f3d0; border-left: 4px solid #059669; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }}
  .kpi {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; }}
  .kpi .val {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13.5px; }}
  th, td {{ border: 1px solid #e2e8f0; padding: 9px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #ecfdf5; color: #065f46; border-bottom: 2px solid #10b981; }}
  code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
  a {{ color: #047857; text-decoration: none; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="card hero">
    <h1 style="margin:0 0 8px 0;color:#000000">全站动态技术 SEO / GEO 与医疗合规审计报告（Rule v{html.escape(scored['rule_version'])}）</h1>
    <p style="margin:0;color:#065f46">站点：{html.escape(scored.get('brand_name', ''))} ({html.escape(scored['target_base_url'])}) · 评分时间（UTC）：{html.escape(scored['scored_at_utc'])} · 纯程序化动态计分</p>
  </div>
  <div class="card grid">
    <div class="kpi"><div>客观技术总分</div><div class="val" style="color:{_color(scored['objective_technical_score'])}">{scored['objective_technical_score']} / 100</div></div>
    <div class="kpi"><div>Sitemap 抓取覆盖</div><div class="val">{cov['pages_fetched_ok']} / {sampled} ({cov['coverage_pct']}%)</div></div>
    <div class="kpi"><div>合规红线告警</div><div class="val" style="color:{'#dc2626' if comp_hits else '#059669'}">{len(comp_hits)} 处</div></div>
    <div class="kpi"><div>特药页 / 失效内链 / 坏图</div><div class="val" style="font-size:18px">{cov.get('unique_drug_slugs_discovered', 0)} 药 · {len(sw['broken_internal_links'])} 链 · {len(sw['broken_images'])} 图</div></div>
  </div>
  {comp_section}
  <div class="card">
    <h2 style="margin-top:0">覆盖范围与基础事实</h2>
    <ul>
      <li><strong>多语种覆盖</strong>：{html.escape(langs_str)}</li>
      <li><strong>Sitemap <code>&lt;lastmod&gt;</code> 覆盖率</strong>：{cov['sitemap_lastmod_count']} / {sampled} ({cov['sitemap_lastmod_pct']}%)</li>
      <li><strong>站内重复标题 / 重复 Meta</strong>：{len(sw.get('duplicate_titles', []))} 组 / {len(sw.get('duplicate_meta_descriptions', []))} 组</li>
      <li><strong>唯一站内链接 / 图片校验</strong>：{cov['unique_internal_links_checked']} 链（失效 {len(sw['broken_internal_links'])}） · {cov['unique_images_checked']} 图（失效 {len(sw['broken_images'])}）</li>
      <li><strong>404 页面规范检查</strong>：HTTP {p404.get('status_code')}, noindex={p404.get('has_noindex')}, canonical={p404.get('has_canonical')}, hreflang={p404.get('has_hreflang')}</li>
    </ul>
  </div>
  {f'''<div class="card">
    <h2 style="margin-top:0">按路由模板分组统计（Route Bucket Breakdown）</h2>
    <table>
      <thead><tr><th>模板分组</th><th>HTTP 200</th><th>平均词数</th><th>薄内容页</th><th>医疗 Schema</th><th>GEO 可摘录</th><th>合规告警</th></tr></thead>
      <tbody>{bucket_rows}</tbody>
    </table>
  </div>''' if buckets else ''}
  <div class="card">
    <h2 style="margin-top:0">客观技术维度评分明细（100% 动态证据计算）</h2>
    <table>
      <thead><tr><th style="width:23%">维度与权重</th><th style="width:10%">得分</th><th style="width:9%">状态</th><th>原始证据与扣分规则</th></tr></thead>
      <tbody>{"".join(dim_rows)}</tbody>
    </table>
  </div>
  <div class="card">
    <h2 style="margin-top:0">模型主观评价与未检测维度（显式标为 Unknown，不计入客观分母）</h2>
    <p>{html.escape(subj['note'])}</p>
    <table>
      <thead><tr><th style="width:30%">未测 / 独立维度</th><th style="width:15%">状态</th><th>说明</th></tr></thead>
      <tbody>{untested_rows}</tbody>
    </table>
  </div>
</div>
</body>
</html>"""
    os.makedirs(os.path.dirname(os.path.abspath(out_html)), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(doc)


def write_csv(scored: dict, out_csv: str):
    os.makedirs(os.path.dirname(os.path.abspath(out_csv)), exist_ok=True)
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["rule_version", "site_id", "dimension_id", "category", "weight", "score", "status", "evidence_summary", "deduction_rule_ids"])
        for d in scored["objective_dimensions"]:
            w.writerow([
                scored["rule_version"],
                scored.get("site_id", ""),
                d["id"],
                d["category"],
                d["weight"],
                d["score"],
                d["status"],
                d["evidence_summary"],
                ",".join(x["rule_id"] for x in d["deductions"]),
            ])


def main():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_rules = os.path.join(AUDITOR_DIR, "scoring_rules_v3.json")
    if not os.path.exists(default_rules):
        default_rules = os.path.join(AUDITOR_DIR, "scoring_rules_v2.json")

    raw_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(base_dir, "logs", "full-crawl.json")
    rules_path = sys.argv[2] if len(sys.argv) > 2 else default_rules
    out_scored = sys.argv[3] if len(sys.argv) > 3 else os.path.join(base_dir, "logs", "dynamic-scored.json")
    out_html = sys.argv[4] if len(sys.argv) > 4 else os.path.join(base_dir, "reports", "full-audit.html")
    out_csv = sys.argv[5] if len(sys.argv) > 5 else os.path.join(base_dir, "reports", "full-audit.csv")
    for p in (out_scored, out_html, out_csv):
        os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)

    with open(raw_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    with open(rules_path, "r", encoding="utf-8") as f:
        rules = json.load(f)

    scored = dynamic_scorer.score_crawl(raw, rules)
    with open(out_scored, "w", encoding="utf-8") as f:
        json.dump(scored, f, ensure_ascii=False, indent=2)

    render_html(scored, out_html)
    write_csv(scored, out_csv)
    print(f"DYNAMIC_OBJECTIVE_SCORE={scored['objective_technical_score']}/100")
    print(f"HTML={out_html} ({os.path.getsize(out_html)} bytes)")
    print(f"CSV={out_csv} ({os.path.getsize(out_csv)} bytes)")


if __name__ == "__main__":
    main()
