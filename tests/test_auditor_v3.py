"""Offline regression tests for v3 medical/SEO/GEO auditor, scorer, and cross-site guard."""
import json
import os
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "auditor"))

import cross_site_audit
import dynamic_scorer
import full_site_audit
import generate_report
import keyword_router


def _sample_crawl(site_id: str, brand: str, base_url: str, pages: list[dict], comp_hits: list[dict] | None = None):
    return {
        "audit_timestamp_utc": "2026-12-30T00:00:00+00:00",
        "site_id": site_id,
        "brand_name": brand,
        "target_base_url": base_url,
        "sitemap_url": f"{base_url}/sitemap.xml",
        "coverage": {
            "sitemap_urls_discovered": len(pages),
            "sitemap_urls_sampled": len(pages),
            "pages_fetched_ok": len(pages),
            "pages_failed": 0,
            "coverage_pct": 100.0,
            "languages_covered": {"en": len(pages)},
            "sitemap_lastmod_count": len(pages),
            "sitemap_lastmod_pct": 100.0,
            "unique_internal_links_checked": 10,
            "unique_images_checked": 5,
            "unique_drug_slugs_discovered": sum(1 for p in pages if p.get("drug_slug")),
        },
        "route_bucket_summary": [],
        "domain_level": {
            "robots": {"found": True, "status_code": 200, "wildcard_disallow_all": False, "blocked_bots": [], "blocked_count": 0, "has_sitemap_directive": True},
            "ai_discovery": {
                "llms_txt": {"present": True, "status_code": 200, "has_undefined_bug": False},
                "llms_full_txt": {"present": True, "status_code": 200},
                "ai_json": {"present": True, "status_code": 200},
            },
            "sitemap_errors": [],
            "page_404_hygiene": {"status_code": 404, "has_noindex": True, "has_canonical": False, "has_hreflang": False},
        },
        "sitewide_issues": {
            "failed_pages": [],
            "hreflang_asymmetry": [],
            "broken_internal_links": [],
            "broken_images": [],
            "duplicate_titles": [],
            "duplicate_meta_descriptions": [],
            "compliance_violations": comp_hits or [],
        },
        "pages": pages,
    }


def _page(url: str, drug_slug: str, title: str, meta: str, excerpt: str, schema_types=None):
    return {
        "url": url,
        "fetch_ok": True,
        "url_locale": "en",
        "drug_slug": drug_slug,
        "title": title,
        "meta_description": meta,
        "meta_description_len": len(meta),
        "is_noindex": False,
        "canonical_self_match": True,
        "duplicate_hreflangs": [],
        "lang_matches_url": True,
        "rtl_ok": True,
        "has_x_default": True,
        "schema_types": schema_types or ["Drug", "MedicalWebPage", "Person"],
        "schema_parse_errors": 0,
        "schema_date_published": "2026-12-20",
        "schema_date_modified": "2026-12-29",
        "schema_in_languages": ["en"],
        "has_accordion": False,
        "has_faq_schema": True,
        "has_person_or_physician_schema": True,
        "medical_schema_expected": True,
        "has_medical_vertical_schema": True,
        "has_any_date": True,
        "h1_count": 1,
        "total_headings": 5,
        "skipped_levels": [],
        "question_headings_count": 2,
        "missing_alt_images": [],
        "meta_author": "Clinical Editorial Team",
        "schema_authors": ["Clinical Editorial Team"],
        "schema_reviewers": ["Dr. Reviewer"],
        "auth_external_links": ["https://www.nmpa.gov.cn/"],
        "viewport_valid": True,
        "og_complete": 4,
        "word_count": 650,
        "is_thin_content": False,
        "geo_extractable": True,
        "compliance_hits": [],
        "text_excerpt": excerpt,
    }


