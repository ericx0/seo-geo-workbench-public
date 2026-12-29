"""
Full-Sitemap Read-Only Technical SEO & GEO Crawler (Dynamic, Zero Hardcoding)
- Dynamically discovers ALL URLs from sitemap.xml (supports sitemap index recursively).
- Read-only HTTP crawl across all discovered URLs and languages.
- Checks canonical, hreflang (including duplicate conflict & bidirectional symmetry),
  JSON-LD Schema, heading hierarchy, internal broken links, images (alt & HTTP status),
  indexability, freshness/lastmod, E-E-A-T structural signals, and mobile viewport/RTL.
- Never modifies any target site or local source code.
"""

import collections
import concurrent.futures
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

USER_AGENT = "Mozilla/5.0 (compatible; SEO-GEO-ReadOnly-Auditor/2.0)"
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}

AI_BOTS = [
    "GPTBot",
    "ChatGPT-User",
    "OAI-SearchBot",
    "ClaudeBot",
    "anthropic-ai",
    "PerplexityBot",
    "GoogleOther",
    "Google-Extended",
    "Amazonbot",
    "Applebot-Extended",
    "Bytespider",
    "CCBot",
]

AUTH_DOMAINS = (
    ".gov",
    ".edu",
    "pubmed.ncbi.nlm.nih.gov",
    "who.int",
    "escardio.org",
    "heart.org",
    "acc.org",
    "fuwaihospital.org",
    "fuwai.com",
    "anzhen.org",
    "bjazyy.com",
    "nejm.org",
    "thelancet.com",
    "jamanetwork.com",
)


def norm_url(u: str) -> str:
    return u.split("#")[0].strip()


def fetch_url(url: str, timeout: int = 15, method: str = "GET"):
    t0 = time.perf_counter()
    try:
        if method == "HEAD":
            r = requests.head(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
            if r.status_code in (405, 403, 501):
                r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True, stream=True)
        else:
            r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "ok": True,
            "url": url,
            "final_url": r.url,
            "status_code": r.status_code,
            "redirect_count": len(r.history),
            "content_type": r.headers.get("Content-Type", ""),
            "x_robots_tag": r.headers.get("X-Robots-Tag", ""),
            "latency_ms": ms,
            "text": r.text if method == "GET" else "",
        }
    except Exception as e:
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "ok": False,
            "url": url,
            "final_url": None,
            "status_code": None,
            "redirect_count": 0,
            "content_type": "",
            "x_robots_tag": "",
            "latency_ms": ms,
            "text": "",
            "error": repr(e),
        }


def parse_robots(base_url: str):
    res = fetch_url(f"{base_url}/robots.txt")
    if not res["ok"] or res["status_code"] != 200:
        return {
            "found": False,
            "status_code": res["status_code"],
            "wildcard_disallow_all": False,
            "blocked_bots": [],
            "bot_status": {},
            "has_sitemap_directive": False,
            "sitemaps": [],
            "error": res.get("error"),
        }

    text = res["text"]
    lines = [ln.split("#", 1)[0].strip() for ln in text.splitlines()]
    rules = collections.defaultdict(list)
    current_agents = []
    sitemaps = []

    for ln in lines:
        if not ln:
            continue
        low = ln.lower()
        if low.startswith("sitemap:"):
            sitemaps.append(ln.split(":", 1)[1].strip())
        elif low.startswith("user-agent:"):
            agent = ln.split(":", 1)[1].strip().lower()
            current_agents.append(agent)
        elif low.startswith("disallow:") or low.startswith("allow:"):
            directive, val = ln.split(":", 1)
            for a in current_agents:
                rules[a].append((directive.strip().lower(), val.strip()))
        else:
            current_agents = []

    # Re-parse properly resetting agents on non-agent after rules
    rules = collections.defaultdict(list)
    current_agents = []
    seen_rule = False
    for ln in lines:
        if not ln:
            continue
        low = ln.lower()
        if low.startswith("user-agent:"):
            if seen_rule:
                current_agents = []
                seen_rule = False
            current_agents.append(ln.split(":", 1)[1].strip().lower())
        elif low.startswith("disallow:") or low.startswith("allow:"):
            seen_rule = True
            directive, val = ln.split(":", 1)
            for a in current_agents:
                rules[a].append((directive.strip().lower(), val.strip()))

    def is_blocked(agent_name: str):
        key = agent_name.lower()
        agent_rules = rules.get(key)
        if agent_rules is not None:
            has_allow_root = any(d == "allow" and v == "/" for d, v in agent_rules)
            has_disallow_root = any(d == "disallow" and v == "/" for d, v in agent_rules)
            if has_disallow_root and not has_allow_root:
                return "Blocked"
            return "Allowed"
        wc = rules.get("*", [])
        has_disallow_root = any(d == "disallow" and v == "/" for d, v in wc)
        has_allow_root = any(d == "allow" and v == "/" for d, v in wc)
        if has_disallow_root and not has_allow_root:
            return "Blocked (Wildcard)"
        return "Not Mentioned (Wildcard Allowed)"

    bot_status = {b: is_blocked(b) for b in AI_BOTS}
    blocked = [b for b, st in bot_status.items() if st.startswith("Blocked")]
    wc_rules = rules.get("*", [])
    wc_disallow_all = any(d == "disallow" and v == "/" for d, v in wc_rules) and not any(
        d == "allow" and v == "/" for d, v in wc_rules
    )

    return {
        "found": True,
        "status_code": 200,
        "wildcard_disallow_all": wc_disallow_all,
        "blocked_bots": blocked,
        "blocked_count": len(blocked),
        "bot_status": bot_status,
        "has_sitemap_directive": len(sitemaps) > 0,
        "sitemaps": sitemaps,
    }


