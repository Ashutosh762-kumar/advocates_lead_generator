"""DuckDuckGo Search scraper using the ddgs library (no API key required)."""

from __future__ import annotations

import time
from typing import List

from database.models import LeadRecord, SourceResult
from scrapers.base import BaseScraper, extract_lead_from_search_hit
from utils.helpers import is_non_lead_domain, normalize_url
from utils.logger import get_logger

logger = get_logger(__name__)


class DuckDuckGoScraper(BaseScraper):
    """Discovers advocates, law firms, and public profiles via DuckDuckGo search."""

    name = "DuckDuckGo Search"

    def search(
        self,
        location: str,
        specialization: str = "",
        max_results: int = 30,
    ) -> SourceResult:
        try:
            from ddgs import DDGS
        except ImportError:
            try:
                from duckduckgo_search import DDGS  # type: ignore
            except ImportError as exc:
                return SourceResult(
                    source_name=self.name,
                    success=False,
                    error_message=f"ddgs library unavailable: {exc}",
                )

        queries = self.build_queries(location, specialization)
        leads: List[LeadRecord] = []
        discovered_urls: List[str] = []
        seen_urls = set()
        discovered_count = 0
        errors: List[str] = []

        per_query = max(10, min(25, (max_results // max(1, len(queries))) + 8))
        consecutive_failures = 0

        for query in queries:
            if len(leads) >= max_results * 2:
                break
            try:
                with DDGS(timeout=self.settings.request_timeout) as ddgs:
                    results = list(
                        ddgs.text(
                            query,
                            region="in-en",
                            safesearch="moderate",
                            max_results=per_query,
                        )
                    )
                consecutive_failures = 0
            except TypeError:
                # Some ddgs versions do not use context manager or accept timeout kwarg
                try:
                    results = list(
                        DDGS().text(
                            query,
                            region="in-en",
                            safesearch="moderate",
                            max_results=per_query,
                        )
                    )
                    consecutive_failures = 0
                except Exception as inner_exc:
                    logger.warning("DuckDuckGo query failed (%s): %s", query, inner_exc)
                    errors.append(str(inner_exc))
                    consecutive_failures += 1
                    if consecutive_failures >= 2:
                        break
                    time.sleep(1.0)
                    continue
            except Exception as exc:
                if "no results found" in str(exc).lower():
                    logger.info("DuckDuckGo returned 0 results for query: %s", query)
                    consecutive_failures = 0
                else:
                    logger.warning("DuckDuckGo query failed (%s): %s", query, exc)
                    errors.append(str(exc))
                    consecutive_failures += 1
                    if consecutive_failures >= 2:
                        break
                time.sleep(0.8)
                continue

            for item in results:
                discovered_count += 1
                title = str(item.get("title") or "")
                url = normalize_url(str(item.get("href") or item.get("link") or ""))
                snippet = str(item.get("body") or item.get("snippet") or "")
                if not url or is_non_lead_domain(url):
                    continue
                if url not in seen_urls:
                    seen_urls.add(url)
                    discovered_urls.append(url)

                lead = extract_lead_from_search_hit(
                    title=title,
                    url=url,
                    snippet=snippet,
                    location=location,
                    requested_specialization=specialization,
                    source_name=self.name,
                )
                if lead:
                    leads.append(lead)

            time.sleep(max(0.8, self.settings.rate_limit_seconds))

        success = bool(leads or discovered_urls) or not errors
        return SourceResult(
            source_name=self.name,
            success=success,
            leads=leads,
            discovered_urls=discovered_urls,
            discovered_count=discovered_count,
            error_message="; ".join(errors[:3]) if not success else "",
        )