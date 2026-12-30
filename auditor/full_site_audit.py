"""
Full-Sitemap Read-Only Technical SEO, GEO & Medical Compliance Crawler (v3.0)
- Profile-driven via sites/*.json (supports multi-site locales, route buckets,
  medical/drug vertical schema targets, authoritative domains, and compliance redlines).
- Dynamically discovers ALL URLs from sitemap.xml (supports sitemap index recursively).
- Built-in rate limiting (--rps) and HTTP/HTTPS/SOCKS5 proxy support (--proxy or env).
- Extracts GEO extractability signals, intra-site duplicate title/meta checks,
  thin-content metrics, route-bucket breakdowns, and normalized main text excerpts
  for cross-site anti-duplication audits (cross_site_audit.py).
- Never modifies any target site or local source code.
"""

import argparse
import collections
import concurrent.futures
import json
import os
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

USER_AGENT = "Mozilla/5.0 (compatible; SEO-GEO-ReadOnly-Auditor/3.0)"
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

DEFAULT_AUTH_DOMAINS = (
    ".gov",
    ".edu",
    "pubmed.ncbi.nlm.nih.gov",
    "clinicaltrials.gov",
    "who.int",
    "fda.gov",
    "ema.europa.eu",
    "nmpa.gov.cn",
    "nccn.org",
    "esmo.org",
    "asco.org",
    "escardio.org",
    "heart.org",
    "acc.org",
    "fuwaihospital.org",
    "fuwai.com",
    "anzhen.org",
    "bjazyy.com",
    "pumch.cn",
    "cicams.ac.cn",
    "nejm.org",
    "thelancet.com",
    "jamanetwork.com",
)

CLINICAL_ID_RE = re.compile(
    r"\b(?:NCT\d{8}|NMPA|FDA|EMA|NCCN|CSCO|ESMO|ASCO|ORR|mPFS|mOS|Phase\s+(?:I|II|III|1|2|3))\b"
)


class RateLimiter:
    """Thread-safe simple interval rate limiter."""

    def __init__(self, rps: float):
        self.min_interval = 1.0 / rps if rps and rps > 0 else 0.0
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self):
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if now < self._next_allowed:
                sleep_for = self._next_allowed - now
                self._next_allowed += self.min_interval
            else:
                sleep_for = 0.0
                self._next_allowed = now + self.min_interval
        if sleep_for > 0:
            time.sleep(sleep_for)


def load_profile(profile_path: str | None, base_url: str) -> dict:
    default_profile = {
        "site_id": urlparse(base_url).netloc.replace(".", "-"),
        "brand_name": urlparse(base_url).netloc,
        "base_url": base_url.rstrip("/"),
        "default_locale": "en",
        "locales": ["en", "es", "fr", "ru", "ar", "zh"],
        "rtl_locales": ["ar"],
        "excluded_locales": [],
        "ai_discovery_files": {
            "llms_txt": "/llms.txt",
            "llms_full_txt": "/llms-full.txt",
            "ai_json": "/.well-known/ai.json",
        },
        "drug_route_pattern": "",
        "route_buckets": [{"id": "all", "label": "All Pages", "pattern": ".*"}],
        "expected_medical_schema_routes": [],
        "auth_domains": list(DEFAULT_AUTH_DOMAINS),
        "compliance_redlines": [],
        "crawl_options": {
            "max_workers": 6,
            "requests_per_second": 8.0,
            "timeout_sec": 20,
            "check_404_path": "/404/",
            "min_word_count": 150,
        },
    }
    if not profile_path:
        return default_profile
    with open(profile_path, "r", encoding="utf-8") as f:
        user_prof = json.load(f)
    merged = {**default_profile, **user_prof}
    merged["crawl_options"] = {**default_profile["crawl_options"], **user_prof.get("crawl_options", {})}
    if base_url:
        merged["base_url"] = base_url.rstrip("/")
    return merged


def build_session(proxy: str | None) -> requests.Session:
    sess = requests.Session()
    sess.headers.update(HEADERS)
    if proxy:
        sess.proxies.update({"http": proxy, "https": proxy})
    return sess


def norm_url(u: str) -> str:
    return u.split("#")[0].strip()


