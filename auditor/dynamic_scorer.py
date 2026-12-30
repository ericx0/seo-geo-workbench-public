"""
Dynamic, Versioned, Evidence-Driven SEO/GEO & Medical Compliance Scoring Engine (v3.0.0)
- Supports both scoring_rules_v2.json (10 dims) and scoring_rules_v3.json (12 dims).
- Computes 100% of objective scores dynamically from full-sitemap crawl JSON.
- Zero hardcoded page scores.
- Separates Objective Technical Score from Subjective Model Evaluation (Unknown if absent).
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
    sitemap_total = cov.get("sitemap_urls_sampled") or cov["sitemap_urls_discovered"]

    dim_weights = {d["id"]: d["weight"] for d in rules["objective_dimensions"]}
    dim_names = {d["id"]: d["name"] for d in rules["objective_dimensions"]}
    dim_results = []

    def add_dim(dim_id: str, score: float, deductions: list, evidence_summary: str):
        if dim_id not in dim_weights:
            return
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
    llms_main = aid.get("llms_txt", {"present": False, "status_code": None, "has_undefined_bug": False})
    llms_full = aid.get("llms_full_txt", {"present": False, "status_code": None})
    ai_json = aid.get("ai_json", {"present": False, "status_code": None})
    if not llms_main.get("present"):
        sc -= 45
        deds.append({"rule_id": "AID-01", "penalty": 45, "evidence": f"/llms.txt HTTP {llms_main.get('status_code')}"})
    if not llms_full.get("present"):
        sc -= 20
        deds.append({"rule_id": "AID-02", "penalty": 20, "evidence": f"/llms-full.txt HTTP {llms_full.get('status_code')}"})
    if llms_main.get("has_undefined_bug"):
        sc -= 25
        deds.append(
            {
                "rule_id": "AID-03",
                "penalty": 25,
                "evidence": f"/llms.txt contains template bug: {llms_main.get('undefined_matches', [])[:5]}",
            }
        )
    if not ai_json.get("present"):
        sc -= 10
        deds.append({"rule_id": "AID-04", "penalty": 10, "evidence": f"/.well-known/ai.json HTTP {ai_json.get('status_code')}"})
    localized_keys = [k for k in aid.keys() if k.startswith("llms_") and k not in ("llms_txt", "llms_full_txt")]
    ml_llms_ok = sum(1 for k in localized_keys if aid[k].get("present"))
    add_dim(
        "ai_discovery",
        sc,
        deds,
        f"llms.txt={llms_main.get('present')} (undefined_bug={llms_main.get('has_undefined_bug')}), llms-full.txt={llms_full.get('present')}, localized_llms={ml_llms_ok}/{len(localized_keys)}, ai.json={ai_json.get('present')}",
    )

    # 3. crawl_indexability
    deds = []
    sc = 100.0
    failed_cnt = cov["pages_failed"]
    if total_pages == 0:
        sc = 0.0
        sm_errs = dom.get("sitemap_errors", [])
        deds.append(
            {
                "rule_id": "IDX-00",
                "penalty": 100,
                "evidence": f"0 pages crawled (sitemap_urls_discovered={cov['sitemap_urls_discovered']}, sitemap_errors={sm_errs[:2]})",
            }
        )
    elif sitemap_total > 0 and failed_cnt > 0:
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
                "evidence": f"{len(dup_hl_pages)}/{total_pages} pages have duplicate conflicting hreflang tags",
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

    # 5. schema_markup (with v3 SCH-06 medical vertical schema)
    deds = []
    sc = 100.0
    is_v3 = rules.get("rule_version", "2.0.0").startswith("3.")
    no_schema = [p["url"] for p in pages if not p.get("schema_types")]
    if total_pages > 0 and no_schema:
        max_p = 25.0 if is_v3 else 30.0
        pen = round(max_p * len(no_schema) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-01", "penalty": pen, "evidence": f"{len(no_schema)}/{total_pages} pages missing JSON-LD", "samples": no_schema[:5]})
    parse_err_pages = [p["url"] for p in pages if p.get("schema_parse_errors", 0) > 0]
    if total_pages > 0 and parse_err_pages:
        pen = round(20.0 * len(parse_err_pages) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-02", "penalty": pen, "evidence": f"{len(parse_err_pages)} pages have JSON-LD parse errors", "samples": parse_err_pages[:5]})
    no_schema_dates = [p["url"] for p in pages if not (p.get("schema_date_published") or p.get("schema_date_modified"))]
    if total_pages > 0 and no_schema_dates:
        max_p = 20.0 if is_v3 else 25.0
        pen = round(max_p * len(no_schema_dates) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-03", "penalty": pen, "evidence": f"{len(no_schema_dates)}/{total_pages} pages lack schema datePublished/dateModified", "samples": no_schema_dates[:5]})
    bad_schema_lang = [
        p["url"]
        for p in pages
        if p.get("schema_in_languages") and not any(l.lower().startswith(p["url_locale"]) for l in p["schema_in_languages"])
    ]
    if total_pages > 0 and bad_schema_lang:
        max_p = 10.0 if is_v3 else 15.0
        pen = round(max_p * len(bad_schema_lang) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-04", "penalty": pen, "evidence": f"{len(bad_schema_lang)}/{total_pages} pages have schema inLanguage mismatch", "samples": bad_schema_lang[:5]})
    acc_no_faq = [p["url"] for p in pages if p.get("has_accordion") and not p.get("has_faq_schema")]
    if total_pages > 0 and acc_no_faq:
        pen = round(10.0 * len(acc_no_faq) / total_pages, 1)
        sc -= pen
        deds.append({"rule_id": "SCH-05", "penalty": pen, "evidence": f"{len(acc_no_faq)}/{total_pages} pages have accordion UI without FAQPage schema", "samples": acc_no_faq[:5]})
    med_expected = [p for p in pages if p.get("medical_schema_expected")]
    med_missing = [p["url"] for p in med_expected if not p.get("has_medical_vertical_schema")]
    if is_v3 and med_expected and med_missing:
        pen = round(15.0 * len(med_missing) / len(med_expected), 1)
        sc -= pen
        deds.append(
            {
                "rule_id": "SCH-06",
                "penalty": pen,
                "evidence": f"{len(med_missing)}/{len(med_expected)} target medical/drug routes lack vertical schema (Drug/MedicalWebPage/Hospital)",
                "samples": med_missing[:5],
            }
        )
    add_dim(
        "schema_markup",
        sc,
        deds,
        f"JSON-LD present={total_pages - len(no_schema)}/{total_pages}, parse_errors={len(parse_err_pages)}, missing_dates={len(no_schema_dates)}/{total_pages}, med_vertical_ok={len(med_expected) - len(med_missing)}/{len(med_expected)}",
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
        deds.append({"rule_id": "EEAT-03", "penalty": pen, "evidence": f"Authoritative medical citations present on {len(with_auth_cite)}/{total_pages} pages"})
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

    # 11. content_quality_geo (v3)
    if "content_quality_geo" in dim_weights:
        deds = []
        sc = 100.0
        dup_titles = sw.get("duplicate_titles", [])
        dup_descs = sw.get("duplicate_meta_descriptions", [])
        dup_title_urls = sum(g["count"] - 1 for g in dup_titles)
        dup_desc_urls = sum(g["count"] - 1 for g in dup_descs)
        if total_pages > 0 and dup_title_urls > 0:
            pen = min(35.0, round(35.0 * dup_title_urls / max(1, total_pages) * 4.0, 1))
            sc -= pen
            deds.append(
                {
                    "rule_id": "GEO-01",
                    "penalty": pen,
                    "evidence": f"{len(dup_titles)} duplicate <title> collision groups ({dup_title_urls} redundant pages)",
                    "samples": [g["urls"][0] for g in dup_titles[:5]],
                }
            )
        if total_pages > 0 and dup_desc_urls > 0:
            pen = min(25.0, round(25.0 * dup_desc_urls / max(1, total_pages) * 4.0, 1))
            sc -= pen
            deds.append(
                {
                    "rule_id": "GEO-02",
                    "penalty": pen,
                    "evidence": f"{len(dup_descs)} duplicate meta description groups ({dup_desc_urls} redundant pages)",
                    "samples": [g["urls"][0] for g in dup_descs[:5]],
                }
            )
        thin_pages = [p["url"] for p in pages if p.get("is_thin_content")]
        if total_pages > 0 and thin_pages:
            pen = round(25.0 * len(thin_pages) / total_pages, 1)
            sc -= pen
            deds.append(
                {
                    "rule_id": "GEO-03",
                    "penalty": pen,
                    "evidence": f"{len(thin_pages)}/{total_pages} pages below minimum word count (thin content)",
                    "samples": thin_pages[:5],
                }
            )
        non_geo = [p["url"] for p in pages if not p.get("geo_extractable")]
        if total_pages > 0 and non_geo:
            pen = round(15.0 * len(non_geo) / total_pages, 1)
            sc -= pen
            deds.append(
                {
                    "rule_id": "GEO-04",
                    "penalty": pen,
                    "evidence": f"{len(non_geo)}/{total_pages} pages lack GEO extractability signals (table/clinical IDs/concise lead)",
                    "samples": non_geo[:5],
                }
            )
        add_dim(
            "content_quality_geo",
            sc,
            deds,
            f"dup_titles={len(dup_titles)}, dup_meta_desc={len(dup_descs)}, thin_pages={len(thin_pages)}/{total_pages}, geo_extractable={total_pages - len(non_geo)}/{total_pages}",
        )

    # 12. compliance_redlines (v3)
    if "compliance_redlines" in dim_weights:
        deds = []
        sc = 100.0
        comp_hits = sw.get("compliance_violations", [])
        crit_hits = [h for h in comp_hits if h.get("severity") == "critical"]
        high_hits = [h for h in comp_hits if h.get("severity") != "critical"]
        if crit_hits:
            pen = min(70.0, round(25.0 * len(crit_hits), 1))
            sc -= pen
            deds.append(
                {
                    "rule_id": "CMP-01",
                    "penalty": pen,
                    "evidence": f"{len(crit_hits)} CRITICAL compliance violations (old pricing / military hospital / brand leak)",
                    "samples": [f"{h['rule_id']} @ {h['url']} ({h['match']})" for h in crit_hits[:6]],
                }
            )
        if high_hits:
            pen = min(30.0, round(10.0 * len(high_hits), 1))
            sc -= pen
            deds.append(
                {
                    "rule_id": "CMP-02",
                    "penalty": pen,
                    "evidence": f"{len(high_hits)} HIGH compliance violations (out-of-scope city/hospital references)",
                    "samples": [f"{h['rule_id']} @ {h['url']} ({h['match']})" for h in high_hits[:6]],
                }
            )
        add_dim(
            "compliance_redlines",
            sc,
            deds,
            f"critical={len(crit_hits)}, high={len(high_hits)} (0 violations required)",
        )

    total_weight = sum(d["weight"] for d in dim_results) or 1.0
    weighted_score = round(sum(d["score"] * d["weight"] for d in dim_results) / total_weight, 1)

    return {
        "scored_at_utc": datetime.now(timezone.utc).isoformat(),
        "rule_version": rules["rule_version"],
        "site_id": raw.get("site_id", "unknown"),
        "brand_name": raw.get("brand_name", raw["target_base_url"]),
        "target_base_url": raw["target_base_url"],
        "coverage": cov,
        "route_bucket_summary": raw.get("route_bucket_summary", []),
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
    auditor_dir = os.path.dirname(os.path.abspath(__file__))
    default_rules = os.path.join(auditor_dir, "scoring_rules_v3.json")
    if not os.path.exists(default_rules):
        default_rules = os.path.join(auditor_dir, "scoring_rules_v2.json")

    raw_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(base_dir, "logs", "full-crawl.json")
    rules_path = sys.argv[2] if len(sys.argv) > 2 else default_rules
    out_path = sys.argv[3] if len(sys.argv) > 3 else os.path.join(base_dir, "logs", "dynamic-scored.json")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    with open(raw_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    with open(rules_path, "r", encoding="utf-8") as f:
        rules = json.load(f)

    scored = score_crawl(raw, rules)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(scored, f, ensure_ascii=False, indent=2)

    print(
        f"RULE_VERSION={scored['rule_version']} | SITE={scored['site_id']} | "
        f"COVERAGE={scored['coverage']['pages_fetched_ok']}/{scored['coverage'].get('sitemap_urls_sampled', scored['coverage']['sitemap_urls_discovered'])} ({scored['coverage']['coverage_pct']}%)"
    )
    print(f"OBJECTIVE_TECHNICAL_SCORE={scored['objective_technical_score']}/100 | SUBJECTIVE={scored['subjective_evaluation']['status']}")
    for d in scored["objective_dimensions"]:
        print(f"  [{d['status']:7s}] {d['category']:52s} {d['score']:5.1f} (w={d['weight']:.2f}) | {d['evidence_summary']}")
    print(f"Saved dynamic scored output to: {out_path}")


if __name__ == "__main__":
    main()
