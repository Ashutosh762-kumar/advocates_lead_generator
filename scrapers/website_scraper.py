"""Public law firm & advocate website scraper (respects robots.txt & rate limits)."""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from config import Settings, get_settings
from database.models import LeadRecord, SourceResult
from scrapers.base import (
    ADVOCATE_PREFIX_RE,
    BAR_REG_RE,
    EXPERIENCE_RE,
    BaseScraper,
    infer_designation,
    infer_specialization,
    split_title_to_name_and_firm,
)
from utils.helpers import (
    DomainRateLimiter,
    RobotsTxtChecker,
    clean_whitespace,
    extract_domain,
    extract_emails_from_text,
    extract_indian_phones_from_text,
    extract_pin_codes,
    has_legal_relevance,
    is_non_lead_domain,
    is_shared_platform,
    make_http_session,
    normalize_url,
    parse_location,
)
from utils.logger import get_logger

logger = get_logger(__name__)

BLOCK_MARKERS = (
    "cf-browser-verification",
    "attention required! | cloudflare",
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
    "px-captcha",
    "access denied",
)

CONTACT_LINK_HINTS = ("contact", "about", "team", "advocate", "lawyer", "profile", "reach")
ADDRESS_LINE_RE = re.compile(
    r"([A-Za-z0-9\s,\.\-\/\#\(\)]{10,160}\b[1-9][0-9]{5}\b)"
)