def fetch_url(
    url: str,
    timeout: int = 15,
    method: str = "GET",
    session: requests.Session | None = None,
    limiter: RateLimiter | None = None,
):
    if limiter:
        limiter.wait()
    client = session or requests
    t0 = time.perf_counter()
    try:
        if method == "HEAD":
            r = client.head(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
            if r.status_code in (405, 403, 501):
                r = client.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True, stream=True)
        else:
            r = client.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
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


def parse_robots(base_url: str, session: requests.Session, limiter: RateLimiter):
    res = fetch_url(f"{base_url}/robots.txt", session=session, limiter=limiter)
    if not res["ok"] or res["status_code"] != 200:
        return {
            "found": False,
            "status_code": res["status_code"],
            "wildcard_disallow_all": False,
            "blocked_bots": [],
            "blocked_count": 0,
            "bot_status": {},
            "has_sitemap_directive": False,
            "sitemaps": [],
            "error": res.get("error"),
        }

    text = res["text"]
    lines = [ln.split("#", 1)[0].strip() for ln in text.splitlines()]
    sitemaps = []
    rules = collections.defaultdict(list)
    current_agents = []
    seen_rule = False

    for ln in lines:
        if not ln:
            continue
        low = ln.lower()
        if low.startswith("sitemap:"):
            sitemaps.append(ln.split(":", 1)[1].strip())
        elif low.startswith("user-agent:"):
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


def fetch_sitemap_recursive(sitemap_url: str, session: requests.Session, limiter: RateLimiter, seen=None):
    if seen is None:
        seen = set()
    if sitemap_url in seen:
        return [], []
    seen.add(sitemap_url)

    res = fetch_url(sitemap_url, timeout=20, session=session, limiter=limiter)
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
                sub_e, sub_err = fetch_sitemap_recursive(loc, session, limiter, seen)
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


def check_ai_discovery(base_url: str, profile: dict, session: requests.Session, limiter: RateLimiter):
    base_files = profile.get(
        "ai_discovery_files",
        {"llms_txt": "/llms.txt", "llms_full_txt": "/llms-full.txt", "ai_json": "/.well-known/ai.json"},
    )
    files = {k: f"{base_url}{v}" for k, v in base_files.items()}
    for loc in profile.get("locales", []):
        if loc != profile.get("default_locale", "en"):
            files.setdefault(f"llms_{loc}_txt", f"{base_url}/llms-{loc}.txt")

    out = {}
    for key, u in files.items():
        r = fetch_url(u, timeout=15, session=session, limiter=limiter)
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


def detect_url_locale(url: str, profile: dict) -> str:
    path = urlparse(url).path.lstrip("/")
    first = path.split("/")[0] if path else ""
    all_locales = set(profile.get("locales", [])) | set(profile.get("excluded_locales", []))
    default_loc = profile.get("default_locale", "en")
    if first in all_locales and first != default_loc:
        return first
    return default_loc


def classify_route_bucket(url: str, profile: dict) -> str:
    path = urlparse(url).path
    for b in profile.get("route_buckets", []):
        if re.search(b["pattern"], path):
            return b["id"]
    return "other"


def extract_drug_slug(url: str, profile: dict) -> str | None:
    pat = profile.get("drug_route_pattern")
    if not pat:
        return None
    m = re.search(pat, urlparse(url).path)
    return m.group(1).strip("/") if m else None