def fetch_sitemap_recursive(sitemap_url: str, seen=None):
    if seen is None:
        seen = set()
    if sitemap_url in seen:
        return [], []
    seen.add(sitemap_url)

    res = fetch_url(sitemap_url)
    if not res["ok"] or res["status_code"] != 200:
        return [], [{"url": sitemap_url, "status_code": res["status_code"], "error": res.get("error")}]

    entries = []
    errors = []
    try:
        root = ET.fromstring(res["text"])
    except ET.ParseError as e:
        return [], [{"url": sitemap_url, "error": f"XML ParseError: {e}"}]

    tag = root.tag.lower()
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9", "x": "http://www.w3.org/1999/xhtml"}
    if tag.endswith("sitemapindex"):
        for sm in root.findall("s:sitemap", ns):
            loc = sm.findtext("s:loc", "", ns).strip()
            if loc:
                sub_e, sub_err = fetch_sitemap_recursive(loc, seen)
                entries.extend(sub_e)
                errors.extend(sub_err)
    else:
        for u in root.findall("s:url", ns):
            loc = u.findtext("s:loc", "", ns).strip()
            lastmod = u.findtext("s:lastmod", "", ns).strip() or None
            alts = [
                {"hreflang": l.attrib.get("hreflang", ""), "href": l.attrib.get("href", "")}
                for l in u.findall("x:link", ns)
                if l.attrib.get("hreflang")
            ]
            if loc:
                entries.append({"loc": loc, "lastmod": lastmod, "sitemap_hreflangs": alts})
    return entries, errors


def check_ai_discovery(base_url: str):
    files = {
        "llms_txt": f"{base_url}/llms.txt",
        "llms_full_txt": f"{base_url}/llms-full.txt",
        "ai_json": f"{base_url}/.well-known/ai.json",
        "llms_es_txt": f"{base_url}/llms-es.txt",
        "llms_fr_txt": f"{base_url}/llms-fr.txt",
        "llms_ru_txt": f"{base_url}/llms-ru.txt",
        "llms_ar_txt": f"{base_url}/llms-ar.txt",
        "llms_zh_txt": f"{base_url}/llms-zh.txt",
    }
    out = {}
    for key, u in files.items():
        r = fetch_url(u)
        text = r["text"] if r["status_code"] == 200 else ""
        has_undefined_bug = bool(re.search(r"\bundefined\s*\(", text))
        out[key] = {
            "url": u,
            "status_code": r["status_code"],
            "present": r["status_code"] == 200,
            "bytes": len(text.encode("utf-8")) if text else 0,
            "has_undefined_bug": has_undefined_bug,
            "undefined_matches": re.findall(r".{0,25}\bundefined\s*\(.{0,35}", text)[:10] if has_undefined_bug else [],
        }
    return out


def detect_url_locale(url: str) -> str:
    path = urlparse(url).path.lstrip("/")
    first = path.split("/")[0] if path else ""
    if first in ("es", "fr", "ru", "ar", "zh"):
        return first
    return "en"


