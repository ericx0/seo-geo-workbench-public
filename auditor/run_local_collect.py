import asyncio
import json
import os
import re
import sys
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

# Ensure upstream repo is importable without modifying it
REPO_DIR = os.environ.get(
    "AI_SEO_AUDITOR_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai-seo-auditor"),
)
sys.path.insert(0, REPO_DIR)

import seo_audit
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.deep_crawling import BFSDeepCrawlStrategy
from crawl4ai.models import CrawlResult


def fetch_raw_snippet(url: str, max_chars: int = 3000):
    try:
        r = requests.get(
            url,
            timeout=10,
            headers={"User-Agent": "Mozilla/5.0 (compatible; SEO-Auditor/1.0)"},
            allow_redirects=True,
        )
        return {
            "url": url,
            "final_url": r.url,
            "status_code": r.status_code,
            "content_type": r.headers.get("Content-Type", ""),
            "length": len(r.text),
            "snippet": r.text[:max_chars],
        }
    except Exception as e:
        return {"url": url, "error": str(e)}


def extract_multilingual_signals(html: str):
    soup = BeautifulSoup(html or "", "html.parser")
    html_tag = soup.find("html")
    html_lang = html_tag.get("lang") if html_tag else None
    hreflangs = []
    for link in soup.find_all("link", rel=lambda v: v and "alternate" in (v if isinstance(v, list) else [v])):
        if link.get("hreflang"):
            hreflangs.append({"hreflang": link.get("hreflang"), "href": link.get("href")})
    title_tag = soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else ""
    return {
        "title": title,
        "html_lang": html_lang,
        "hreflang_count": len(hreflangs),
        "hreflangs": hreflangs[:20],
    }


