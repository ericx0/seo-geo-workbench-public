"""
Dynamic, Versioned, Evidence-Driven SEO/GEO Scoring Engine (v2.0.0)
- Computes 100% of objective scores dynamically from full-sitemap crawl JSON.
- Zero hardcoded page scores.
- Separates Objective Technical Score from Subjective Model Evaluation (marked Unknown if absent).
- Marks untested dimensions as Unknown and excludes them from objective denominator.
- Attaches exact rule_id, affected counts, and raw evidence URLs to every deduction.
"""

import json
import os
import sys
from datetime import datetime, timezone


def clamp(v: float) -> float:
    return round(max(0.0, min(100.0, v)), 1)


def status_from_score(score: float) -> str:
    if score >= 80:
        return "Pass"
    if score >= 50:
        return "Warning"
    return "Fail"


def score_crawl(raw: dict, rules: dict) -> dict:
    cov = raw["coverage"]
    dom = raw["domain_level"]
    sw = raw["sitewide_issues"]
    pages = [p for p in raw["pages"] if p.get("fetch_ok")]
    total_pages = len(pages)
    sitemap_total = cov["sitemap_urls_discovered"]

    dim_weights = {d["id"]: d["weight"] for d in rules["objective_dimensions"]}
    dim_names = {d["id"]: d["name"] for d in rules["objective_dimensions"]}
    dim_results = []

    def add_dim(dim_id: str, score: float, deductions: list, evidence_summary: str):
        s = clamp(score)
        dim_results.append(
            {
                "id": dim_id,
                "category": dim_names[dim_id],
                "weight": dim_weights[dim_id],
                "score": s,
                "status": status_from_score(s),
                "evidence_summary": evidence_summary,
                "deductions": deductions,
            }
        )

    # 1. robots_ai_access
    rob = dom["robots"]
    deds = []
    sc = 100.0
    if not rob.get("found"):
        sc -= 50
        deds.append({"rule_id": "ROB-01", "penalty": 50, "evidence": f"robots.txt status={rob.get('status_code')}"})
    else:
        if rob.get("wildcard_disallow_all"):
            sc -= 100
            deds.append({"rule_id": "ROB-02", "penalty": 100, "evidence": "User-agent: * Disallow: /"})
        blocked_cnt = rob.get("blocked_count", 0)
        if blocked_cnt > 0:
            pen = round(50.0 * blocked_cnt / 12.0, 1)
            sc -= pen
            deds.append({"rule_id": "ROB-03", "penalty": pen, "evidence": f"Blocked bots: {rob.get('blocked_bots')}"})
        if not rob.get("has_sitemap_directive"):
            sc -= 10
            deds.append({"rule_id": "ROB-04", "penalty": 10, "evidence": "No Sitemap directive in robots.txt"})
    add_dim(
        "robots_ai_access",
        sc,
        deds,
        f"robots.txt HTTP {rob.get('status_code')}, {rob.get('blocked_count', 0)}/12 AI crawlers blocked, sitemap declared={rob.get('has_sitemap_directive')}",
    )

    # 2. ai_discovery
    aid = dom["ai_discovery"]
    deds = []
    sc = 100.0
    if not aid["llms_txt"]["present"]:
        sc -= 45
        deds.append({"rule_id": "AID-01", "penalty": 45, "evidence": f"/llms.txt HTTP {aid['llms_txt']['status_code']}"})
    if not aid["llms_full_txt"]["present"]:
        sc -= 20
        deds.append({"rule_id": "AID-02", "penalty": 20, "evidence": f"/llms-full.txt HTTP {aid['llms_full_txt']['status_code']}"})
    if aid["llms_txt"].get("has_undefined_bug"):
        sc -= 25
        deds.append(
            {
                "rule_id": "AID-03",
                "penalty": 25,
                "evidence": f"/llms.txt contains template bug: {aid['llms_txt']['undefined_matches'][:5]}",
            }
        )
    if not aid["ai_json"]["present"]:
        sc -= 10
        deds.append({"rule_id": "AID-04", "penalty": 10, "evidence": f"/.well-known/ai.json HTTP {aid['ai_json']['status_code']}"})
    ml_llms_ok = sum(1 for k in ("llms_es_txt", "llms_fr_txt", "llms_ru_txt", "llms_ar_txt", "llms_zh_txt") if aid[k]["present"])
    add_dim(
        "ai_discovery",
        sc,
        deds,
        f"llms.txt={aid['llms_txt']['present']} (undefined_bug={aid['llms_txt']['has_undefined_bug']}), llms-full.txt={aid['llms_full_txt']['present']}, localized_llms={ml_llms_ok}/5, ai.json={aid['ai_json']['present']}",
    )

    # 3. crawl_indexability
    deds = []
    sc = 100.0
    failed_cnt = cov["pages_failed"]
    if sitemap_total > 0 and failed_cnt > 0:
        pen = round(50.0 * failed_cnt / sitemap_total, 1)
        sc -= pen
        deds.append({"rule_id": "IDX-01", "penalty": pen, "evidence": f"{failed_cnt}/{sitemap_total} sitemap URLs failed", "samples": sw["failed_pages"][:5]})
    noindex_pages = [p["url"] for p in pages if p.get("is_noindex")]
    if total_pages > 0 and noindex_pages:
        pen = round(30.0 * len(noindex_pages) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "IDX-02", "penalty": pen, "evidence": f"{len(noindex_pages)}/{total_pages} sitemap URLs have noindex", "samples": noindex_pages[:5]})
    bad_canon = [p["url"] for p in pages if not p.get("canonical_self_match")]
    if total_pages > 0 and bad_canon:
        pen = round(20.0 * len(bad_canon) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "IDX-03", "penalty": pen, "evidence": f"{len(bad_canon)}/{total_pages} pages canonical mismatch", "samples": bad_canon[:5]})
    add_dim(
        "crawl_indexability",
        sc,
        deds,
        f"{cov['pages_fetched_ok']}/{sitemap_total} HTTP 200 ({cov['coverage_pct']}%), noindex={len(noindex_pages)}, canonical_mismatch={len(bad_canon)}",
    )

    # 4. multilingual_hreflang
    deds = []
    sc = 100.0
    dup_hl_pages = [p["url"] for p in pages if p.get("duplicate_hreflangs")]
    if total_pages > 0 and dup_hl_pages:
        pen = round(40.0 * len(dup_hl_pages) / total_pages, 1)
        sc -= pen
        sample_detail = next((p["duplicate_hreflangs"] for p in pages if p.get("duplicate_hreflangs")), [])
        deds.append(
            {
                "rule_id": "I18N-01",
                "penalty": pen,
                "evidence": f"{len(dup_hl_pages)}/{total_pages} pages have duplicate conflicting hreflang tags (HTML + llms-xx.txt)",
                "samples": dup_hl_pages[:5],
                "example": sample_detail[:1],
            }
        )
    asym = sw.get("hreflang_asymmetry", [])
    if asym:
        pen = min(30.0, round(30.0 * len(asym) / max(1, total_pages), 1))
        sc -= pen
        deds.append({"rule_id": "I18N-02", "penalty": pen, "evidence": f"{len(asym)} hreflang asymmetry issues", "samples": asym[:5]})
    bad_lang_rtl = [p["url"] for p in pages if (not p.get("lang_matches_url")) or (not p.get("rtl_ok"))]
    if total_pages > 0 and bad_lang_rtl:
        pen = round(20.0 * len(bad_lang_rtl) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "I18N-03", "penalty": pen, "evidence": f"{len(bad_lang_rtl)}/{total_pages} pages lang/RTL mismatch", "samples": bad_lang_rtl[:5]})
    no_xdef = [p["url"] for p in pages if not p.get("has_x_default")]
    if total_pages > 0 and no_xdef:
        pen = round(10.0 * len(no_xdef) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "I18N-04", "penalty": pen, "evidence": f"{len(no_xdef)}/{total_pages} pages missing x-default", "samples": no_xdef[:5]})
    add_dim(
        "multilingual_hreflang",
        sc,
        deds,
        f"Languages={cov['languages_covered']}, duplicate_hreflang_pages={len(dup_hl_pages)}, asymmetry={len(asym)}, lang_rtl_mismatch={len(bad_lang_rtl)}",
    )

    # 5. schema_markup
    deds = []
    sc = 100.0
    no_schema = [p["url"] for p in pages if not p.get("schema_types")]
    if total_pages > 0 and no_schema:
        pen = round(30.0 * len(no_schema) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-01", "penalty": pen, "evidence": f"{len(no_schema)}/{total_pages} pages missing JSON-LD", "samples": no_schema[:5]})
    parse_err_pages = [p["url"] for p in pages if p.get("schema_parse_errors", 0) > 0]
    if total_pages > 0 and parse_err_pages:
        pen = round(20.0 * len(parse_err_pages) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-02", "penalty": pen, "evidence": f"{len(parse_err_pages)} pages have JSON-LD parse errors", "samples": parse_err_pages[:5]})
    no_schema_dates = [p["url"] for p in pages if not (p.get("schema_date_published") or p.get("schema_date_modified"))]
    if total_pages > 0 and no_schema_dates:
        pen = round(25.0 * len(no_schema_dates) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-03", "penalty": pen, "evidence": f"{len(no_schema_dates)}/{total_pages} pages lack schema datePublished/dateModified", "samples": no_schema_dates[:5]})
    bad_schema_lang = [
        p["url"]
        for p in pages
        if p.get("schema_in_languages") and not any(l.lower().startswith(p["url_locale"]) for l in p["schema_in_languages"])
    ]
    if total_pages > 0 and bad_schema_lang:
        pen = round(15.0 * len(bad_schema_lang) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-04", "penalty": pen, "evidence": f"{len(bad_schema_lang)}/{total_pages} pages have schema inLanguage mismatch", "samples": bad_schema_lang[:5]})
    acc_no_faq = [p["url"] for p in pages if p.get("has_accordion") and not p.get("has_faq_schema")]
    if total_pages > 0 and acc_no_faq:
        pen = round(10.0 * len(acc_no_faq) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-05", "penalty": pen, "evidence": f"{len(acc_no_faq)}/{total_pages} pages have accordion UI without FAQPage schema", "samples": acc_no_faq[:5]})
    add_dim(
        "schema_markup",
        sc,
        deds,
        f"JSON-LD present={total_pages - len(no_schema)}/{total_pages}, parse_errors={len(parse_err_pages)}, missing_dates={len(no_schema_dates)}/{total_pages}, accordion_without_FAQPage={len(acc_no_faq)}",
    )

    # 6. freshness_signals
    deds = []
    sc = 100.0
    lm_pct = cov["sitemap_lastmod_pct"]
    if lm_pct < 100.0:
        pen = round(40.0 * (1.0 - lm_pct / 100.0), 1)
        sc -= pen
        deds.append({"rule_id": "FRS-01", "penalty": pen, "evidence": f"sitemap.xml <lastmod> coverage is {cov['sitemap_lastmod_count']}/{sitemap_total} ({lm_pct}%)"})
    no_date_pages = [p["url"] for p in pages if not p.get("has_any_date")]
    if total_pages > 0 and no_date_pages:
        pen = round(60.0 * len(no_date_pages) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "FRS-02", "penalty": pen, "evidence": f"{len(no_date_pages)}/{total_pages} pages have no visible <time>, meta date, or schema date", "samples": no_date_pages[:8]})
    add_dim(
        "freshness_signals",
        sc,
        deds,
        f"sitemap lastmod={cov['sitemap_lastmod_count']}/{sitemap_total} ({lm_pct}%), pages_with_date={total_pages - len(no_date_pages)}/{total_pages}",
    )

    # 7. heading_structure
    deds = []
    sc = 100.0
    bad_h1 = [p["url"] for p in pages if p.get("h1_count") != 1]
    if total_pages > 0 and bad_h1:
        pen = round(35.0 * len(bad_h1) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "HDG-01", "penalty": pen, "evidence": f"{len(bad_h1)}/{total_pages} pages do not have exactly 1 H1", "samples": bad_h1[:5]})
    skipped_pages = [p["url"] for p in pages if p.get("skipped_levels")]
    if total_pages > 0 and skipped_pages:
        pen = round(45.0 * len(skipped_pages) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "HDG-02", "penalty": pen, "evidence": f"{len(skipped_pages)}/{total_pages} pages have skipped heading levels (e.g. H1->H3)", "samples": skipped_pages[:8]})
    total_h = sum(p.get("total_headings", 0) for p in pages)
    total_q = sum(p.get("question_headings_count", 0) for p in pages)
    q_pct = round(100.0 * total_q / total_h, 1) if total_h else 0.0
    if q_pct < 20.0:
        pen = round(20.0 * (1.0 - q_pct / 20.0), 1)
        sc -= pen
        deds.append({"rule_id": "HDG-03", "penalty": pen, "evidence": f"Sitewide question-heading ratio is {total_q}/{total_h} ({q_pct}%, target >= 20%)"})
    add_dim(
        "heading_structure",
        sc,
        deds,
        f"bad_h1={len(bad_h1)}/{total_pages}, skipped_levels={len(skipped_pages)}/{total_pages}, question_headings={total_q}/{total_h} ({q_pct}%)",
    )

    # 8. links_images_assets
    deds = []
    sc = 100.0
    broken_links = sw.get("broken_internal_links", [])
    if broken_links:
        pen = min(45.0, round(15.0 * len(broken_links), 1))
        sc -= pen
        deds.append({"rule_id": "AST-01", "penalty": pen, "evidence": f"{len(broken_links)} broken internal links found out of {cov['unique_internal_links_checked']} checked", "samples": broken_links[:8]})
    broken_imgs = sw.get("broken_images", [])
    if broken_imgs:
        pen = min(35.0, round(10.0 * len(broken_imgs), 1))
        sc -= pen
        deds.append({"rule_id": "AST-02", "penalty": pen, "evidence": f"{len(broken_imgs)} broken images found out of {cov['unique_images_checked']} checked", "samples": broken_imgs[:8]})
    pages_missing_alt = [p["url"] for p in pages if p.get("missing_alt_images")]
    if total_pages > 0 and pages_missing_alt:
        pen = round(20.0 * len(pages_missing_alt) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "AST-03", "penalty": pen, "evidence": f"{len(pages_missing_alt)}/{total_pages} pages have content images missing alt text", "samples": pages_missing_alt[:5]})
    add_dim(
        "links_images_assets",
        sc,
        deds,
        f"internal_links_checked={cov['unique_internal_links_checked']} (broken={len(broken_links)}), images_checked={cov['unique_images_checked']} (broken={len(broken_imgs)}), pages_missing_alt={len(pages_missing_alt)}",
    )

    # 9. eeat_citations
    deds = []
    sc = 100.0
    with_author = [p["url"] for p in pages if p.get("meta_author") or p.get("schema_authors")]
    if total_pages > 0 and len(with_author) < total_pages:
        pen = round(35.0 * (1.0 - len(with_author) / total_pages), 1)
        sc -= pen
        deds.append({"rule_id": "EEAT-01", "penalty": pen, "evidence": f"Author/editorial attribution present on only {len(with_author)}/{total_pages} pages"})
    with_person_or_review = [p["url"] for p in pages if p.get("has_person_or_physician_schema") or p.get("schema_reviewers")]
    if total_pages > 0 and len(with_person_or_review) < total_pages:
        pen = round(35.0 * (1.0 - len(with_person_or_review) / total_pages), 1)
        sc -= pen
        deds.append({"rule_id": "EEAT-02", "penalty": pen, "evidence": f"Person/Physician or reviewedBy schema present on {len(with_person_or_review)}/{total_pages} pages"})
    with_auth_cite = [p["url"] for p in pages if p.get("auth_external_links")]
    if total_pages > 0 and len(with_auth_cite) < total_pages:
        pen = round(30.0 * (1.0 - len(with_auth_cite) / total_pages), 1)
        sc -= pen
        deds.append({"rule_id": "EEAT-03", "penalty": pen, "evidence": f"Authoritative external citations (.gov/.edu/PubMed/guidelines/official hospitals) present on {len(with_auth_cite)}/{total_pages} pages"})
    add_dim(
        "eeat_citations",
        sc,
        deds,
        f"author_attr={len(with_author)}/{total_pages}, person_or_review_schema={len(with_person_or_review)}/{total_pages}, authoritative_citations={len(with_auth_cite)}/{total_pages}",
    )

    # 10. mobile_meta
    deds = []
    sc = 100.0
    bad_vp = [p["url"] for p in pages if not p.get("viewport_valid")]
    if total_pages > 0 and bad_vp:
        pen = round(40.0 * len(bad_vp) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "MOB-01", "penalty": pen, "evidence": f"{len(bad_vp)}/{total_pages} pages missing/invalid viewport meta", "samples": bad_vp[:5]})
    bad_og = [p["url"] for p in pages if p.get("og_complete", 0) < 4]
    if total_pages > 0 and bad_og:
        pen = round(35.0 * len(bad_og) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "MOB-02", "penalty": pen, "evidence": f"{len(bad_og)}/{total_pages} pages have incomplete OG tags (<4)", "samples": bad_og[:5]})
    bad_desc = [p["url"] for p in pages if not (50 <= p.get("meta_description_len", 0) <= 170)]
    if total_pages > 0 and bad_desc:
        pen = round(25.0 * len(bad_desc) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "MOB-03", "penalty": pen, "evidence": f"{len(bad_desc)}/{total_pages} pages have meta description outside 50-170 chars", "samples": bad_desc[:5]})
    add_dim(
        "mobile_meta",
        sc,
        deds,
        f"valid_viewport={total_pages - len(bad_vp)}/{total_pages}, complete_og={total_pages - len(bad_og)}/{total_pages}, good_meta_desc={total_pages - len(bad_desc)}/{total_pages}",
    )

    weighted_score = round(sum(d["score"] * d["weight"] for d in dim_results), 1)

    return {
        "scored_at_utc": datetime.now(timezone.utc).isoformat(),
        "rule_version": rules["rule_version"],
        "target_base_url": raw["target_base_url"],
        "coverage": cov,
        "page_404_hygiene": dom.get("page_404_hygiene"),
        "objective_technical_score": weighted_score,
        "objective_dimensions": dim_results,
        "subjective_evaluation": {
            "status": "Unknown (Not Evaluated)",
            "score": None,
            "note": "Model subjective content evaluation is intentionally decoupled from the objective technical score and was not run in deterministic mode.",
        },
        "untested_dimensions": rules["untested_dimensions_template"],
        "sitewide_failures": sw,
    }


def main():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    raw_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(base_dir, "logs", "full-crawl.json")
    rules_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "scoring_rules_v2.json")
    out_path = sys.argv[3] if len(sys.argv) > 3 else os.path.join(base_dir, "logs", "dynamic-scored.json")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    with open(raw_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    with open(rules_path, "r", encoding="utf-8") as f:
        rules = json.load(f)

    scored = score_crawl(raw, rules)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(scored, f, ensure_ascii=False, indent=2)

    print(f"RULE_VERSION={scored['rule_version']} | COVERAGE={scored['coverage']['pages_fetched_ok']}/{scored['coverage']['sitemap_urls_discovered']} ({scored['coverage']['coverage_pct']}%)")
    print(f"OBJECTIVE_TECHNICAL_SCORE={scored['objective_technical_score']}/100 | SUBJECTIVE={scored['subjective_evaluation']['status']}")
    for d in scored["objective_dimensions"]:
        print(f"  [{d['status']:7s}] {d['category']:48s} {d['score']:5.1f} (w={d['weight']}) | {d['evidence_summary']}")
    print(f"Saved dynamic scored output to: {out_path}")


if __name__ == "__main__":
    main()