def test_v3_scoring_and_compliance():
    with open(os.path.join(REPO_ROOT, "auditor", "scoring_rules_v3.json"), "r", encoding="utf-8") as f:
        rules = json.load(f)
    # Verify weights sum to 1.00
    assert abs(sum(d["weight"] for d in rules["objective_dimensions"]) - 1.0) < 1e-6

    p1 = _page(
        "https://linkchinamed.com/treatments/specialty-drugs/sunvozertinib-egfr-exon20ins",
        "sunvozertinib-egfr-exon20ins",
        "Sunvozertinib (DZD9008) in Beijing China — LinkChinaMed",
        "Access NMPA-approved Sunvozertinib in Beijing Grade-3A hospitals with transparent coordination fees and customs documentation.",
        "Sunvozertinib is an oral EGFR exon 20 insertion inhibitor approved by NMPA in China with Beijing hospital coordination.",
    )
    clean_crawl = _sample_crawl("linkchinamed", "LinkChinaMed", "https://linkchinamed.com", [p1])
    scored_clean = dynamic_scorer.score_crawl(clean_crawl, rules)
    assert scored_clean["objective_technical_score"] == 100.0, scored_clean["objective_technical_score"]

    # Inject a critical compliance violation ($699 legacy pricing)
    comp_hit = {
        "rule_id": "COMP-PRICE-OLD",
        "severity": "critical",
        "description": "Discontinued $699 pricing leaked",
        "url": p1["url"],
        "match": "$699",
        "snippet": "service fee $699",
    }
    bad_crawl = _sample_crawl("linkchinamed", "LinkChinaMed", "https://linkchinamed.com", [p1], comp_hits=[comp_hit])
    scored_bad = dynamic_scorer.score_crawl(bad_crawl, rules)
    comp_dim = next(d for d in scored_bad["objective_dimensions"] if d["id"] == "compliance_redlines")
    assert comp_dim["score"] == 75.0
    assert comp_dim["deductions"][0]["rule_id"] == "CMP-01"

    # Verify zero-page crawl fails crawl_indexability instead of silent 100.0
    empty_crawl = _sample_crawl("linkchinamed", "LinkChinaMed", "https://linkchinamed.com", [])
    empty_crawl["domain_level"]["sitemap_errors"] = [{"url": "https://linkchinamed.com/sitemap.xml", "status_code": 403}]
    scored_empty = dynamic_scorer.score_crawl(empty_crawl, rules)
    idx_dim = next(d for d in scored_empty["objective_dimensions"] if d["id"] == "crawl_indexability")
    assert idx_dim["score"] == 0.0 and idx_dim["deductions"][0]["rule_id"] == "IDX-00"

    # Verify HTML report renders without error
    with tempfile.TemporaryDirectory() as tmp:
        out_html = os.path.join(tmp, "report.html")
        generate_report.render_html(scored_bad, out_html)
        assert os.path.getsize(out_html) > 1000


def test_compliance_redline_scanner():
    profile = full_site_audit.load_profile(os.path.join(REPO_ROOT, "sites", "linkchinamed.json"), "https://linkchinamed.com")
    hits = full_site_audit.check_compliance_redlines(
        "https://linkchinamed.com/treatments/specialty-drugs/sunvozertinib",
        "Book our $699 package at 301 Hospital with Truexmed support.",
        "<div>hospital-sh-zhongshan</div>",
        profile,
    )
    hit_ids = {h["rule_id"] for h in hits}
    assert {"COMP-PRICE-OLD", "COMP-MILITARY", "COMP-BRAND-LEAK", "COMP-NON-BJ-DRUG"} <= hit_ids