def extract_main_text(soup: BeautifulSoup) -> tuple[str, int, bool]:
    """Return (clean_text, word_count, has_concise_lead)."""
    root = soup.find("main") or soup.find("article") or soup.body
    if not root:
        return "", 0, False

    # Work on a lightweight copy of text nodes by skipping non-content tags
    cloned = BeautifulSoup(str(root), "lxml")
    for tag in cloned.find_all(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        tag.decompose()

    paragraphs = [p.get_text(" ", strip=True) for p in cloned.find_all("p")]
    has_concise_lead = False
    for p_txt in paragraphs[:4]:
        wc = len(p_txt.split())
        if 20 <= wc <= 120:
            has_concise_lead = True
            break

    text = re.sub(r"\s+", " ", cloned.get_text(" ", strip=True)).strip()
    # Count Latin words + CJK characters approximately for multilingual word depth
    latin_words = re.findall(r"[A-Za-z0-9\u0600-\u06FF\u0400-\u04FF]+", text)
    cjk_chars = re.findall(r"[\u4e00-\u9fff]", text)
    word_count = len(latin_words) + len(cjk_chars)
    return text, word_count, has_concise_lead


def check_compliance_redlines(url: str, visible_text: str, raw_html: str, profile: dict) -> list[dict]:
    path = urlparse(url).path
    hits = []
    for rule in profile.get("compliance_redlines", []):
        scope = rule.get("scope_pattern", ".*")
        if not re.search(scope, path):
            continue
        pat = rule["pattern"]
        # Check visible text first; for technical IDs like hospital-sh-, also scan raw HTML
        haystack = raw_html if "hospital-" in pat else visible_text
        m = re.search(pat, haystack, re.IGNORECASE)
        if m:
            start = max(0, m.start() - 30)
            end = min(len(haystack), m.end() + 40)
            snippet = re.sub(r"\s+", " ", haystack[start:end]).strip()
            hits.append(
                {
                    "rule_id": rule["id"],
                    "severity": rule.get("severity", "high"),
                    "description": rule.get("description", ""),
                    "url": url,
                    "match": m.group(0),
                    "snippet": snippet,
                }
            )
    return hits


def analyze_page(entry: dict, profile: dict, base_host: str, session: requests.Session, limiter: RateLimiter):
    url = entry["loc"]
    timeout = profile["crawl_options"].get("timeout_sec", 20)
    r = fetch_url(url, timeout=timeout, method="GET", session=session, limiter=limiter)
    url_locale = detect_url_locale(url, profile)
    route_bucket = classify_route_bucket(url, profile)
    drug_slug = extract_drug_slug(url, profile)

    base_record = {
        "url": url,
        "final_url": r["final_url"],
        "status_code": r["status_code"],
        "redirect_count": r["redirect_count"],
        "latency_ms": r["latency_ms"],
        "url_locale": url_locale,
        "route_bucket": route_bucket,
        "drug_slug": drug_slug,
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

    # Hreflang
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
        if not schema_date_mod and (obj.get("dateModified") or obj.get("lastReviewed")):
            schema_date_mod = str(obj.get("dateModified") or obj.get("lastReviewed"))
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
    schema_types_lower = {t.lower() for t in schema_types_unique}
    has_faq_schema = "faqpage" in schema_types_lower
    has_person_or_physician_schema = bool({"person", "physician"} & schema_types_lower)

    # Medical vertical schema expectation check
    path = urlparse(url).path
    medical_schema_expected = False
    has_medical_vertical_schema = True
    for rule in profile.get("expected_medical_schema_routes", []):
        if re.search(rule["pattern"], path):
            medical_schema_expected = True
            expected_lower = {x.lower() for x in rule.get("types", [])}
            has_medical_vertical_schema = bool(expected_lower & schema_types_lower)
            break

    main_el = soup.find("main")
    has_accordion = len(main_el.find_all("details")) > 0 if main_el else False
    table_count = len((main_el or soup).find_all("table"))

    # Visible dates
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
    h1_text = next((txt for lvl, txt in headings if lvl == 1), "")
    skipped_levels = []
    for i in range(1, len(headings)):
        prev_l = headings[i - 1][0]
        cur_l = headings[i][0]
        if cur_l > prev_l + 1:
            skipped_levels.append(f"H{prev_l}->H{cur_l}")
    skipped_levels_unique = sorted(set(skipped_levels))
    q_words = ("what", "how", "why", "when", "where", "who", "which", "can", "does", "is", "are", "should", "do")
    q_headings = sum(
        1 for _, txt in headings if "?" in txt or "？" in txt or txt.lower().startswith(q_words)
    )

    # Content depth, GEO extractability & Compliance redlines
    main_text, word_count, has_concise_lead = extract_main_text(soup)
    min_words = profile["crawl_options"].get("min_word_count", 150)
    is_thin_content = word_count < min_words
    clinical_ids = sorted(set(CLINICAL_ID_RE.findall(main_text)))[:15]
    compliance_hits = check_compliance_redlines(url, main_text, html, profile)

    # Links & Images
    auth_domains = tuple(profile.get("auth_domains", DEFAULT_AUTH_DOMAINS))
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
            if any(host.endswith(d) or d in host for d in auth_domains):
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

    # Mobile & RTL
    viewport_valid = ("width=device-width" in viewport.lower()) and ("user-scalable=no" not in viewport.lower())
    rtl_locales = set(profile.get("rtl_locales", ["ar"]))
    rtl_ok = True if url_locale not in rtl_locales else (html_dir == "rtl")
    lang_match = html_lang.lower().startswith(url_locale)

    base_record.update(
        {
            "title": title,
            "h1_text": h1_text,
            "meta_description": meta_desc,
            "meta_description_len": len(meta_desc),
            "html_lang": html_lang,
            "html_dir": html_dir,
            "lang_matches_url": lang_match,
            "rtl_ok": rtl_ok,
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
            "medical_schema_expected": medical_schema_expected,
            "has_medical_vertical_schema": has_medical_vertical_schema,
            "has_accordion": has_accordion,
            "visible_time_tags": time_tags[:5],
            "meta_published_time": meta_pub_time,
            "meta_modified_time": meta_mod_time,
            "has_any_date": has_any_date,
            "h1_count": h1_count,
            "total_headings": len(headings),
            "skipped_levels": skipped_levels_unique,
            "question_headings_count": q_headings,
            "word_count": word_count,
            "is_thin_content": is_thin_content,
            "table_count": table_count,
            "has_concise_lead": has_concise_lead,
            "clinical_ids": clinical_ids,
            "geo_extractable": bool(table_count > 0 or clinical_ids or has_concise_lead),
            "compliance_hits": compliance_hits,
            "text_excerpt": main_text[:3000],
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


def compute_intra_site_duplicates(ok_pages: list[dict]) -> tuple[list[dict], list[dict]]:
    title_groups = collections.defaultdict(list)
    desc_groups = collections.defaultdict(list)
    for p in ok_pages:
        loc = p.get("url_locale", "en")
        t = (p.get("title") or "").strip().lower()
        d = (p.get("meta_description") or "").strip().lower()
        if t:
            title_groups[(loc, t)].append(p["url"])
        if d:
            desc_groups[(loc, d)].append(p["url"])

    dup_titles = [
        {"locale": loc, "title": t, "count": len(urls), "urls": urls[:10]}
        for (loc, t), urls in sorted(title_groups.items(), key=lambda kv: -len(kv[1]))
        if len(urls) > 1
    ]
    dup_descs = [
        {"locale": loc, "meta_description": d[:140], "count": len(urls), "urls": urls[:10]}
        for (loc, d), urls in sorted(desc_groups.items(), key=lambda kv: -len(kv[1]))
        if len(urls) > 1
    ]
    return dup_titles, dup_descs


def build_route_bucket_summary(pages: list[dict], profile: dict) -> list[dict]:
    labels = {b["id"]: b["label"] for b in profile.get("route_buckets", [])}
    buckets = collections.defaultdict(list)
    for p in pages:
        buckets[p.get("route_bucket", "other")].append(p)

    summary = []
    for bid, items in sorted(buckets.items(), key=lambda kv: -len(kv[1])):
        ok = [x for x in items if x.get("fetch_ok")]
        avg_words = round(sum(x.get("word_count", 0) for x in ok) / len(ok), 1) if ok else 0.0
        thin = sum(1 for x in ok if x.get("is_thin_content"))
        med_exp = [x for x in ok if x.get("medical_schema_expected")]
        med_ok = sum(1 for x in med_exp if x.get("has_medical_vertical_schema"))
        comp = sum(len(x.get("compliance_hits", [])) for x in ok)
        geo_ok = sum(1 for x in ok if x.get("geo_extractable"))
        summary.append(
            {
                "bucket_id": bid,
                "label": labels.get(bid, bid),
                "total_urls": len(items),
                "ok_urls": len(ok),
                "avg_word_count": avg_words,
                "thin_content_count": thin,
                "medical_schema_ok": f"{med_ok}/{len(med_exp)}" if med_exp else "N/A",
                "geo_extractable_count": geo_ok,
                "compliance_violations": comp,
            }
        )
    return summary


def run_full_audit(
    base_url: str,
    output_json: str,
    profile_path: str | None = None,
    proxy: str | None = None,
    max_pages: int = 0,
    rps_override: float | None = None,
    skip_assets: bool = False,
):
    profile = load_profile(profile_path, base_url)
    base_url = profile["base_url"].rstrip("/")
    base_host = urlparse(base_url).netloc
    proxy_url = proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or None
    rps = rps_override if rps_override is not None else profile["crawl_options"].get("requests_per_second", 8.0)
    workers = profile["crawl_options"].get("max_workers", 6)

    session = build_session(proxy_url)
    limiter = RateLimiter(rps)

    print(
        f"=== FULL-SITEMAP READ-ONLY AUDIT (v3.0): {base_url} | site={profile['site_id']} | rps={rps} | proxy={'yes' if proxy_url else 'direct'} ===",
        flush=True,
    )
    robots = parse_robots(base_url, session, limiter)
    sitemap_url = robots["sitemaps"][0] if robots.get("sitemaps") else f"{base_url}/sitemap.xml"
    sitemap_entries, sitemap_errors = fetch_sitemap_recursive(sitemap_url, session, limiter)
    total_discovered = len(sitemap_entries)
    if max_pages and max_pages > 0 and len(sitemap_entries) > max_pages:
        sitemap_entries = sitemap_entries[:max_pages]

    ai_discovery = check_ai_discovery(base_url, profile, session, limiter)

    print(
        f"Sitemap: {sitemap_url} -> {total_discovered} URLs discovered (crawling {len(sitemap_entries)}) | errors={len(sitemap_errors)}",
        flush=True,
    )

    pages = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(analyze_page, entry, profile, base_host, session, limiter) for entry in sitemap_entries]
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
                if max_pages == 0:
                    hreflang_asymmetry.append(
                        {"source": p["url"], "hreflang": h["hreflang"], "target": h["href"], "reason": "target_not_in_sitemap_or_failed"}
                    )
                continue
            target_hls = [
                th["href"].rstrip("/")
                for th in target_page.get("hreflang_tags", [])
                if th.get("type", "text/html") == "text/html"
            ]
            if p["url"].rstrip("/") not in target_hls:
                hreflang_asymmetry.append(
                    {"source": p["url"], "hreflang": h["hreflang"], "target": h["href"], "reason": "missing_return_link"}
                )

    all_internal = set()
    all_images = set()
    for p in pages:
        for u in p.pop("_internal_links_list", []):
            all_internal.add(u)
        for im in p.pop("_images_list", []):
            all_images.add(im)

    fetched_map = {p["url"]: p["status_code"] for p in pages}
    extra_internal = sorted(u for u in all_internal if u not in fetched_map)
    broken_internal_links = [
        {"url": p["url"], "status_code": p["status_code"], "error": p.get("error"), "source": "sitemap"}
        for p in pages
        if not p["fetch_ok"]
    ]
    broken_images = []

    if not skip_assets:
        print(
            f"Checking {len(extra_internal)} extra internal links and {len(all_images)} unique images...",
            flush=True,
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(workers, 8)) as ex:
            futs = {ex.submit(fetch_url, u, 12, "HEAD", session, limiter): u for u in extra_internal}
            for f in concurrent.futures.as_completed(futs):
                res = f.result()
                if (not res["ok"]) or (res["status_code"] is None) or (res["status_code"] >= 400):
                    broken_internal_links.append(
                        {"url": res["url"], "status_code": res["status_code"], "error": res.get("error"), "source": "internal_link"}
                    )

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(workers, 8)) as ex:
            futs = {ex.submit(fetch_url, im, 12, "HEAD", session, limiter): im for im in sorted(all_images)}
            for f in concurrent.futures.as_completed(futs):
                res = f.result()
                if (not res["ok"]) or (res["status_code"] is None) or (res["status_code"] >= 400):
                    broken_images.append({"url": res["url"], "status_code": res["status_code"], "error": res.get("error")})

    # 404 hygiene check
    p404_path = profile["crawl_options"].get("check_404_path", "/404/")
    page_404 = fetch_url(f"{base_url}{p404_path}", session=session, limiter=limiter)
    page_404_check = {
        "url": f"{base_url}{p404_path}",
        "status_code": page_404["status_code"],
        "has_canonical": False,
        "has_hreflang": False,
        "has_noindex": False,
    }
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

    dup_titles, dup_descs = compute_intra_site_duplicates(ok_pages)
    route_bucket_summary = build_route_bucket_summary(pages, profile)
    compliance_violations = [hit for p in ok_pages for hit in p.get("compliance_hits", [])]
    drug_slugs = sorted({p["drug_slug"] for p in ok_pages if p.get("drug_slug")})

    result = {
        "audit_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "site_id": profile["site_id"],
        "brand_name": profile["brand_name"],
        "target_base_url": base_url,
        "sitemap_url": sitemap_url,
        "coverage": {
            "sitemap_urls_discovered": total_discovered,
            "sitemap_urls_sampled": len(sitemap_entries),
            "pages_fetched_ok": len(ok_pages),
            "pages_failed": len(failed_pages),
            "coverage_pct": round(100.0 * len(ok_pages) / len(sitemap_entries), 2) if sitemap_entries else 0.0,
            "languages_covered": lang_counts,
            "sitemap_lastmod_count": lastmod_count,
            "sitemap_lastmod_pct": round(100.0 * lastmod_count / len(sitemap_entries), 2) if sitemap_entries else 0.0,
            "unique_internal_links_checked": 0 if skip_assets else len(all_internal),
            "unique_images_checked": 0 if skip_assets else len(all_images),
            "unique_drug_slugs_discovered": len(drug_slugs),
        },
        "drug_slugs": drug_slugs,
        "route_bucket_summary": route_bucket_summary,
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
            "duplicate_titles": dup_titles,
            "duplicate_meta_descriptions": dup_descs,
            "compliance_violations": compliance_violations,
        },
        "pages": pages,
    }

    os.makedirs(os.path.dirname(os.path.abspath(output_json)), exist_ok=True)
    with open(output_json, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(
        f"DONE: {len(ok_pages)}/{len(sitemap_entries)} pages OK ({result['coverage']['coverage_pct']}%) | "
        f"Languages={lang_counts} | Drugs={len(drug_slugs)} | DupTitles={len(dup_titles)} | "
        f"ComplianceHits={len(compliance_violations)} | BrokenLinks={len(broken_internal_links)} | BrokenImgs={len(broken_images)}",
        flush=True,
    )
    print(f"Saved full crawl evidence to: {output_json}", flush=True)
    return result


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Full-sitemap SEO, GEO & Medical Compliance read-only crawler (v3.0)")
    parser.add_argument("target", nargs="?", help="Target base URL (optional if --profile provides base_url)")
    parser.add_argument("output_json", nargs="?", help="Output JSON path (default: logs/<site>-crawl.json)")
    parser.add_argument("--profile", help="Path to site profile JSON (e.g. sites/linkchinamed.json)")
    parser.add_argument("--proxy", help="HTTP/HTTPS/SOCKS5 proxy URL (overrides HTTP_PROXY/HTTPS_PROXY)")
    parser.add_argument("--max-pages", type=int, default=0, help="Limit number of sitemap URLs crawled (0 = all)")
    parser.add_argument("--rps", type=float, default=None, help="Override requests per second rate limit")
    parser.add_argument("--skip-assets", action="store_true", help="Skip HEAD checks on extra internal links & images")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args(sys.argv[1:])
    if not args.target and not args.profile:
        sys.exit("Usage: python full_site_audit.py <https://example.com> [output_json] [--profile sites/linkchinamed.json]")
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    target_url = args.target or ""
    if not target_url and args.profile:
        with open(args.profile, "r", encoding="utf-8") as f:
            target_url = json.load(f).get("base_url", "")
    if not target_url:
        sys.exit("Error: target URL is required either positionally or inside --profile.")
    site_slug = urlparse(target_url).netloc.replace(".", "-")
    out = args.output_json or os.path.join(base_dir, "logs", f"{site_slug}-crawl.json")
    run_full_audit(
        base_url=target_url,
        output_json=out,
        profile_path=args.profile,
        proxy=args.proxy,
        max_pages=args.max_pages,
        rps_override=args.rps,
        skip_assets=args.skip_assets,
    )
