"""LinkedIn public search-index discovery module (no API key or login required)."""

from __future__ import annotations

import re
import time
from typing import List

from database.models import LeadRecord, SourceResult
from scrapers.base import BaseScraper, extract_lead_from_search_hit
from utils.helpers import CITY_TO_STATE, extract_domain, normalize_url, parse_location
from utils.logger import get_logger

logger = get_logger(__name__)


class LinkedInSourceScraper(BaseScraper):
    """Discovers public LinkedIn advocate & law firm profiles via free web search indices."""

    name = "LinkedIn Public Discovery (No API)"

    def build_queries(
        self,
        location: str,
        specialization: str = "",
        max_results: int = 30,
    ) -> List[str]:
        city, state, _ = parse_location(location)
        raw_parts = [
            p.strip()
            for p in location.split(",")
            if p.strip() and p.strip().lower() != "india"
        ]
        if len(raw_parts) >= 2 and raw_parts[0].lower() not in CITY_TO_STATE:
            loc_short = " ".join(raw_parts[:2])
        else:
            loc_short = city or (raw_parts[0] if raw_parts else location.strip())
        city_tok = city or loc_short
        spec_clean = (
            ""
            if not specialization or specialization == "All / General Practice"
            else specialization.replace(" & ", " ").strip()
        )

        # Target individual practitioner LinkedIn (/in/) profiles across practice areas.
        if spec_clean:
            queries = [
                f"linkedin.com/in {spec_clean} {loc_short}",
                f"linkedin.com/in advocate {spec_clean} {city_tok}",
                f"linkedin.com/in {spec_clean} counsel {city_tok}",
                f"linkedin.com/in lawyer {spec_clean} {city_tok}",
                f"linkedin.com/in high court {spec_clean} {city_tok}",
            ]
        else:
            queries = [
                f"linkedin.com/in criminal lawyer {loc_short}",
                f"linkedin.com/in corporate lawyer {loc_short}",
                f"linkedin.com/in civil lawyer {loc_short}",
                f"linkedin.com/in family lawyer {loc_short}",
                f"linkedin.com/in property lawyer {loc_short}",
                f"linkedin.com/in high court advocate {city_tok}",
                f"linkedin.com/in legal counsel {loc_short}",
                f"linkedin.com/in district court advocate {city_tok}",
                f"linkedin.com/in independent advocate {city_tok}",
                f"linkedin.com/in tax advocate {city_tok}",
            ]

        limit = 4 if max_results <= 15 else (7 if max_results <= 35 else len(queries))
        return list(dict.fromkeys(queries))[:limit]

    def search(
        self,
        location: str,
        specialization: str = "",
        max_results: int = 30,
        include_firms: bool = False,
    ) -> SourceResult:
        try:
            from ddgs import DDGS
        except ImportError as exc:
            return SourceResult(
                source_name=self.name,
                success=False,
                error_message=f"ddgs library unavailable: {exc}",
            )

        queries = self.build_queries(location, specialization, max_results=max_results)
        leads: List[LeadRecord] = []
        discovered_urls: List[str] = []
        seen_urls = set()
        discovered_count = 0
        errors: List[str] = []

        per_query = max(12, min(25, max_results))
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
                    logger.info("LinkedIn discovery returned 0 results for: %s", query)
                    consecutive_failures = 0
                else:
                    logger.warning("LinkedIn discovery query failed (%s): %s", query, exc)
                    errors.append(str(exc))
                    consecutive_failures += 1
                    if consecutive_failures >= 2:
                        break
                time.sleep(0.8)
                continue

            for item in results:
                url = normalize_url(str(item.get("href") or item.get("link") or ""))
                domain = extract_domain(url)
                if "linkedin.com" not in domain:
                    continue
                is_person = "/in/" in url
                is_company = "/company/" in url
                if not is_person and not (include_firms and is_company):
                    continue
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                discovered_urls.append(url)
                discovered_count += 1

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
                    exp_firm = re.search(
                        r"Experience:\s*([^·\|\n]{3,70})", snippet, re.IGNORECASE
                    )
                    if exp_firm and not lead.law_firm_name:
                        firm_cand = exp_firm.group(1).strip(" .,-")
                        if firm_cand.lower() not in {"self-employed", "freelance", "independent"}:
                            lead = lead.model_copy(update={"law_firm_name": firm_cand})
                    leads.append(lead)

            time.sleep(max(0.6, min(1.0, self.settings.rate_limit_seconds)))

        success = bool(leads or discovered_urls) or not errors
        return SourceResult(
            source_name=self.name,
            success=success,
            leads=leads,
            discovered_urls=discovered_urls,
            discovered_count=discovered_count,
            error_message="; ".join(errors[:2]) if not success else "",
        )