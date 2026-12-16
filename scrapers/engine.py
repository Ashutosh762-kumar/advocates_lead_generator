"""Orchestrates multi-source scraping, enrichment, cleaning, deduplication, validation, and saving."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from config import Settings, get_settings
from database.db import DatabaseManager
from database.models import LeadRecord, ScrapeSession, SourceResult
from processors.cleaner import DataCleaner
from processors.deduplicator import LeadDeduplicator
from processors.email_validator import EmailValidator, compute_overall_verification_status
from processors.phone_validator import PhoneValidator
from scrapers.base import is_individual_lawyer_lead
from scrapers.directory_scraper import DirectoryScraper
from scrapers.duckduckgo_search import DuckDuckGoScraper
from scrapers.facebook_source import FacebookSourceScraper
from scrapers.linkedin_source import LinkedInSourceScraper
from scrapers.website_scraper import WebsiteScraper
from utils.helpers import (
    extract_domain,
    is_non_lead_domain,
    is_shared_platform,
    parse_location,
)
from utils.logger import get_logger

logger = get_logger(__name__)

TARGET_FOCUS_INDIVIDUAL_ONLY = "Individual Advocates & Lawyers (No Firms)"
TARGET_FOCUS_MOSTLY_INDIVIDUAL = "Mostly Individual (Firms Only as Fallback)"
TARGET_FOCUS_ALL = "All (Individual Lawyers & Law Firms)"

DIRECTORY_DOMAIN_HINTS = (
    "barcouncil",
    "barassociation",
    "advocatekhoj",
    "lawrato",
    "vidhikarya",
    "vakilsearch",
    "soolegal",
    "myadvo",
    "pathlegal",
    "justdial",
    "sulekha",
    "indiamart",
    "yellowpages",
    "truelawyer",
    "threebestrated",
    "mylawindia",
    "lawzana",
    "datagemba",
    "legistify",
    "vakilno1",
    "freelaw",
    "webindia123",
)


@dataclass
class PipelineProgress:
    """Live progress snapshot passed to UI callbacks."""

    session_id: str
    current_source: str
    profiles_discovered: int
    records_collected: int
    duplicates_removed: int
    valid_leads: int
    progress_fraction: float
    message: str


class LeadGenerationEngine:
    """Coordinates scraping modules, data pipeline, and incremental SQLite persistence."""

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.db = db or DatabaseManager(self.settings.db_path)
        self.cleaner = DataCleaner()
        self.deduplicator = LeadDeduplicator()
        self.phone_validator = PhoneValidator(self.settings.default_country_code)
        self.email_validator = EmailValidator(self.settings)

        self.search_scrapers = [
            DuckDuckGoScraper(self.settings),
            LinkedInSourceScraper(self.settings),
            FacebookSourceScraper(self.settings),
        ]
        self.directory_scraper = DirectoryScraper(self.settings)
        self.website_scraper = WebsiteScraper(self.settings)

    def run(
        self,
        location: str,
        requested_leads: int = 25,
        specialization: str = "All / General Practice",
        enabled_sources: Optional[List[str]] = None,
        progress_callback: Optional[Callable[[PipelineProgress], None]] = None,
        stop_flag: Optional[Callable[[], bool]] = None,
        target_focus: str = TARGET_FOCUS_INDIVIDUAL_ONLY,
    ) -> ScrapeSession:
        """Execute end-to-end lead discovery, cleaning, validation, and storage."""
        include_firms = target_focus == TARGET_FOCUS_ALL
        strict_individual = target_focus == TARGET_FOCUS_INDIVIDUAL_ONLY
        city, state, _ = parse_location(location)
        session_id = (
            f"sess_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        )
        session = ScrapeSession(
            session_id=session_id,
            location=location.strip(),
            city=city,
            state=state,
            specialization=specialization,
            requested_leads=max(1, int(requested_leads)),
            status="running",
        )
        self.db.create_session(session)

        suppression_sets = self.db.get_suppression_sets()
        raw_leads: List[LeadRecord] = []
        discovered_urls: List[str] = []
        profiles_discovered = 0
        total_dups_removed = 0
        current_leads: List[LeadRecord] = []

        # Determine active stages
        active_searchers = [
            s
            for s in self.search_scrapers
            if enabled_sources is None or s.name in enabled_sources
        ]
        run_directories = (
            enabled_sources is None or self.directory_scraper.name in enabled_sources
        )
        run_websites = (
            enabled_sources is None or self.website_scraper.name in enabled_sources
        )
        total_steps = max(1, len(active_searchers) + (1 if run_directories else 0) + (1 if run_websites else 0))
        completed_steps = 0

        def _emit(source: str, msg: str) -> None:
            if progress_callback:
                progress_callback(
                    PipelineProgress(
                        session_id=session_id,
                        current_source=source,
                        profiles_discovered=profiles_discovered,
                        records_collected=len(raw_leads),
                        duplicates_removed=total_dups_removed,
                        valid_leads=len(current_leads),
                        progress_fraction=min(1.0, completed_steps / total_steps),
                        message=msg,
                    )
                )

        def _process_and_save(new_records: List[LeadRecord]) -> None:
            nonlocal total_dups_removed, current_leads
            if not new_records:
                return
            raw_leads.extend(new_records)
            cleaned = self.cleaner.clean_batch(raw_leads, target_location=location)
            deduped, dups = self.deduplicator.deduplicate(cleaned)
            total_dups_removed = dups

            validated: List[LeadRecord] = []
            for item in deduped:
                if self.db.is_suppressed(item, suppression_sets):
                    continue
                item = self.phone_validator.apply(item)
                item = self.email_validator.apply(item)
                item = item.model_copy(
                    update={"verification_status": compute_overall_verification_status(item)}
                )
                if strict_individual and not is_individual_lawyer_lead(item):
                    continue
                validated.append(item)

            # Prioritize higher-quality leads (verified/contact-rich first) and trim if over quota
            validated.sort(key=self._lead_quality_score, reverse=True)
            current_leads = validated[: session.requested_leads]

            # Persist incrementally so collected data is never lost
            self.db.sync_session_leads(session_id, current_leads)
            session.profiles_discovered = profiles_discovered
            session.records_collected = len(raw_leads)
            session.duplicates_removed = total_dups_removed
            session.valid_leads = len(current_leads)
            self.db.update_session(session)

        # --- Stage 1: Search Engines & Google Places ---
        for scraper in active_searchers:
            if stop_flag and stop_flag():
                session.status = "stopped"
                break
            if len(current_leads) >= session.requested_leads and not run_websites:
                break

            _emit(scraper.name, f"Searching {scraper.name}...")
            try:
                if isinstance(scraper, LinkedInSourceScraper):
                    res = scraper.search(
                        location=location,
                        specialization=specialization,
                        max_results=max(20, session.requested_leads),
                        include_firms=include_firms,
                    )
                else:
                    res = scraper.search(
                        location=location,
                        specialization=specialization,
                        max_results=max(20, session.requested_leads),
                    )
            except Exception as exc:
                logger.exception("Unhandled error in %s: %s", scraper.name, exc)
                res = SourceResult(
                    source_name=scraper.name, success=False, error_message=str(exc)
                )

            completed_steps += 1
            if res.skipped_reason:
                session.source_summary[scraper.name] = {
                    "status": "skipped",
                    "reason": res.skipped_reason,
                    "leads": 0,
                }
                _emit(scraper.name, f"Skipped {scraper.name}: {res.skipped_reason}")
                continue

            profiles_discovered += res.discovered_count
            for u in res.discovered_urls:
                if u not in discovered_urls:
                    discovered_urls.append(u)

            session.source_summary[scraper.name] = {
                "status": "ok" if res.success else "error",
                "discovered": res.discovered_count,
                "leads": len(res.leads),
                "error": res.error_message,
            }
            _process_and_save(res.leads)
            _emit(
                scraper.name,
                f"{scraper.name}: {len(res.leads)} candidate records extracted.",
            )

        # --- Stage 2: Public Directories & OpenStreetMap ---
        if run_directories and not (stop_flag and stop_flag()):
            _emit(
                self.directory_scraper.name,
                "Querying OpenStreetMap & publicly accessible legal directories...",
            )
            dir_candidates = [
                u
                for u in discovered_urls
                if any(h in extract_domain(u) for h in DIRECTORY_DOMAIN_HINTS)
            ]
            try:
                dir_res = self.directory_scraper.search(
                    location=location,
                    specialization=specialization,
                    max_results=max(25, session.requested_leads),
                    directory_urls=dir_candidates,
                    individual_only=not include_firms,
                )
            except Exception as exc:
                logger.exception("DirectoryScraper failed: %s", exc)
                dir_res = SourceResult(
                    source_name=self.directory_scraper.name,
                    success=False,
                    error_message=str(exc),
                )

            completed_steps += 1
            profiles_discovered += dir_res.discovered_count
            for u in dir_res.discovered_urls:
                if u not in discovered_urls:
                    discovered_urls.append(u)

            session.source_summary[self.directory_scraper.name] = {
                "status": "ok" if dir_res.success else "error",
                "discovered": dir_res.discovered_count,
                "leads": len(dir_res.leads),
                "error": dir_res.error_message,
            }
            _process_and_save(dir_res.leads)
            _emit(
                self.directory_scraper.name,
                f"Directories & OSM: {len(dir_res.leads)} records extracted.",
            )

        # --- Stage 2.5: Targeted Free Contact Enrichment for Social Leads ---
        # If LinkedIn/Facebook discovered advocates or firms lacking email/phone,
        # run lightweight free web queries to find their firm website / public email / phone.
        if (
            not (stop_flag and stop_flag())
            and any(s.name == "DuckDuckGo Search" for s in active_searchers)
        ):
            social_needing_contact = [
                l
                for l in current_leads
                if (l.linkedin_url or l.facebook_url) and not (l.phone and l.email)
            ][: min(12, max(5, session.requested_leads // 3))]
            if social_needing_contact:
                _emit(
                    "Contact Enrichment",
                    f"Searching public contact details for {len(social_needing_contact)} social profiles...",
                )
                extra_leads, extra_urls = self._enrich_social_contacts(
                    social_needing_contact, location, specialization
                )
                for u in extra_urls:
                    if u not in discovered_urls:
                        discovered_urls.append(u)
                if extra_leads:
                    _process_and_save(extra_leads)

        # --- Stage 3: Public Website Enrichment ---
        should_skip_websites = (
            strict_individual
            and len(current_leads) >= session.requested_leads
            and sum(1 for l in current_leads if l.phone or l.email) >= session.requested_leads
        )
        if run_websites and not (stop_flag and stop_flag()) and not should_skip_websites:
            _emit(
                self.website_scraper.name,
                "Crawling discovered law firm websites (respecting robots.txt)...",
            )
            # Prioritize firm websites that aren't already fully enriched with both phone & email
            existing_websites = {
                l.website_url
                for l in current_leads
                if l.website_url and l.phone and l.email
            }
            crawl_targets = [
                u
                for u in discovered_urls
                if u not in existing_websites
                and not is_shared_platform(u)
                and not is_non_lead_domain(u)
            ]
            # Limit crawl count for responsiveness
            crawl_limit = min(
                self.settings.max_websites_to_crawl,
                max(15, session.requested_leads),
            )
            try:
                web_res = self.website_scraper.search(
                    location=location,
                    specialization=specialization,
                    max_results=crawl_limit,
                    urls=crawl_targets,
                )
            except Exception as exc:
                logger.exception("WebsiteScraper failed: %s", exc)
                web_res = SourceResult(
                    source_name=self.website_scraper.name,
                    success=False,
                    error_message=str(exc),
                )

            completed_steps += 1
            profiles_discovered += web_res.discovered_count
            session.source_summary[self.website_scraper.name] = {
                "status": "ok" if web_res.success else "error",
                "discovered": web_res.discovered_count,
                "leads": len(web_res.leads),
                "error": web_res.error_message,
            }
            _process_and_save(web_res.leads)
            _emit(
                self.website_scraper.name,
                f"Website enrichment complete: {len(web_res.leads)} firm sites parsed.",
            )

        # Finalize session status
        if session.status != "stopped":
            session.status = "completed"
        session.completed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        session.profiles_discovered = profiles_discovered
        session.records_collected = len(raw_leads)
        session.duplicates_removed = total_dups_removed
        session.valid_leads = len(current_leads)
        if len(current_leads) < session.requested_leads:
            session.notes = (
                f"Collected {len(current_leads)} unique public leads out of {session.requested_leads} "
                f"requested from available permitted sources."
            )
        self.db.update_session(session)

        completed_steps = total_steps
        _emit("Complete", f"Finished! {len(current_leads)} unique valid leads saved.")
        return session

    @staticmethod
    def _enrich_social_contacts(
        social_leads: List[LeadRecord],
        location: str,
        specialization: str,
    ) -> tuple[List[LeadRecord], List[str]]:
        """Query free DuckDuckGo search for firm website/email/phone of discovered social leads."""
        try:
            from ddgs import DDGS
        except ImportError:
            return [], []

        from scrapers.base import extract_lead_from_search_hit
        from utils.helpers import normalize_url

        city, _, _ = parse_location(location)
        loc_tok = city or location.strip()
        extra_leads: List[LeadRecord] = []
        extra_urls: List[str] = []

        consecutive_failures = 0
        for lead in social_leads:
            entity = lead.advocate_name or lead.law_firm_name
            if not entity:
                continue
            query = f"{entity} {loc_tok} advocate contact email phone"
            try:
                results = list(
                    DDGS(timeout=8).text(
                        query, region="in-en", safesearch="moderate", max_results=4
                    )
                )
                consecutive_failures = 0
            except Exception:
                consecutive_failures += 1
                if consecutive_failures >= 2:
                    break
                continue

            for item in results:
                url = normalize_url(str(item.get("href") or item.get("link") or ""))
                if not url or is_non_lead_domain(url):
                    continue
                if not is_shared_platform(url) and url not in extra_urls:
                    extra_urls.append(url)
                hit_lead = extract_lead_from_search_hit(
                    title=str(item.get("title") or ""),
                    url=url,
                    snippet=str(item.get("body") or ""),
                    location=location,
                    requested_specialization=specialization,
                    source_name="Social Contact Enrichment",
                )
                if hit_lead and (hit_lead.phone or hit_lead.email):
                    hit_ident = (hit_lead.advocate_name or hit_lead.law_firm_name or "").lower()
                    ent_tokens = [t for t in entity.lower().split() if len(t) >= 3]
                    if ent_tokens and any(tok in hit_ident or tok in url.lower() for tok in ent_tokens[:2]):
                        updates = {}
                        if lead.advocate_name and not hit_lead.advocate_name:
                            updates["advocate_name"] = lead.advocate_name
                        if lead.linkedin_url and not hit_lead.linkedin_url:
                            updates["linkedin_url"] = lead.linkedin_url
                        elif lead.facebook_url and not hit_lead.facebook_url:
                            updates["facebook_url"] = lead.facebook_url
                        if updates:
                            hit_lead = hit_lead.model_copy(update=updates)
                    extra_leads.append(hit_lead)

        return extra_leads, extra_urls

    @staticmethod
    def _lead_quality_score(lead: LeadRecord) -> int:
        score = 200 if is_individual_lawyer_lead(lead) else 0
        if lead.verification_status == "Verified":
            score += 40
        elif lead.verification_status == "Partially Verified":
            score += 20
        if lead.phone:
            score += 25
        if lead.email:
            score += 25
        if lead.office_address:
            score += 10
        if lead.website_url:
            score += 8
        if lead.advocate_name:
            score += 5
        if lead.law_firm_name:
            score += 4
        if lead.linkedin_url or lead.facebook_url or lead.google_maps_url:
            score += 3
        return score