async def collect(start_url: str, max_depth: int = 1, max_pages: int = 5):
    parsed = urlparse(start_url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"

    print(f"=== DOMAIN-LEVEL CHECKS FOR {base_url} ===")
    llms_txt_status = seo_audit.check_llms_txt(base_url)
    robots_data = seo_audit.check_robots_txt(base_url)
    sitemap_data = seo_audit.check_sitemap_xml(base_url)
    ai_files_data = seo_audit.check_ai_discovery_files(base_url)

    print(f"llms.txt: {llms_txt_status}")
    print(f"robots.txt: {robots_data['summary']}")
    print(f"sitemap.xml: {sitemap_data['summary']}")
    print(f"ai_files: {ai_files_data['summary']}")

    raw_domain_files = {
        "robots_txt": fetch_raw_snippet(f"{base_url}/robots.txt"),
        "sitemap_xml": fetch_raw_snippet(f"{base_url}/sitemap.xml"),
        "sitemap_index_xml": fetch_raw_snippet(f"{base_url}/sitemap-index.xml"),
        "llms_txt": fetch_raw_snippet(f"{base_url}/llms.txt"),
        "llms_full_txt": fetch_raw_snippet(f"{base_url}/llms-full.txt"),
        "ai_json": fetch_raw_snippet(f"{base_url}/.well-known/ai.json"),
    }

    browser_config = BrowserConfig(
        headless=True,
        verbose=False,
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        user_agent_mode="random",
        java_script_enabled=True,
        enable_stealth=True,
        ignore_https_errors=True,
    )
    deep_strategy = BFSDeepCrawlStrategy(max_depth=max_depth, max_pages=max_pages) if max_depth > 0 else None
    run_config = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        process_iframes=True,
        remove_overlay_elements=True,
        remove_consent_popups=True,
        delay_before_return_html=2.0,
        page_timeout=20000,
        scan_full_page=True,
        wait_until="domcontentloaded",
        magic=True,
        simulate_user=True,
        override_navigator=True,
        max_retries=0,
        deep_crawl_strategy=deep_strategy,
    )

    http_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    }

    def is_empty_shell(html):
        if not html:
            return True
        stripped = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
        stripped = re.sub(r"<style[^>]*>.*?</style>", "", stripped, flags=re.DOTALL | re.IGNORECASE)
        stripped = re.sub(r"<[^>]+>", "", stripped).strip()
        return len(stripped) < 100

    def http_fallback(url):
        try:
            resp = requests.get(url, timeout=15, headers=http_headers)
            if resp.status_code == 200 and len(resp.text) > 500:
                return resp.text
        except Exception as e:
            print(f"HTTP fallback error for {url}: {e}")
        return None

    crawl_error = None
    results = []
    try:
        print("Starting AsyncWebCrawler (timeout=60s)...", flush=True)
        async with AsyncWebCrawler(config=browser_config) as crawler:
            res = await asyncio.wait_for(crawler.arun(url=start_url, config=run_config), timeout=60)
            results = res if isinstance(res, list) else [res]
    except Exception as e:
        crawl_error = repr(e)
        print(f"Crawler error/timeout (falling back to HTTP): {crawl_error}", flush=True)
        html = http_fallback(start_url)
        if html:
            fake = CrawlResult(url=start_url, html=html, success=True)
            fake._fallback_markdown = seo_audit.html_to_markdown_simple(html)
            fake._fallback_links = seo_audit.extract_links_from_html(html, start_url)
            results = [fake]

    # Same BFS fallback as seo_audit.py
    if len(results) <= 1 and max_pages > 1:
        first_res = results[0] if results else None
        first_html = None
        if first_res and (not first_res.success or is_empty_shell(first_res.html)):
            first_html = http_fallback(first_res.url)
        elif first_res and first_res.html:
            first_html = first_res.html
        if first_html:
            if not getattr(first_res, "_fallback_links", None):
                first_res.html = first_html
                first_res.success = True
                first_res._fallback_markdown = seo_audit.html_to_markdown_simple(first_html)
                first_res._fallback_links = seo_audit.extract_links_from_html(first_html, first_res.url)
            discovered = first_res._fallback_links.get("internal", [])
            seen_urls = {first_res.url.rstrip("/")}
            extra_urls = []
            for link in discovered:
                href = link.get("href", "").split("#")[0].split("?")[0].rstrip("/")
                if href and href not in seen_urls and href.startswith(base_url):
                    seen_urls.add(href)
                    extra_urls.append(href)
                    if len(extra_urls) >= max_pages - 1:
                        break
            for extra_url in extra_urls:
                html = http_fallback(extra_url)
                if html and not is_empty_shell(html):
                    fake_res = CrawlResult(url=extra_url, html=html, success=True)
                    fake_res._fallback_markdown = seo_audit.html_to_markdown_simple(html)
                    fake_res._fallback_links = seo_audit.extract_links_from_html(html, extra_url)
                    results.append(fake_res)

    print(f"=== CRAWLED PAGES: {len(results)} ===")
    pages = []
    for idx, res in enumerate(results, 1):
        used_fallback = False
        if not res.success or is_empty_shell(res.html):
            fb = http_fallback(res.url)
            if fb:
                res.html = fb
                res.success = True
                res._fallback_markdown = seo_audit.html_to_markdown_simple(fb)
                res._fallback_links = seo_audit.extract_links_from_html(fb, res.url)
                used_fallback = True
            else:
                print(f"[{idx}] SKIPPED (failed both browser and HTTP): {res.url}")
                continue

        crawl_metadata = res.metadata if hasattr(res, "metadata") else None
        crawl_links = getattr(res, "_fallback_links", None) or (res.links if hasattr(res, "links") else None)
        raw_md = getattr(res, "_fallback_markdown", None) or (str(res.markdown) if getattr(res, "markdown", None) else "")

        schema_data = seo_audit.extract_schema_tags(res.html)
        structured_content = seo_audit.extract_structured_content(res.html)
        meta_tags = seo_audit.extract_meta_tags(res.html, metadata=crawl_metadata)
        freshness = seo_audit.extract_content_freshness(res.html, metadata=crawl_metadata, schema_data=schema_data)
        headings_data = seo_audit.analyze_heading_hierarchy(res.html)
        link_data = seo_audit.analyze_links(crawl_links, res.url)
        eeat_signals = seo_audit.extract_eeat_signals(res.html, metadata=crawl_metadata, schema_data=schema_data)
        content_quality = seo_audit.analyze_content_quality(raw_md)
        i18n = extract_multilingual_signals(res.html)

        print(f"[{idx}] {res.url} | Title={i18n['title'][:60]} | Fallback={used_fallback}")
        print(f"    Schema={schema_data['types']} | Meta={meta_tags['summary']}")
        print(f"    Freshness={freshness['summary']} | Headings={headings_data['summary']}")
        print(f"    Links={link_data['summary']} | E-E-A-T={eeat_signals['summary']}")
        print(f"    Quality={content_quality['summary']} | i18n: lang={i18n['html_lang']}, hreflang={i18n['hreflang_count']}")

        pages.append({
            "url": res.url,
            "used_http_fallback": used_fallback,
            "html_bytes": len(res.html or ""),
            "i18n": i18n,
            "schema_data": schema_data,
            "structured_content": structured_content,
            "meta_tags": meta_tags,
            "freshness": freshness,
            "headings_data": headings_data,
            "link_data": link_data,
            "eeat_signals": eeat_signals,
            "content_quality": content_quality,
            "markdown_excerpt": raw_md[:8000],
        })

    output = {
        "target_url": start_url,
        "base_url": base_url,
        "crawl_error": crawl_error,
        "domain_level": {
            "llms_txt_status": llms_txt_status,
            "robots_data": robots_data,
            "sitemap_data": sitemap_data,
            "ai_files_data": ai_files_data,
            "raw_domain_files": raw_domain_files,
        },
        "pages": pages,
    }

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_path = os.environ.get("RAW_COLLECT_OUT", os.path.join(base_dir, "logs", "raw-collect.json"))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"SAVED RAW EVIDENCE TO: {out_path}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python run_local_collect.py <https://example.com> [max_depth] [max_pages]")
    target_url = sys.argv[1]
    depth = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    pages_limit = int(sys.argv[3]) if len(sys.argv) > 3 else 5
    asyncio.run(collect(target_url, max_depth=depth, max_pages=pages_limit))
