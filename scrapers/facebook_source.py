"""Facebook public business page discovery module (no API key or login required)."""

from __future__ import annotations

import time
from typing import List

from database.models import LeadRecord, SourceResult
from scrapers.base import BaseScraper, extract_lead_from_search_hit
from utils.helpers import CITY_TO_STATE, extract_domain, normalize_url, parse_location
from utils.logger import get_logger

logger = get_logger(__name__)


class FacebookSourceScraper(BaseScraper):
    """Discovers public Facebook advocate & law firm pages via free web search indices."""

    name = "Facebook Public Discovery (No API)"

    def build_queries(self, location: str, specialization: str = "") -> List[str]:
        city, state, _ = parse_location(location)
        raw_parts = [p.strip() for p in location.split(",") if p.strip() and p.strip().lower() != "india"]
        if len(raw_parts) >= 2 and raw_parts[0].lower() not in CITY_TO_STATE:
            loc_short = " ".join(raw_parts[:2])
        else:
            loc_short = city or (raw_parts[0] if raw_parts else location.strip())
        spec_clean = (
            ""
            if not specialization or specialization == "All / General Practice"
            else specialization.replace(" & ", " ").strip()
        )
        if spec_clean:
            return [
                f"facebook advocate {spec_clean} {loc_short}",
                f"facebook {spec_clean} {loc_short}",
                f"facebook lawyer {loc_short} {spec_clean}",
            ]
        return [
            f"facebook advocate {loc_short}",
            f"facebook lawyer {loc_short} {state}".strip(),
            f"facebook high court advocate {loc_short}",
            f"facebook legal consultant {loc_short}",
        ]

    def search(
        self,
        location: str,
        specialization: str = "",
        max_results: int = 25,
    ) -> SourceResult:
        try:
            from ddgs import DDGS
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

        per_query = max(10, min(20, max_results))
        consecutive_failures = 0
        for query in queries:
            if len(leads) >= max_results:
                break
            try:
                results = list(
                    DDGS(timeout=self.settings.request_timeout).text(
                        query,
                        region="in-en",
                        safesearch="moderate",
                        max_results=per_query,
                    )
                )
                consecutive_failures = 0
            except Exception as exc:
                if "no results found" in str(exc).lower():
                    logger.info("Facebook discovery returned 0 results for: %s", query)
                    consecutive_failures = 0
                else:
                    logger.warning("Facebook discovery query failed (%s): %s", query, exc)
                    errors.append(str(exc))
                    consecutive_failures += 1
                    if consecutive_failures >= 2:
                        break
                time.sleep(0.8)
                continue

            for item in results:
                url = normalize_url(str(item.get("href") or item.get("link") or ""))
                domain = extract_domain(url)
                if "facebook.com" not in domain and "fb.com" not in domain:
                    continue
                if any(bad in url.lower() for bad in ("/login", "/help", "/policies", "/groups/", "/watch")):
                    continue
                discovered_count += 1
                if url not in seen_urls:
                    seen_urls.add(url)
                    discovered_urls.append(url)

                title = str(item.get("title") or "")
                snippet = str(item.get("body") or item.get("snippet") or "")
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
            error_message="; ".join(errors[:2]) if not success else "",
        )