def analyze_page(entry: dict, base_url: str, base_host: str):
    url = entry["loc"]
    r = fetch_url(url, timeout=20, method="GET")
    url_locale = detect_url_locale(url)

    base_record = {
        "url": url,
        "final_url": r["final_url"],
        "status_code": r["status_code"],
        "redirect_count": r["redirect_count"],
        "latency_ms": r["latency_ms"],
        "url_locale": url_locale,
        "sitemap_lastmod": entry.get("lastmod"),
        "sitemap_hreflang_count": len(entry.get("sitemap_hreflangs", [])),
        "fetch_ok": r["ok"] and r["status_code"] == 200,
        "error": r.get("error"),
    }
    if not base_record["fetch_ok"]:
        return base_record

    html = r["text"]
    soup = BeautifulSoup(html, "lxml")

    # Language & RTL
    html_tag = soup.find("html")
    html_lang = (html_tag.get("lang") or "").strip() if html_tag else ""
    html_dir = (html_tag.get("dir") or "").strip().lower() if html_tag else ""

    # Title & Meta
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    meta_desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    meta_desc = (meta_desc_tag.get("content") or "").strip() if meta_desc_tag else ""
    meta_robots_tag = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.I)})
    meta_robots = (meta_robots_tag.get("content") or "").strip().lower() if meta_robots_tag else ""
    meta_author_tag = soup.find("meta", attrs={"name": re.compile(r"^author$", re.I)})
    meta_author = (meta_author_tag.get("content") or "").strip() if meta_author_tag else ""
    viewport_tag = soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)})
    viewport = (viewport_tag.get("content") or "").strip() if viewport_tag else ""

    is_noindex = ("noindex" in meta_robots) or ("noindex" in (r["x_robots_tag"] or "").lower())

    # OpenGraph
    og = {}
    for prop in ("og:title", "og:description", "og:type", "og:image"):
        t = soup.find("meta", attrs={"property": prop})
        og[prop] = (t.get("content") or "").strip() if t else ""
    og_complete = sum(1 for v in og.values() if v)

    # Canonical
    canon_tag = soup.find("link", rel=lambda v: v and "canonical" in ([v] if isinstance(v, str) else v))
    canonical = (canon_tag.get("href") or "").strip() if canon_tag else ""
    canonical_abs = urljoin(r["final_url"], canonical) if canonical else ""
    canonical_self_match = (canonical_abs.rstrip("/") == r["final_url"].rstrip("/")) and (
        canonical_abs == r["final_url"]
    )

    # Hreflang (ALL alternate links carrying hreflang, including type="text/plain" bugs!)
    hreflang_tags = []
    for link in soup.find_all("link", rel=lambda v: v and "alternate" in ([v] if isinstance(v, str) else v)):
        if link.get("hreflang"):
            hreflang_tags.append(
                {
                    "hreflang": (link.get("hreflang") or "").strip(),
                    "href": urljoin(r["final_url"], (link.get("href") or "").strip()),
                    "type": (link.get("type") or "text/html").strip(),
                }
            )
    hl_counter = collections.Counter(x["hreflang"].lower() for x in hreflang_tags)
    duplicate_hreflangs = [
        {"hreflang": hl, "entries": [x for x in hreflang_tags if x["hreflang"].lower() == hl]}
        for hl, cnt in hl_counter.items()
        if cnt > 1
    ]
    has_x_default = any(x["hreflang"].lower() == "x-default" for x in hreflang_tags)

    # JSON-LD Schema
    jsonld_scripts = soup.find_all("script", attrs={"type": re.compile(r"^application/ld\+json$", re.I)})
    schema_types = []
    schema_in_langs = []
    schema_date_pub = None
    schema_date_mod = None
    schema_authors = []
    schema_reviewers = []
    schema_parse_errors = 0

    def walk_schema(obj):
        nonlocal schema_date_pub, schema_date_mod
        if isinstance(obj, list):
            for x in obj:
                walk_schema(x)
            return
        if not isinstance(obj, dict):
            return
        t = obj.get("@type")
        if t:
            if isinstance(t, list):
                schema_types.extend(str(x) for x in t)
            else:
                schema_types.append(str(t))
        if obj.get("inLanguage"):
            il = obj["inLanguage"]
            if isinstance(il, list):
                schema_in_langs.extend(str(x) for x in il)
            else:
                schema_in_langs.append(str(il))
        if not schema_date_pub and obj.get("datePublished"):
            schema_date_pub = str(obj["datePublished"])
        if not schema_date_mod and obj.get("dateModified"):
            schema_date_mod = str(obj["dateModified"])
        if obj.get("author"):
            a = obj["author"]
            for item in (a if isinstance(a, list) else [a]):
                if isinstance(item, dict) and item.get("name"):
                    schema_authors.append(str(item["name"]))
                elif isinstance(item, str):
                    schema_authors.append(item)
        if obj.get("reviewedBy"):
            rv = obj["reviewedBy"]
            for item in (rv if isinstance(rv, list) else [rv]):
                if isinstance(item, dict) and item.get("name"):
                    schema_reviewers.append(str(item["name"]))
                elif isinstance(item, str):
                    schema_reviewers.append(item)
        if "@graph" in obj:
            walk_schema(obj["@graph"])

    for sc in jsonld_scripts:
        raw = (sc.string or sc.get_text() or "").strip()
        if not raw:
            continue
        try:
            walk_schema(json.loads(raw))
        except Exception:
            schema_parse_errors += 1

    schema_types_unique = sorted(set(schema_types))
    has_faq_schema = any(t.lower() == "faqpage" for t in schema_types_unique)
    has_person_or_physician_schema = any(t.lower() in ("person", "physician") for t in schema_types_unique)
    main_el = soup.find("main")
    has_accordion = len(main_el.find_all("details")) > 0 if main_el else False

    # Visible dates (<time> or article:published/modified_time)
    time_tags = [t.get("datetime") or t.get_text(strip=True) for t in soup.find_all("time")]
    art_pub = soup.find("meta", attrs={"property": "article:published_time"})
    art_mod = soup.find("meta", attrs={"property": "article:modified_time"})
    meta_pub_time = (art_pub.get("content") or "").strip() if art_pub else None
    meta_mod_time = (art_mod.get("content") or "").strip() if art_mod else None
    has_any_date = bool(schema_date_pub or schema_date_mod or time_tags or meta_pub_time or meta_mod_time)

    # Headings
    headings = []
    for h in soup.find_all(re.compile(r"^h[1-6]$", re.I)):
        lvl = int(h.name[1])
        txt = h.get_text(" ", strip=True)
        if txt:
            headings.append((lvl, txt))
    h1_count = sum(1 for lvl, _ in headings if lvl == 1)
    skipped_levels = []
    for i in range(1, len(headings)):
        prev_l = headings[i - 1][0]
        cur_l = headings[i][0]
        if cur_l > prev_l + 1:
            skipped_levels.append(f"H{prev_l}->H{cur_l}")
    skipped_levels_unique = sorted(set(skipped_levels))
    q_words = ("what", "how", "why", "when", "where", "who", "which", "can", "does", "is", "are", "should", "do")
    q_headings = sum(
        1
        for _, txt in headings
        if "?" in txt or "？" in txt or txt.lower().startswith(q_words)
    )

    # Links & Images
    internal_links = set()
    external_links = set()
    auth_external_links = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_u = norm_url(urljoin(r["final_url"], href))
        p = urlparse(abs_u)
        if p.scheme not in ("http", "https"):
            continue
        if p.netloc.lower() == base_host.lower():
            internal_links.add(abs_u)
        else:
            external_links.add(abs_u)
            host = p.netloc.lower()
            if any(host.endswith(d) or d in host for d in AUTH_DOMAINS):
                auth_external_links.add(abs_u)

    images = []
    missing_alt_imgs = []
    for img in soup.find_all("img"):
        src = (img.get("src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        abs_src = urljoin(r["final_url"], src)
        alt = img.get("alt")
        aria_hidden = (img.get("aria-hidden") or "").lower() == "true"
        role = (img.get("role") or "").lower()
        decorative = aria_hidden or role == "presentation"
        images.append(abs_src)
        if not decorative and (alt is None or alt.strip() == ""):
            missing_alt_imgs.append(abs_src)

    # Mobile check
    viewport_valid = ("width=device-width" in viewport.lower()) and ("user-scalable=no" not in viewport.lower())
    rtl_ok = True if url_locale != "ar" else (html_dir == "rtl")
    lang_match = html_lang.lower().startswith(url_locale)

    base_record.update(
        {
            "title": title,
            "html_lang": html_lang,
            "html_dir": html_dir,
            "lang_matches_url": lang_match,
            "rtl_ok": rtl_ok,
            "meta_description_len": len(meta_desc),
            "meta_robots": meta_robots,
            "x_robots_tag": r["x_robots_tag"],
            "is_noindex": is_noindex,
            "meta_author": meta_author or None,
            "viewport": viewport,
            "viewport_valid": viewport_valid,
            "og_complete": og_complete,
            "og_image": og["og:image"],
            "canonical": canonical_abs,
            "canonical_self_match": canonical_self_match,
            "hreflang_tags": hreflang_tags,
            "duplicate_hreflangs": duplicate_hreflangs,
            "has_x_default": has_x_default,
            "schema_types": schema_types_unique,
            "schema_in_languages": sorted(set(schema_in_langs)),
            "schema_parse_errors": schema_parse_errors,
            "schema_date_published": schema_date_pub,
            "schema_date_modified": schema_date_mod,
            "schema_authors": sorted(set(schema_authors)),
            "schema_reviewers": sorted(set(schema_reviewers)),
            "has_faq_schema": has_faq_schema,
            "has_person_or_physician_schema": has_person_or_physician_schema,
            "has_accordion": has_accordion,
            "visible_time_tags": time_tags[:5],
            "meta_published_time": meta_pub_time,
            "meta_modified_time": meta_mod_time,
            "has_any_date": has_any_date,
            "h1_count": h1_count,
            "total_headings": len(headings),
            "skipped_levels": skipped_levels_unique,
            "question_headings_count": q_headings,
            "internal_links_count": len(internal_links),
            "external_links_count": len(external_links),
            "auth_external_links": sorted(auth_external_links),
            "images_count": len(images),
            "missing_alt_images": missing_alt_imgs,
            "_internal_links_list": sorted(internal_links),
            "_images_list": sorted(set(images)),
        }
    )
    return base_record


def run_full_audit(base_url: str, output_json: str):
    base_url = base_url.rstrip("/")
    base_host = urlparse(base_url).netloc

    print(f"=== FULL-SITEMAP READ-ONLY AUDIT: {base_url} ===", flush=True)
    robots = parse_robots(base_url)
    sitemap_url = robots["sitemaps"][0] if robots.get("sitemaps") else f"{base_url}/sitemap.xml"
    sitemap_entries, sitemap_errors = fetch_sitemap_recursive(sitemap_url)
    ai_discovery = check_ai_discovery(base_url)

    print(
        f"Sitemap: {sitemap_url} -> {len(sitemap_entries)} URLs discovered | errors={len(sitemap_errors)}",
        flush=True,
    )

    pages = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(analyze_page, entry, base_url, base_host) for entry in sitemap_entries]
        for f in concurrent.futures.as_completed(futs):
            pages.append(f.result())

    pages.sort(key=lambda x: x["url"])

    # Bidirectional hreflang symmetry check across HTML hreflang tags
    page_by_url = {p["url"].rstrip("/"): p for p in pages if p.get("fetch_ok")}
    hreflang_asymmetry = []
    for p in pages:
        if not p.get("fetch_ok"):
            continue
        html_hls = [h for h in p.get("hreflang_tags", []) if h.get("type", "text/html") == "text/html"]
        for h in html_hls:
            if h["hreflang"].lower() == "x-default":
                continue
            target_key = h["href"].rstrip("/")
            target_page = page_by_url.get(target_key)
            if not target_page:
                hreflang_asymmetry.append(
                    {"source": p["url"], "hreflang": h["hreflang"], "target": h["href"], "reason": "target_not_in_sitemap_or_failed"}
                )
                continue
            target_hls = [th["href"].rstrip("/") for th in target_page.get("hreflang_tags", []) if th.get("type", "text/html") == "text/html"]
            if p["url"].rstrip("/") not in target_hls:
                hreflang_asymmetry.append(
                    {"source": p["url"], "hreflang": h["hreflang"], "target": h["href"], "reason": "missing_return_link"}
                )

    # Check ALL unique internal links (not already fetched in sitemap) & ALL unique images
    all_internal = set()
    all_images = set()
    for p in pages:
        for u in p.pop("_internal_links_list", []):
            all_internal.add(u)
        for im in p.pop("_images_list", []):
            all_images.add(im)

    fetched_map = {p["url"]: p["status_code"] for p in pages}
    extra_internal = sorted(u for u in all_internal if u not in fetched_map)
    print(
        f"Checking {len(extra_internal)} extra internal links and {len(all_images)} unique images...",
        flush=True,
    )

    broken_internal_links = []
    # Check sitemap failures first
    for p in pages:
        if not p["fetch_ok"]:
            broken_internal_links.append({"url": p["url"], "status_code": p["status_code"], "error": p.get("error"), "source": "sitemap"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_url, u, 12, "HEAD"): u for u in extra_internal}
        for f in concurrent.futures.as_completed(futs):
            res = f.result()
            if (not res["ok"]) or (res["status_code"] is None) or (res["status_code"] >= 400):
                broken_internal_links.append(
                    {"url": res["url"], "status_code": res["status_code"], "error": res.get("error"), "source": "internal_link"}
                )

    broken_images = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_url, im, 12, "HEAD"): im for im in sorted(all_images)}
        for f in concurrent.futures.as_completed(futs):
            res = f.result()
            if (not res["ok"]) or (res["status_code"] is None) or (res["status_code"] >= 400):
                broken_images.append({"url": res["url"], "status_code": res["status_code"], "error": res.get("error")})

    # Also test /404/ page explicitly for noindex/canonical hygiene
    page_404 = fetch_url(f"{base_url}/404/")
    page_404_check = {"status_code": page_404["status_code"], "has_canonical": False, "has_hreflang": False, "has_noindex": False}
    if page_404["text"]:
        s404 = BeautifulSoup(page_404["text"], "lxml")
        page_404_check["has_canonical"] = bool(s404.find("link", rel="canonical"))
        page_404_check["has_hreflang"] = bool(s404.find("link", attrs={"hreflang": True}))
        mr = s404.find("meta", attrs={"name": re.compile(r"^robots$", re.I)})
        page_404_check["has_noindex"] = bool(mr and "noindex" in (mr.get("content") or "").lower())

    ok_pages = [p for p in pages if p["fetch_ok"]]
    failed_pages = [p for p in pages if not p["fetch_ok"]]
    lang_counts = dict(collections.Counter(p["url_locale"] for p in pages))
    lastmod_count = sum(1 for e in sitemap_entries if e.get("lastmod"))

    result = {
        "audit_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "target_base_url": base_url,
        "sitemap_url": sitemap_url,
        "coverage": {
            "sitemap_urls_discovered": len(sitemap_entries),
            "pages_fetched_ok": len(ok_pages),
            "pages_failed": len(failed_pages),
            "coverage_pct": round(100.0 * len(ok_pages) / len(sitemap_entries), 2) if sitemap_entries else 0.0,
            "languages_covered": lang_counts,
            "sitemap_lastmod_count": lastmod_count,
            "sitemap_lastmod_pct": round(100.0 * lastmod_count / len(sitemap_entries), 2) if sitemap_entries else 0.0,
            "unique_internal_links_checked": len(all_internal),
            "unique_images_checked": len(all_images),
        },
        "domain_level": {
            "robots": robots,
            "ai_discovery": ai_discovery,
            "sitemap_errors": sitemap_errors,
            "page_404_hygiene": page_404_check,
        },
        "sitewide_issues": {
            "failed_pages": [{"url": p["url"], "status_code": p["status_code"], "error": p.get("error")} for p in failed_pages],
            "hreflang_asymmetry": hreflang_asymmetry,
            "broken_internal_links": broken_internal_links,
            "broken_images": broken_images,
        },
        "pages": pages,
    }

    os.makedirs(os.path.dirname(output_json), exist_ok=True)
    with open(output_json, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(
        f"DONE: {len(ok_pages)}/{len(sitemap_entries)} pages OK ({result['coverage']['coverage_pct']}%) | "
        f"Languages={lang_counts} | BrokenLinks={len(broken_internal_links)} | BrokenImgs={len(broken_images)} | "
        f"HreflangAsymmetry={len(hreflang_asymmetry)}",
        flush=True,
    )
    print(f"Saved full crawl evidence to: {output_json}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python full_site_audit.py <https://example.com> [output_json]")
    target = sys.argv[1]
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(base_dir, "logs", "full-crawl.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    run_full_audit(target, out)
