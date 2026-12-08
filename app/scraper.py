import asyncio
import logging
import random
import re
import time
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS

logger = logging.getLogger("uvicorn.error")

EXCLUDED_DOMAINS = (
    "facebook.com", "twitter.com", "instagram.com", "linkedin.com",
    "youtube.com", "tiktok.com", "pinterest.com", "reddit.com",
    "tumblr.com", "medium.com", "wikipedia.org", "znanylekarz.pl",
    "booksy.com", "bing.com", "google.com", "duckduckgo.com",
    "expat.com", "veted.eu", "kapitalark.com", "yelp.com",
    "tripadvisor.com", "clutch.co", "goodfirms.co",
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,pl;q=0.8",
}

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
BAD_EXT = (".png", ".jpg", ".jpeg", ".webp", ".svg")


class WebLeadScraper:
    def __init__(self, timeout=10.0):
        self.timeout = timeout

    def normalize_domain(self, url):
        return urlparse(url).netloc.lower().replace("www.", "").strip("/")

    def _is_valid_url(self, url, seen):
        domain = self.normalize_domain(url)
        if not domain or domain in seen:
            return False
        return not any(bad in domain for bad in EXCLUDED_DOMAINS)

    def search_companies(self, niche, location, count, known_domains=None):
        seen = set(known_domains or [])
        queries = [
            f"{niche} {location}",
            f"{niche} {location} contact",
        ]
        found = []

        for q in queries:
            if len(found) >= count + 3:
                break

            logger.info(f"Search: {q}")
            results = []

            for backend in ("bing", "brave", "yahoo"):
                time.sleep(random.uniform(1.0, 2.0))
                try:
                    with DDGS(timeout=8) as ddgs:
                        results = list(ddgs.text(q, region="wt-wt", max_results=count * 5, backend=backend))
                    if results:
                        break
                except Exception as e:
                    logger.warning(f"Search ({backend}) failed for '{q}': {e}")

            for item in results:
                href = item.get("href", "")
                if not href or not self._is_valid_url(href, seen):
                    continue
                seen.add(self.normalize_domain(href))
                found.append({
                    "title": item.get("title", ""),
                    "url": href,
                    "snippet": item.get("body", ""),
                })
                if len(found) >= count + 3:
                    break

        logger.info(f"Found {len(found)} candidate sites")
        return found

    async def _fetch_page(self, client, item):
        url = item["url"]
        try:
            res = await client.get(url, follow_redirects=True)
            final_url = str(res.url)

            if any(bad in self.normalize_domain(final_url) for bad in EXCLUDED_DOMAINS):
                return None

            if res.status_code == 403 and item.get("snippet"):
                return {
                    "url": final_url,
                    "page_title": item["title"],
                    "meta_description": item["snippet"],
                    "snippet": item["snippet"],
                    "emails_found": [],
                    "website_text": item["snippet"],
                }

            if res.status_code >= 400:
                return None

            soup = BeautifulSoup(res.text, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
                tag.decompose()

            title = soup.title.string.strip() if soup.title and soup.title.string else item["title"]
            meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
            meta_desc = meta["content"].strip() if meta and meta.get("content") else ""

            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:3500]
            emails = [e for e in set(EMAIL_RE.findall(res.text)) if not e.lower().endswith(BAD_EXT)]

            logger.info(f"Parsed {final_url} ({len(text)} chars, {len(emails)} emails)")
            return {
                "url": final_url,
                "page_title": title,
                "meta_description": meta_desc,
                "snippet": item["snippet"],
                "emails_found": emails[:5],
                "website_text": text or item["snippet"],
            }
        except Exception as e:
            logger.warning(f"Failed to fetch {url}: {e}")
            if item.get("snippet"):
                return {
                    "url": url,
                    "page_title": item["title"],
                    "meta_description": item["snippet"],
                    "snippet": item["snippet"],
                    "emails_found": [],
                    "website_text": item["snippet"],
                }
            return None

    async def collect_leads_context(self, niche, location, count, known_domains=None):
        candidates = await asyncio.to_thread(self.search_companies, niche, location, count, known_domains)
        if not candidates:
            return []

        async with httpx.AsyncClient(headers=HEADERS, timeout=self.timeout, verify=False) as client:
            pages = await asyncio.gather(*(self._fetch_page(client, c) for c in candidates))

        return [p for p in pages if p][:count]