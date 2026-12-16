"""Base scraper interface and shared legal-entity extraction logic."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

from config import Settings, get_settings
from database.models import LeadRecord, SourceResult
from utils.helpers import (
    CITY_TO_STATE,
    clean_whitespace,
    extract_domain,
    extract_emails_from_text,
    extract_indian_phones_from_text,
    extract_pin_codes,
    has_legal_relevance,
    is_non_lead_domain,
    is_shared_platform,
    normalize_url,
    parse_location,
)

FIRM_KEYWORDS = (
    "associates",
    "law firm",
    "law practice",
    "law office",
    "law offices",
    "legal practice",
    "legal services",
    "legal solutions",
    "legal studio",
    "law group",
    "llp",
    "chambers",
    "partners",
    "legal",
    "jurists",
    "counsel",
    "solicitors",
    "attorneys",
    "consultancy",
    "consultants",
    "& co",
    "and co",
)

ADVOCATE_PREFIX_RE = re.compile(
    r"\b(?:Adv\.?|Advocate|Senior Advocate|Sr\.?\s*Adv\.?)\s+([A-Z][a-zA-Z\.]+(?:\s+[A-Z][a-zA-Z\.]+){0,5})"
)
EXPERIENCE_RE = re.compile(
    r"\b(\d{1,2})\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:legal\s+|practice\s+)?experience\b",
    re.IGNORECASE,
)
BAR_REG_RE = re.compile(
    r"(?:Bar\s+(?:Council\s+)?(?:Reg(?:istration)?|Enrol(?:l)?ment)?\s*(?:No\.?|Number|ID|#)?\s*[:\-]?\s*([A-Z]{1,5}[\/\-]\d{1,6}[\/\-]\d{2,4}))",
    re.IGNORECASE,
)
ADDRESS_SNIPPET_RE = re.compile(
    r"(?:Address|Office|Chamber(?:s)?|Location)\s*[:\-]\s*([^|\n]{10,160})",
    re.IGNORECASE,
)

SPECIALIZATION_KEYWORDS = {
    "Criminal Lawyer": ("criminal", "bail", "fir", "sessions court", "ndps", "ipc", "bns"),
    "Civil Lawyer": ("civil", "injunction", "recovery", "suit", "partition"),
    "Corporate Lawyer": ("corporate", "company law", "m&a", "nclt", "insolvency", "commercial"),
    "Family & Divorce Lawyer": ("family", "divorce", "matrimonial", "custody", "maintenance", "alimony"),
    "Property & Real Estate Lawyer": ("property", "real estate", "rera", "land", "title", "conveyancing"),
    "Tax & GST Lawyer": ("tax", "gst", "income tax", "customs", "excise"),
    "Intellectual Property (IP) Lawyer": ("intellectual property", "trademark", "patent", "copyright", "ipr"),
    "Labour & Employment Lawyer": ("labour", "labor", "employment", "industrial dispute"),
    "Consumer Protection Lawyer": ("consumer", "ncdrc", "scdrc"),
    "Cyber Crime Lawyer": ("cyber", "it act", "online fraud"),
    "Banking & Finance Lawyer": ("banking", "drt", "sarfaesi", "cheque bounce", "ni act", "138"),
    "Constitutional & Writ Lawyer": ("writ", "constitutional", "high court", "supreme court"),
    "Arbitration & Dispute Resolution": ("arbitration", "mediation", "conciliation"),
}


def infer_specialization(text: str, requested_specialization: str = "") -> str:
    """Infer legal specialization from text, or return requested filter if matched."""
    low = (text or "").lower()
    matched: List[str] = []
    for label, kws in SPECIALIZATION_KEYWORDS.items():
        if any(kw in low for kw in kws):
            matched.append(label)
    if matched:
        return ", ".join(matched[:3])
    if requested_specialization and requested_specialization != "All / General Practice":
        return requested_specialization
    return ""


def infer_designation(text: str) -> str:
    low = (text or "").lower()
    if "senior advocate" in low or "sr. advocate" in low:
        return "Senior Advocate"
    if "managing partner" in low:
        return "Managing Partner"
    if "partner" in low:
        return "Partner / Advocate"
    if "legal consultant" in low:
        return "Legal Consultant"
    if "advocate" in low or "adv." in low:
        return "Advocate"
    if "lawyer" in low or "attorney" in low:
        return "Lawyer"
    if any(k in low for k in FIRM_KEYWORDS):
        return "Law Firm"
    return ""


def split_title_to_name_and_firm(title: str, snippet: str = "") -> Tuple[str, str]:
    """Best-effort split of a search/directory title into (advocate_name, law_firm_name)."""
    raw_title = clean_whitespace(title)
    # Strip trailing site names like " - LinkedIn", " | Justdial", " - Best Lawyers..."
    title_parts = [p.strip() for p in re.split(r"\s+[\|\-–—]\s+", raw_title) if p.strip()]
    nav_prefixes = {"contact us", "contact", "contacts", "about us", "about", "home", "welcome", "reach us"}
    cleaned = title_parts[0] if title_parts else ""
    if cleaned.lower() in nav_prefixes and len(title_parts) > 1:
        cleaned = title_parts[1]
    elif cleaned.lower() in nav_prefixes:
        cleaned = ""
    cleaned = re.sub(r"^(?:Sr\.?\s*)?(?:Adv\.\s*|Advocate\s+)", "", cleaned, flags=re.IGNORECASE).strip()

    advocate_name = ""
    law_firm_name = ""

    low_clean = cleaned.lower()
    is_domain_title = bool(
        re.search(r"\b[a-z0-9\-]+\.(?:com|in|co\.in|org|net|law|legal)\b", low_clean)
    )
    city_mashup = any(
        low_clean == c or low_clean in {f"{c}lawyer", f"{c}lawyers", f"{c}advocate", f"{c}advocates", f"{c}legal"}
        for c in CITY_TO_STATE
    )
    is_firm = any(k in low_clean for k in FIRM_KEYWORDS)

    generic_markers = (
        "top ",
        "best ",
        "list of",
        "find ",
        "hire ",
        "lawyers in",
        "lawyers for",
        "advocates in",
        "advocates for",
        "law firms in",
        "criminal lawyers",
        "civil lawyers",
        "corporate lawyers",
        "family lawyers",
        "directory",
        "bar association",
        "contact details",
    )
    is_generic = (
        city_mashup
        or any(m in low_clean for m in generic_markers)
        or bool(re.match(r"^(?:\d+\s+)?[a-z\s&]+(?:lawyers?|advocates?|attorneys?)\s+(?:in|for|near)\b", low_clean))
    )

    # First check explicit "Advocate <Name>" in raw_title ONLY (never pull another person from snippet)
    adv_match_title = ADVOCATE_PREFIX_RE.search(raw_title)
    if adv_match_title and not is_generic:
        candidate = clean_whitespace(adv_match_title.group(1)).rstrip(".,;:")
        if 2 <= len(candidate) <= 60 and not any(
            k in candidate.lower() for k in ("in ", "at ", "for ", "best")
        ):
            advocate_name = candidate

    if (is_firm or is_domain_title) and not is_generic:
        law_firm_name = cleaned[:120]
    elif (
        not advocate_name
        and not is_generic
        and 2 <= len(cleaned) <= 65
        and len(cleaned.split()) >= 2
    ):
        advocate_name = cleaned

    # Only fall back to snippet on non-LinkedIn pages if title was empty
    if not advocate_name and not law_firm_name and not is_generic and snippet:
        adv_match_snip = ADVOCATE_PREFIX_RE.search(snippet)
        if adv_match_snip:
            candidate = clean_whitespace(adv_match_snip.group(1)).rstrip(".,;:")
            if 2 <= len(candidate) <= 60:
                advocate_name = candidate

    return advocate_name, law_firm_name


def is_individual_lawyer_lead(lead: LeadRecord) -> bool:
    """Return True when the lead represents an individual advocate/lawyer rather than only a firm."""
    adv = clean_whitespace(lead.advocate_name)
    if not adv:
        return False
    low_adv = adv.lower()
    if any(k in low_adv for k in FIRM_KEYWORDS):
        return False
    plural_or_group_tokens = {
        "advocates",
        "lawyers",
        "attorneys",
        "solicitors",
        "jurists",
        "associates",
        "partners",
        "chambers",
        "firm",
        "firms",
        "practice",
        "directory",
        "portal",
        "online",
        "services",
        "solutions",
    }
    if any(tok in plural_or_group_tokens for tok in re.findall(r"[a-z]+", low_adv)):
        return False
    if re.search(r"\b[a-z0-9\-]+\.(?:com|in|co\.in|org|net|law|legal)\b", low_adv):
        return False
    if low_adv in CITY_TO_STATE or any(
        low_adv in {f"{c}lawyer", f"{c}lawyers", f"{c}advocate", f"{c}advocates"}
        for c in CITY_TO_STATE
    ):
        return False
    desig = (lead.designation or "").strip().lower()
    if desig == "law firm":
        return False
    if len(adv.split()) < 2 and desig not in {
        "advocate",
        "senior advocate",
        "lawyer",
        "legal consultant",
        "partner / advocate",
        "managing partner",
    }:
        return False
    return True


def extract_lead_from_search_hit(
    title: str,
    url: str,
    snippet: str,
    location: str,
    requested_specialization: str,
    source_name: str,
) -> Optional[LeadRecord]:
    """Convert a search result hit into a structured LeadRecord if legally relevant."""
    norm_url = normalize_url(url)
    if not norm_url or is_non_lead_domain(norm_url):
        return None
    if not has_legal_relevance(title, snippet, norm_url):
        return None

    city, state, _ = parse_location(location)
    combined = f"{title} {snippet}"

    # Never pull a "People also viewed" name from a LinkedIn snippet
    is_li_profile = "linkedin.com/in/" in norm_url.lower()
    advocate_name, law_firm_name = split_title_to_name_and_firm(
        title, "" if is_li_profile else snippet
    )
    if not advocate_name and not law_firm_name and is_li_profile:
        slug = norm_url.rstrip("/").split("/in/")[-1].split("?")[0]
        slug_clean = re.sub(r"-[0-9a-f]{6,}$", "", slug)
        slug_clean = re.sub(r"-\d+$", "", slug_clean)
        parts = [p.capitalize() for p in slug_clean.split("-") if p.isalpha() and len(p) > 1]
        if 2 <= len(parts) <= 4:
            advocate_name = " ".join(parts)
    if not advocate_name and not law_firm_name:
        # Still allow URL to be crawled by WebsiteScraper even if title was generic
        return None

    emails = extract_emails_from_text(combined)
    phones = extract_indian_phones_from_text(combined)
    pins = extract_pin_codes(combined)

    exp_match = EXPERIENCE_RE.search(combined)
    years_experience = f"{exp_match.group(1)} years" if exp_match else ""

    bar_match = BAR_REG_RE.search(combined)
    bar_registration = clean_whitespace(bar_match.group(1)) if bar_match else ""

    addr_match = ADDRESS_SNIPPET_RE.search(snippet)
    office_address = clean_whitespace(addr_match.group(1)) if addr_match else ""

    domain = extract_domain(norm_url)
    website_url = ""
    linkedin_url = ""
    facebook_url = ""
    google_maps_url = ""

    if "linkedin.com" in domain:
        linkedin_url = norm_url
    elif "facebook.com" in domain or "fb.com" in domain:
        facebook_url = norm_url
    elif "google.com/maps" in norm_url or "maps.google.com" in domain or "maps.app.goo.gl" in domain:
        google_maps_url = norm_url
    elif not is_shared_platform(norm_url):
        website_url = norm_url

    return LeadRecord(
        advocate_name=advocate_name,
        law_firm_name=law_firm_name,
        designation=infer_designation(combined),
        specialization=infer_specialization(combined, requested_specialization),
        phone=phones[0] if phones else "",
        email=emails[0] if emails else "",
        office_address=office_address,
        city=city,
        state=state,
        pin_code=pins[0] if pins else "",
        website_url=website_url,
        linkedin_url=linkedin_url,
        facebook_url=facebook_url,
        google_maps_url=google_maps_url,
        source_website=norm_url,
        source_name=source_name,
        years_experience=years_experience,
        bar_registration=bar_registration,
        profile_description=clean_whitespace(snippet)[:400],
        phone_corroborated=False,
    )


class BaseScraper(ABC):
    """Abstract base class for all data discovery and scraping modules."""

    name: str = "base"

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def build_queries(self, location: str, specialization: str = "") -> List[str]:
        """Generate targeted legal lead queries preserving any sub-city area entered by the user."""
        city, state, _ = parse_location(location)
        raw_parts = [p.strip() for p in location.split(",") if p.strip() and p.strip().lower() != "india"]
        if len(raw_parts) >= 2 and raw_parts[0].lower() not in CITY_TO_STATE:
            # Sub-city locality entered (e.g. "Vaishali Nagar, Jaipur")
            area_query = " ".join(raw_parts[:2])
        else:
            area_query = city or (raw_parts[0] if raw_parts else location.strip())
        loc_full = f"{area_query} {state}".strip() if (state and state.lower() not in area_query.lower()) else area_query

        spec_clean = (
            ""
            if not specialization or specialization == "All / General Practice"
            else specialization.replace(" & ", " ").strip()
        )

        queries: List[str] = []
        if spec_clean:
            queries.extend(
                [
                    f"advocate {spec_clean} {area_query} contact email phone",
                    f"{spec_clean} {area_query} advocate contact",
                    f"advocate {spec_clean} {area_query} directory",
                    f"best {spec_clean} in {area_query} contact",
                ]
            )
        else:
            queries.extend(
                [
                    f"advocate {area_query} contact email phone",
                    f"advocates in {loc_full}",
                    f"{area_query} advocates directory email phone",
                    f"advocate chamber {area_query} email contact",
                    f"criminal civil lawyer {area_query} advocate contact",
                ]
            )
        return list(dict.fromkeys(queries))

    @abstractmethod
    def search(
        self,
        location: str,
        specialization: str = "",
        max_results: int = 30,
    ) -> SourceResult:
        """Discover and extract advocate/lawyer leads."""
        raise NotImplementedError