def test_cross_site_anti_duplicate_and_catalog_diff():
    lcm_page = _page(
        "https://linkchinamed.com/treatments/specialty-drugs/sunvozertinib-egfr-exon20ins",
        "sunvozertinib-egfr-exon20ins",
        "Sunvozertinib in Beijing Grade-3A Hospitals | LinkChinaMed",
        "Coordinate an in-person Beijing oncology visit to obtain NMPA-approved Sunvozertinib with zero drug markup.",
        "LinkChinaMed coordinates in-person oncology consultations at Beijing public Grade-3A hospitals for EGFR exon 20 insertion NSCLC patients seeking Sunvozertinib prescriptions.",
    )
    # Distinct Truexmed page (should PASS)
    tx_distinct = _page(
        "https://truexmed.com/medications/sunvozertinib",
        "sunvozertinib",
        "Sunvozertinib Reference Pricing & DTP Pharmacy Access | Truexmed",
        "Compare China DTP pharmacy pricing for Sunvozertinib tablets with verified customs carry-home documentation.",
        "Truexmed provides transparent Beijing DTP pharmacy reference pricing, dosage schedules, cold-chain rules, and personal-use customs checklists for Sunvozertinib.",
    )
    tx_extra = _page(
        "https://truexmed.com/medications/ivonescimab",
        "ivonescimab",
        "Ivonescimab (AK112) Pricing & Access | Truexmed",
        "Bispecific PD-1/VEGF antibody Ivonescimab access guide in China.",
        "Ivonescimab is a first-in-class PD-1/VEGF bispecific antibody available in China. Operated by LinkChinaMed Inc. (Delaware, USA).",
    )
    ca = _sample_crawl("linkchinamed", "LinkChinaMed", "https://linkchinamed.com", [lcm_page])
    cb = _sample_crawl("truexmed", "Truexmed", "https://truexmed.com", [tx_distinct, tx_extra])
    res_pass = cross_site_audit.compare_sites(ca, cb)
    assert res_pass["overall_status"] == "PASS", res_pass
    assert res_pass["catalog_diff"]["only_in_site_b"] == ["ivonescimab"]
    assert res_pass["catalog_diff"]["shared_molecules_count"] == 1

    # Duplicate content + brand leakage (should FAIL)
    tx_dup = _page(
        "https://truexmed.com/medications/sunvozertinib",
        "sunvozertinib",
        lcm_page["title"],
        lcm_page["meta_description"],
        lcm_page["text_excerpt"],
    )
    cb_bad = _sample_crawl("truexmed", "Truexmed", "https://truexmed.com", [tx_dup])
    res_fail = cross_site_audit.compare_sites(ca, cb_bad)
    assert res_fail["overall_status"] == "FAIL"
    assert res_fail["similarity_summary"]["critical_collisions"] == 1
    assert len(res_fail["brand_isolation"]["brand_a_leaked_on_site_b"]) == 1


def test_keyword_router_dual_site_split():
    kws = [
        {"query": "Beijing Tiantan Hospital appointment for international patients", "score": 95, "category": "proxy"},
        {"query": "Sunvozertinib cost comparison us vs china", "score": 95, "category": "chaperone"},
        {"query": "Mounjaro price in China DTP pharmacy", "score": 88, "category": "chaperone"},
    ]
    res = keyword_router.route_keywords(kws)
    by_q = {r["query"]: r for r in res["all_routed"]}
    assert by_q["Beijing Tiantan Hospital appointment for international patients"]["primary_site"] == "linkchinamed"
    assert by_q["Beijing Tiantan Hospital appointment for international patients"]["secondary_site"] is None
    assert by_q["Sunvozertinib cost comparison us vs china"]["primary_site"] == "truexmed"
    assert by_q["Sunvozertinib cost comparison us vs china"]["secondary_site"] == "linkchinamed"
    assert by_q["Mounjaro price in China DTP pharmacy"]["primary_site"] == "truexmed"
    card = keyword_router.build_lark_card(res, lcm_score=85.0, tx_score=78.5)
    assert card["msg_type"] == "interactive"


if __name__ == "__main__":
    test_v3_scoring_and_compliance()
    test_compliance_redline_scanner()
    test_cross_site_anti_duplicate_and_catalog_diff()
    test_keyword_router_dual_site_split()
    print("ALL V3 AUDITOR & CROSS-SITE TESTS PASSED")
