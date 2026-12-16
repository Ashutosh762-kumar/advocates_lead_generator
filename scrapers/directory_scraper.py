"""Public business/legal directory & OpenStreetMap Overpass scraper."""

from __future__ import annotations

import re
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from config import Settings, get_settings
from database.models import LeadRecord, SourceResult
from scrapers.base import (
    BAR_REG_RE,
    BaseScraper,
    infer_designation,
    infer_specialization,
    is_individual_lawyer_lead,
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
    is_shared_platform,
    make_http_session,
    normalize_url,
    parse_location,
)
from utils.logger import get_logger

logger = get_logger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

BLOCK_INDICATORS = (
    "attention required! | cloudflare",
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
    "enable javascript and cookies to continue",
)


class DirectoryScraper(BaseScraper):
    """Collects public legal directory records from OpenStreetMap & permitted public directories."""

    name = "Public Directories & OpenStreetMap"

    def __init__(self, settings: Optional[Settings] = None) -> None:
        super().__init__(settings)
        self.session = make_http_session(max_retries=0)
        self.rate_limiter = DomainRateLimiter(max(1.0, self.settings.rate_limit_seconds))
        self.robots = RobotsTxtChecker(
            self.session, self.settings.user_agent, timeout=5
        )

    def search(
        self,
        location: str,
        specialization: str = "",
        max_results: int = 30,
        directory_urls: Optional[List[str]] = None,
        individual_only: bool = True,
    ) -> SourceResult:
        leads: List[LeadRecord] = []
        discovered_urls: List[str] = []
        errors: List[str] = []
        discovered_count = 0

        # 1. OpenStreetMap Nominatim + Overpass (no API key needed)
        try:
            osm_leads, osm_websites, osm_raw = self._search_openstreetmap(
                location=location,
                specialization=specialization,
                max_results=max_results,
            )
            if individual_only:
                osm_leads = [l for l in osm_leads if is_individual_lawyer_lead(l)]
            leads.extend(osm_leads)
            discovered_urls.extend(osm_websites)
            discovered_count += osm_raw
        except Exception as exc:
            logger.warning("OpenStreetMap directory lookup failed: %s", exc)
            errors.append(f"OpenStreetMap: {exc}")

        # 2. Publicly accessible directory / bar association URLs (proactive + search-discovered)
        proactive_dirs = self._build_proactive_directory_urls(location, specialization)
        all_dir_urls = list(dict.fromkeys(proactive_dirs + list(directory_urls or [])))

        for dir_url in all_dir_urls[:10]:
            if len(leads) >= max(60, max_results * 2):
                break
            try:
                dir_leads, extra_urls = self._scrape_public_directory_page(
                    url=dir_url,
                    location=location,
                    specialization=specialization,
                    per_page_limit=max(60, max_results * 2),
                )
                if individual_only:
                    dir_leads = [l for l in dir_leads if is_individual_lawyer_lead(l)]
                leads.extend(dir_leads)
                discovered_urls.extend(extra_urls)
                discovered_count += len(dir_leads)
            except Exception as exc:
                logger.debug("Public directory skip (%s): %s", dir_url, exc)

        success = bool(leads) or not errors
        return SourceResult(
            source_name=self.name,
            success=success,
            leads=leads,
            discovered_urls=list(dict.fromkeys(discovered_urls)),
            discovered_count=discovered_count,
            error_message="; ".join(errors[:2]) if not success else "",
        )

    def _resolve_city_bbox(self, location: str) -> Optional[Tuple[float, float, float, float]]:
        """Resolve location string to (south, west, north, east) bounding box via Nominatim."""
        city, state, country = parse_location(location)
        query = ", ".join([p for p in (city or location, state, country) if p])
        self.rate_limiter.wait("nominatim.openstreetmap.org")
        resp = self.session.get(
            NOMINATIM_URL,
            params={"q": query, "format": "json", "limit": 1},
            timeout=self.settings.request_timeout,
        )
        if resp.status_code != 200:
            return None
        items = resp.json() or []
        if not items:
            return None
        bbox = items[0].get("boundingbox")
        if not bbox or len(bbox) != 4:
            return None
        # Nominatim returns [south, north, west, east]
        south, north, west, east = map(float, bbox)
        return south, west, north, east

    def _search_openstreetmap(
        self,
        location: str,
        specialization: str,
        max_results: int,
    ) -> Tuple[List[LeadRecord], List[str], int]:
        bbox = self._resolve_city_bbox(location)
        if not bbox:
            return [], [], 0

        south, west, north, east = bbox
        # Clamp oversized bounding boxes (> ~1.2 deg) so Overpass stays fast & polite
        if (north - south) > 1.2 or (east - west) > 1.2:
            clat = (south + north) / 2.0
            clon = (west + east) / 2.0
            south, north = clat - 0.35, clat + 0.35
            west, east = clon - 0.35, clon + 0.35

        overpass_query = f"""
        [out:json][timeout:10];
        (
          node["office"="lawyer"]({south},{west},{north},{east});
          way["office"="lawyer"]({south},{west},{north},{east});
        );
        out center {min(100, max_results * 2)};
        """

        data = None
        for endpoint in OVERPASS_URLS:
            try:
                self.rate_limiter.wait(extract_domain(endpoint))
                resp = self.session.post(
                    endpoint,
                    data={"data": overpass_query},
                    timeout=(5, 12),
                )
                if resp.status_code == 200:
                    data = resp.json()
                    break
            except Exception as exc:
                logger.debug("Overpass endpoint %s failed: %s", endpoint, exc)
                continue

        if not data:
            return [], [], 0

        city, state, _ = parse_location(location)
        elements = data.get("elements") or []
        leads: List[LeadRecord] = []
        websites: List[str] = []

        for el in elements:
            tags: Dict[str, str] = el.get("tags") or {}
            name = clean_whitespace(tags.get("name") or tags.get("operator"))
            if not name:
                continue

            osm_type = el.get("type", "node")
            osm_id = el.get("id")
            osm_url = f"https://www.openstreetmap.org/{osm_type}/{osm_id}"

            raw_phone = clean_whitespace(
                tags.get("phone") or tags.get("contact:phone") or tags.get("mobile")
            )
            phones = extract_indian_phones_from_text(raw_phone)
            raw_email = clean_whitespace(tags.get("email") or tags.get("contact:email"))
            emails = extract_emails_from_text(raw_email)

            website = normalize_url(tags.get("website") or tags.get("contact:website") or "")
            if website and not is_shared_platform(website):
                websites.append(website)

            addr_parts = [
                tags.get("addr:full"),
                tags.get("addr:housenumber"),
                tags.get("addr:street"),
                tags.get("addr:suburb") or tags.get("addr:neighbourhood"),
                tags.get("addr:city") or city,
                tags.get("addr:state") or state,
                tags.get("addr:postcode"),
            ]
            office_address = clean_whitespace(
                ", ".join([str(p).strip() for p in addr_parts if p])
            )
            pin_code = clean_whitespace(tags.get("addr:postcode"))
            if not pin_code:
                pins = extract_pin_codes(office_address)
                pin_code = pins[0] if pins else ""

            adv_name, firm_name = split_title_to_name_and_firm(name)
            desc = clean_whitespace(tags.get("description") or tags.get("note") or "")
            combined_info = f"{name} {desc} {tags.get('office', '')}"

            leads.append(
                LeadRecord(
                    advocate_name=adv_name,
                    law_firm_name=firm_name or (name if not adv_name else ""),
                    designation=infer_designation(combined_info),
                    specialization=infer_specialization(combined_info, specialization),
                    phone=phones[0] if phones else "",
                    email=emails[0] if emails else "",
                    office_address=office_address,
                    city=clean_whitespace(tags.get("addr:city")) or city,
                    state=clean_whitespace(tags.get("addr:state")) or state,
                    pin_code=pin_code,
                    website_url=website,
                    source_website=osm_url,
                    source_name="OpenStreetMap (Overpass)",
                    profile_description=desc[:350],
                    phone_corroborated=bool(phones),
                )
            )

        return leads, websites, len(elements)

    @staticmethod
    def _build_proactive_directory_urls(location: str, specialization: str) -> List[str]:
        """Generate permitted public city directory URLs from user-entered location."""
        city, state, _ = parse_location(location)
        if not city:
            return []
        city_slug = re.sub(r"[^a-z0-9]+", "-", city.lower()).strip("-")
        state_slug = re.sub(r"[^a-z0-9]+", "-", state.lower()).strip("-") if state else ""

        urls = [
            f"https://www.freelaw.in/advocates-in-{city_slug}",
            f"https://www.freelaw.in/advocates-in-{city_slug}-district",
        ]
        if state_slug:
            spec_map = {
                "Criminal Lawyer": "criminal-lawyers",
                "Civil Lawyer": "civil-lawyers",
                "Corporate Lawyer": "corporate-lawyers",
                "Family & Divorce Lawyer": "family-lawyers",
                "Property & Real Estate Lawyer": "property-lawyers",
                "Tax & GST Lawyer": "tax-lawyers",
            }
            spec_slug = spec_map.get(specialization)
            if spec_slug:
                urls.append(f"https://truelawyer.in/{spec_slug}/{state_slug}/{city_slug}")
            urls.append(f"https://truelawyer.in/lawyers/{state_slug}/{city_slug}")
        return urls

    def _scrape_public_directory_page(
        self,
        url: str,
        location: str,
        specialization: str,
        per_page_limit: int = 35,
    ) -> Tuple[List[LeadRecord], List[str]]:
        """Extract leads from a public bar/legal directory page if permitted by robots.txt."""
        norm = normalize_url(url)
        if not norm or not self.robots.can_fetch(norm):
            return [], []

        domain = extract_domain(norm)
        self.rate_limiter.wait(domain)

        try:
            resp = self.session.get(norm, timeout=(5, 16))
        except Exception:
            return [], []

        if resp.status_code in (401, 403, 429) or resp.status_code >= 400:
            logger.info("Directory %s returned HTTP %s; skipping respectfully.", domain, resp.status_code)
            return [], []

        html = resp.text or ""
        low = html[:6000].lower()
        if any(m in low for m in BLOCK_INDICATORS):
            logger.info("Directory %s presented anti-bot/CAPTCHA challenge; skipping.", domain)
            return [], []

        soup = BeautifulSoup(html, "lxml")
        city, state, _ = parse_location(location)
        leads_by_id: Dict[str, LeadRecord] = {}
        extra_urls: List[str] = []

        # 2a. Collect outbound firm websites listed on directory/listicle pages
        for a in soup.find_all("a", href=True):
            href = clean_whitespace(a.get("href"))
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            abs_href = normalize_url(urljoin(norm, href))
            if not abs_href:
                continue
            href_dom = extract_domain(abs_href)
            if href_dom and href_dom != domain and not is_shared_platform(abs_href):
                if has_legal_relevance(a.get_text(" ", strip=True), abs_href, abs_href):
                    extra_urls.append(abs_href)

        # 2b. Extract structured advocate cards (e.g., freelaw.in fl-advcard) + generic cards/rows FIRST
        label_noise = {
            "practice at",
            "practice area",
            "practice areas",
            "experience",
            "courts",
            "address",
            "contact",
            "specialization",
            "location",
            "languages",
            "about",
            "verified",
            "request a callback",
            "call now",
            "view profile",
        }
        adv_cards = soup.select("div.fl-advcard")
        candidate_blocks = (
            adv_cards
            if adv_cards
            else soup.find_all(["tr", "article", "li", "div"], limit=450)
        )
        for block in candidate_blocks:
            # Skip outer wrapper divs that contain multiple inner cards/headings
            if (
                not adv_cards
                and block.name == "div"
                and len(block.find_all(["h2", "h3", "h4"], recursive=True)) > 2
            ):
                continue
            text = clean_whitespace(block.get_text(" ", strip=True))
            if len(text) < 25 or len(text) > 650:
                continue
            if not has_legal_relevance("", text, norm):
                continue

            phones = extract_indian_phones_from_text(text)
            for tel_a in block.find_all("a", href=re.compile(r"^tel:", re.I)):
                raw_tel = (tel_a.get("href") or "")[4:].strip()
                for ph in extract_indian_phones_from_text(raw_tel):
                    if ph not in phones:
                        phones.insert(0, ph)

            emails = [
                e
                for e in extract_emails_from_text(text)
                if not e.endswith(f"@{domain}")
            ]
            pins = extract_pin_codes(text)
            if not phones and not emails and not pins:
                continue

            # Prefer real semantic headings or name links before bold/strong labels
            title_cand = ""
            for tag in block.find_all(["h2", "h3", "h4", "a", "strong", "b"]):
                cand = clean_whitespace(tag.get_text())
                if not cand or len(cand) < 3 or len(cand) > 90:
                    continue
                if cand.lower().strip(":") in label_noise:
                    continue
                if tag.name == "a":
                    href_val = (tag.get("href") or "").lower()
                    if any(skip in href_val for skip in ("tel:", "mailto:", "login", "contact", "email-protection")):
                        continue
                    if cand.replace("+", "").replace("-", "").replace(" ", "").isdigit():
                        continue
                title_cand = cand
                break
            if not title_cand:
                continue

            adv_name, firm_name = split_title_to_name_and_firm(title_cand, text)
            identity = (adv_name or firm_name).lower()
            if not identity or identity in leads_by_id or identity in label_noise:
                continue

            bar_match = BAR_REG_RE.search(text)
            leads_by_id[identity] = LeadRecord(
                advocate_name=adv_name,
                law_firm_name=firm_name,
                designation=infer_designation(text),
                specialization=infer_specialization(text, specialization),
                phone=phones[0] if phones else "",
                email=emails[0] if emails else "",
                office_address="",
                city=city,
                state=state,
                pin_code=pins[0] if pins else "",
                source_website=norm,
                source_name=f"Public Directory ({domain})",
                bar_registration=clean_whitespace(bar_match.group(1)) if bar_match else "",
                profile_description=text[:300],
                phone_corroborated=bool(block.find("a", href=re.compile(r"^tel:", re.I))),
            )
            if len(leads_by_id) >= per_page_limit:
                break

        # 2c. Enrich or add from JSON-LD ItemList / LegalService / Attorney nodes
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw_json = script.string or script.get_text()
            if not raw_json:
                continue
            for lead in self._extract_leads_from_json_ld(
                raw_json, norm, domain, city, state, specialization
            ):
                ident = (lead.advocate_name or lead.law_firm_name).lower()
                if not ident:
                    continue
                if ident in leads_by_id:
                    existing = leads_by_id[ident]
                    leads_by_id[ident] = existing.model_copy(
                        update={
                            "phone": existing.phone or lead.phone,
                            "email": existing.email or lead.email,
                            "office_address": existing.office_address or lead.office_address,
                            "pin_code": existing.pin_code or lead.pin_code,
                            "website_url": existing.website_url or lead.website_url,
                        }
                    )
                elif len(leads_by_id) < per_page_limit and (
                    lead.phone or lead.email or lead.office_address or lead.website_url
                ):
                    leads_by_id[ident] = lead

        leads = list(leads_by_id.values())
        time.sleep(0.2)
        return leads, list(dict.fromkeys(extra_urls))

    def _extract_leads_from_json_ld(
        self,
        raw_json: str,
        page_url: str,
        domain: str,
        city: str,
        state: str,
        specialization: str,
    ) -> List[LeadRecord]:
        import json

        try:
            data = json.loads(raw_json)
        except Exception:
            return []

        items: List[dict] = []
        stack = data if isinstance(data, list) else [data]
        while stack:
            cur = stack.pop(0)
            if not isinstance(cur, dict):
                continue
            if "@graph" in cur and isinstance(cur["@graph"], list):
                stack.extend([x for x in cur["@graph"] if isinstance(x, dict)])
            if "itemListElement" in cur and isinstance(cur["itemListElement"], list):
                for el in cur["itemListElement"]:
                    if isinstance(el, dict):
                        stack.append(el.get("item") if isinstance(el.get("item"), dict) else el)
            items.append(cur)

        legal_types = {"legalservice", "attorney", "lawyer", "localbusiness", "person"}
        out: List[LeadRecord] = []
        for item in items:
            raw_type = item.get("@type")
            types = [raw_type] if isinstance(raw_type, str) else (raw_type or [])
            if not any(str(t).lower() in legal_types for t in types):
                continue
            name = clean_whitespace(str(item.get("name") or ""))
            if not name or domain in name.lower():
                continue

            phones = extract_indian_phones_from_text(str(item.get("telephone") or ""))
            emails = [
                e
                for e in extract_emails_from_text(str(item.get("email") or ""))
                if not e.endswith(f"@{domain}")
            ]
            addr_str = ""
            pin = ""
            addr = item.get("address")
            if isinstance(addr, dict):
                addr_str = ", ".join(
                    [
                        clean_whitespace(str(addr.get(k) or ""))
                        for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode")
                        if addr.get(k)
                    ]
                )
                pin = clean_whitespace(str(addr.get("postalCode") or ""))
            elif isinstance(addr, str):
                addr_str = clean_whitespace(addr)
                pins = extract_pin_codes(addr_str)
                pin = pins[0] if pins else ""

            website = normalize_url(str(item.get("url") or ""))
            if website and is_shared_platform(website):
                website = ""

            adv_name, firm_name = split_title_to_name_and_firm(name)
            if not adv_name and not firm_name:
                continue
            out.append(
                LeadRecord(
                    advocate_name=adv_name,
                    law_firm_name=firm_name,
                    designation=infer_designation(name),
                    specialization=infer_specialization(
                        f"{name} {item.get('description', '')}", specialization
                    ),
                    phone=phones[0] if phones else "",
                    email=emails[0] if emails else "",
                    office_address=addr_str,
                    city=city,
                    state=state,
                    pin_code=pin,
                    website_url=website,
                    source_website=page_url,
                    source_name=f"Public Directory ({domain})",
                    profile_description=clean_whitespace(str(item.get("description") or ""))[:300],
                    phone_corroborated=bool(phones),
                )
            )
        return out