class WebsiteScraper(BaseScraper):
    """Crawls publicly accessible law firm / advocate websites respecting robots.txt."""

    name = "Website Scraper"

    def __init__(self, settings: Optional[Settings] = None) -> None:
        super().__init__(settings)
        self.session = make_http_session(max_retries=0)
        self._thread_local = threading.local()
        self.rate_limiter = DomainRateLimiter(self.settings.rate_limit_seconds)
        self.robots = RobotsTxtChecker(
            self.session, self.settings.user_agent, timeout=5
        )

    def _get_session(self):
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = make_http_session(max_retries=0)
            self._thread_local.session = sess
        return sess

    def search(
        self,
        location: str,
        specialization: str = "",
        max_results: int = 30,
        urls: Optional[List[str]] = None,
    ) -> SourceResult:
        target_urls = [
            u
            for u in (urls or [])
            if u and not is_shared_platform(u) and not is_non_lead_domain(u)
        ]
        leads: List[LeadRecord] = []
        errors: List[str] = []
        visited_domains: Set[str] = set()
        unique_targets: List[str] = []

        for raw_url in target_urls[: max_results]:
            norm = normalize_url(raw_url)
            domain = extract_domain(norm)
            if not norm or not domain or domain in visited_domains:
                continue
            visited_domains.add(domain)
            unique_targets.append(norm)

        logger.info("WebsiteScraper crawling %d unique domains concurrently...", len(unique_targets))
        pool = ThreadPoolExecutor(max_workers=8)
        try:
            future_map = {
                pool.submit(self.scrape_website, norm, location, specialization): norm
                for norm in unique_targets
            }
            try:
                for future in as_completed(future_map, timeout=75):
                    norm = future_map[future]
                    try:
                        lead = future.result(timeout=1)
                        if lead:
                            leads.append(lead)
                    except Exception as exc:
                        logger.warning("WebsiteScraper failed on %s: %s", norm, exc)
                        errors.append(f"{extract_domain(norm)}: {exc}")
            except TimeoutError:
                logger.warning("WebsiteScraper batch timeout reached; returning %d completed leads.", len(leads))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        return SourceResult(
            source_name=self.name,
            success=True,
            leads=leads,
            discovered_count=len(visited_domains),
            error_message="; ".join(errors[:3]) if not leads and errors else "",
        )

    def scrape_website(
        self,
        url: str,
        location: str,
        specialization: str = "",
    ) -> Optional[LeadRecord]:
        """Fetch root URL and up to max_pages_per_domain-1 contact/about subpages."""
        parsed = urlparse(url)
        root_url = f"{parsed.scheme}://{parsed.netloc}/"
        candidate_pages = [url]
        if normalize_url(root_url) != normalize_url(url):
            candidate_pages.append(root_url)

        visited_pages: Set[str] = set()
        pages_html: List[Tuple[str, BeautifulSoup]] = []

        # Fetch initial page
        first_soup = self._fetch_soup(candidate_pages[0])
        if first_soup is None:
            return None
        visited_pages.add(candidate_pages[0])
        pages_html.append((candidate_pages[0], first_soup))

        # Discover contact/about/team subpages on the same domain
        domain = extract_domain(url)
        for link in first_soup.find_all("a", href=True):
            href = (link.get("href") or "").strip()
            link_text = clean_whitespace(link.get_text()).lower()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            abs_url = normalize_url(urljoin(candidate_pages[0], href))
            if not abs_url or extract_domain(abs_url) != domain:
                continue
            if abs_url in visited_pages:
                continue
            if any(h in abs_url.lower() or h in link_text for h in CONTACT_LINK_HINTS):
                candidate_pages.append(abs_url)

        for sub_url in candidate_pages[1:]:
            if len(pages_html) >= self.settings.max_pages_per_domain:
                break
            if sub_url in visited_pages:
                continue
            visited_pages.add(sub_url)
            soup = self._fetch_soup(sub_url)
            if soup is not None:
                pages_html.append((sub_url, soup))

        return self._extract_lead_from_pages(
            pages_html=pages_html,
            primary_url=normalize_url(url),
            location=location,
            requested_specialization=specialization,
        )

    def _fetch_soup(self, url: str) -> Optional[BeautifulSoup]:
        if not self.robots.can_fetch(url):
            logger.info("Skipping %s (disallowed by robots.txt)", url)
            return None

        domain = extract_domain(url)
        self.rate_limiter.wait(domain)

        try:
            resp = self._get_session().get(
                url, timeout=(5, min(8, self.settings.request_timeout))
            )
        except Exception as exc:
            logger.debug("HTTP request failed for %s: %s", url, exc)
            return None

        if resp.status_code in (401, 403, 429) or resp.status_code >= 400:
            logger.debug("Skipping %s (HTTP %s)", url, resp.status_code)
            return None

        content_type = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" not in content_type and "xhtml" not in content_type:
            return None

        body = resp.text or ""
        low = body[:6000].lower()
        if any(marker in low for marker in BLOCK_MARKERS):
            logger.info("Skipping %s (anti-bot/CAPTCHA page detected)", url)
            return None

        return BeautifulSoup(body, "lxml")

    def _extract_lead_from_pages(
        self,
        pages_html: List[Tuple[str, BeautifulSoup]],
        primary_url: str,
        location: str,
        requested_specialization: str,
    ) -> Optional[LeadRecord]:
        city, state, _ = parse_location(location)
        all_texts: List[str] = []
        emails: List[str] = []
        tel_phones: List[str] = []
        text_phones: List[str] = []
        linkedin_url = ""
        facebook_url = ""
        maps_url = ""
        title_text = ""
        meta_desc = ""
        schema_data: Dict[str, str] = {}

        for page_url, soup in pages_html:
            if soup.title:
                cand_title = clean_whitespace(soup.title.get_text())
                generic_page_titles = ("contact us", "contact", "contacts", "about us", "about", "home")
                low_cur = title_text.lower().strip(" |-/")
                low_cand = cand_title.lower().strip(" |-/")
                cur_is_generic = low_cur in generic_page_titles or low_cur.startswith("contact ")
                cand_is_generic = low_cand in generic_page_titles or low_cand.startswith("contact ")
                if not title_text or (cur_is_generic and not cand_is_generic):
                    title_text = cand_title
            if not meta_desc:
                meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
                if meta and meta.get("content"):
                    meta_desc = clean_whitespace(str(meta.get("content")))

            # Parse JSON-LD structured data
            for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
                raw_json = script.string or script.get_text()
                if not raw_json:
                    continue
                self._merge_json_ld(raw_json, schema_data)

            # Extract mailto:, tel:, and social links
            for a in soup.find_all("a", href=True):
                href = clean_whitespace(a.get("href"))
                low_href = href.lower()
                if low_href.startswith("mailto:"):
                    raw_email = href[7:].split("?")[0].strip()
                    for em in extract_emails_from_text(raw_email):
                        if em not in emails:
                            emails.append(em)
                elif low_href.startswith("tel:"):
                    raw_tel = href[4:].strip()
                    for ph in extract_indian_phones_from_text(raw_tel):
                        if ph not in tel_phones:
                            tel_phones.append(ph)
                elif "linkedin.com/" in low_href and not linkedin_url:
                    norm_li = normalize_url(href)
                    if "/in/" in norm_li or "/company/" in norm_li:
                        linkedin_url = norm_li
                elif ("facebook.com/" in low_href or "fb.com/" in low_href) and not facebook_url:
                    norm_fb = normalize_url(href)
                    if "sharer" not in norm_fb.lower():
                        facebook_url = norm_fb
                elif ("google.com/maps" in low_href or "maps.app.goo.gl" in low_href) and not maps_url:
                    maps_url = normalize_url(href)

            # Remove script/style noise before reading visible text
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            page_text = clean_whitespace(soup.get_text(" ", strip=True))
            all_texts.append(page_text)

            for em in extract_emails_from_text(page_text):
                if em not in emails:
                    emails.append(em)
            for ph in extract_indian_phones_from_text(page_text):
                if ph not in text_phones:
                    text_phones.append(ph)

        combined_text = " ".join(all_texts)
        if not has_legal_relevance(title_text, f"{meta_desc} {combined_text[:3000]}", primary_url):
            return None

        # Choose phone & track corroboration (tel: or JSON-LD telephone counts as corroborated)
        phone = ""
        phone_corroborated = False
        if schema_data.get("phone"):
            parsed_schema_phones = extract_indian_phones_from_text(schema_data["phone"])
            if parsed_schema_phones:
                phone = parsed_schema_phones[0]
                phone_corroborated = True
        if not phone and tel_phones:
            phone = tel_phones[0]
            phone_corroborated = True
        if not phone and text_phones:
            phone = text_phones[0]

        email = schema_data.get("email") or (emails[0] if emails else "")

        # Address & PIN code extraction
        office_address = schema_data.get("address", "")
        if not office_address:
            addr_match = ADDRESS_LINE_RE.search(combined_text)
            if addr_match:
                office_address = clean_whitespace(addr_match.group(1))
        pins = extract_pin_codes(f"{office_address} {combined_text[:5000]}")
        pin_code = schema_data.get("pin_code") or (pins[0] if pins else "")

        adv_name, firm_name = split_title_to_name_and_firm(
            schema_data.get("name") or title_text, combined_text[:1500]
        )
        if not adv_name:
            adv_body_match = ADVOCATE_PREFIX_RE.search(combined_text[:1500])
            if adv_body_match:
                cand = clean_whitespace(adv_body_match.group(1)).rstrip(".,;:")
                if 2 <= len(cand) <= 60 and not any(
                    k in cand.lower() for k in ("in ", "at ", "for ", "best")
                ):
                    adv_name = cand
        if not adv_name and not firm_name:
            return None

        exp_match = EXPERIENCE_RE.search(combined_text[:6000])
        years_experience = f"{exp_match.group(1)} years" if exp_match else ""

        bar_match = BAR_REG_RE.search(combined_text[:6000])
        bar_registration = clean_whitespace(bar_match.group(1)) if bar_match else ""

        return LeadRecord(
            advocate_name=adv_name,
            law_firm_name=firm_name,
            designation=infer_designation(f"{title_text} {combined_text[:1500]}"),
            specialization=infer_specialization(
                f"{title_text} {meta_desc} {combined_text[:2500]}",
                requested_specialization,
            ),
            phone=phone,
            email=email,
            office_address=office_address[:250],
            city=schema_data.get("city") or city,
            state=schema_data.get("state") or state,
            pin_code=pin_code,
            website_url=primary_url,
            linkedin_url=linkedin_url,
            facebook_url=facebook_url,
            google_maps_url=maps_url,
            source_website=primary_url,
            source_name=self.name,
            years_experience=years_experience,
            bar_registration=bar_registration,
            profile_description=(meta_desc or combined_text[:320]),
            phone_corroborated=phone_corroborated,
        )

    @staticmethod
    def _merge_json_ld(raw_json: str, out: Dict[str, str]) -> None:
        try:
            data = json.loads(raw_json)
        except Exception:
            return

        nodes = data if isinstance(data, list) else [data]
        expanded: List[dict] = []
        for node in nodes:
            if isinstance(node, dict):
                if "@graph" in node and isinstance(node["@graph"], list):
                    expanded.extend([x for x in node["@graph"] if isinstance(x, dict)])
                else:
                    expanded.append(node)

        legal_types = {"legalservice", "attorney", "lawyer", "localbusiness", "organization", "person"}
        for item in expanded:
            raw_type = item.get("@type")
            types = [raw_type] if isinstance(raw_type, str) else (raw_type or [])
            if not any(str(t).lower() in legal_types for t in types):
                continue

            if item.get("name") and not out.get("name"):
                out["name"] = clean_whitespace(str(item["name"]))
            if item.get("telephone") and not out.get("phone"):
                out["phone"] = clean_whitespace(str(item["telephone"]))
            if item.get("email") and not out.get("email"):
                emails = extract_emails_from_text(str(item["email"]))
                if emails:
                    out["email"] = emails[0]

            addr = item.get("address")
            if isinstance(addr, dict) and not out.get("address"):
                parts = [
                    clean_whitespace(str(addr.get("streetAddress") or "")),
                    clean_whitespace(str(addr.get("addressLocality") or "")),
                    clean_whitespace(str(addr.get("addressRegion") or "")),
                    clean_whitespace(str(addr.get("postalCode") or "")),
                ]
                full = ", ".join([p for p in parts if p])
                if full:
                    out["address"] = full
                if addr.get("addressLocality"):
                    out["city"] = clean_whitespace(str(addr["addressLocality"]))
                if addr.get("addressRegion"):
                    out["state"] = clean_whitespace(str(addr["addressRegion"]))
                if addr.get("postalCode"):
                    out["pin_code"] = clean_whitespace(str(addr["postalCode"]))
            elif isinstance(addr, str) and not out.get("address"):
                out["address"] = clean_whitespace(addr)