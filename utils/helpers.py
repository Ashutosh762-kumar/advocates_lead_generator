"""Shared URL, text, rate-limiting, robots.txt, and extraction helpers."""

from __future__ import annotations

import re
import threading
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import phonenumbers
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from config import get_settings
from utils.logger import get_logger

logger = get_logger(__name__)

# Shared aggregator / directory / social domains where domain alone does NOT identify one firm
SHARED_PLATFORM_DOMAINS = {
    "linkedin.com",
    "in.linkedin.com",
    "facebook.com",
    "m.facebook.com",
    "fb.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "justdial.com",
    "sulekha.com",
    "indiamart.com",
    "lawrato.com",
    "vidhikarya.com",
    "vakilsearch.com",
    "myadvo.in",
    "pathlegal.com",
    "legalkart.com",
    "soolegal.com",
    "kaanoon.com",
    "indiankanoon.org",
    "advocatekhoj.com",
    "barandbench.com",
    "livelaw.in",
    "legalserviceindia.com",
    "lawyersclubindia.com",
    "yellowpages.in",
    "truelawyer.in",
    "threebestrated.in",
    "mylawindia.com",
    "lawzana.com",
    "datagemba.com",
    "legalmatch.in",
    "legistify.com",
    "vakilno1.com",
    "indiacom.com",
    "asklaila.com",
    "freelaw.in",
    "webindia123.com",
    "yellowpages.webindia123.com",
    "getlaw.in",
    "theindianlegaldirectory.com",
    "idbf.in",
    "eindiabusiness.com",
    "google.com",
    "maps.google.com",
    "goo.gl",
    "maps.app.goo.gl",
    "wikipedia.org",
    "en.wikipedia.org",
    "quora.com",
    "reddit.com",
}

# Sites that clearly are news/blogs/job boards/reference rather than a lead profile
NON_LEAD_DOMAINS = {
    "wikipedia.org",
    "en.wikipedia.org",
    "indiankanoon.org",
    "casemine.com",
    "livelaw.in",
    "barandbench.com",
    "scconline.com",
    "manupatrafast.com",
    "naukri.com",
    "indeed.com",
    "glassdoor.co.in",
    "internshala.com",
    "quora.com",
    "reddit.com",
    "youtube.com",
    "amazon.in",
    "flipkart.com",
    "timesofindia.indiatimes.com",
    "hindustantimes.com",
    "ndtv.com",
    "thehindu.com",
    "indianexpress.com",
    "news18.com",
    "lawctopus.com",
    "hunter.io",
    "contactout.com",
    "rocketreach.co",
    "apollo.io",
    "lusha.com",
    "zoominfo.com",
    "signalhire.com",
    "scribd.com",
    "slideshare.net",
    "academia.edu",
    "researchgate.net",
    "studocu.com",
    "pdfcoffee.com",
    "indiacustomercare.com",
}

DUMMY_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "test.com",
    "domain.com",
    "email.com",
    "sentry.io",
    "wixpress.com",
    "w3.org",
    "schema.org",
    "googleapis.com",
    "googleusercontent.com",
}

INDIAN_STATES = {
    "andhra pradesh",
    "arunachal pradesh",
    "assam",
    "bihar",
    "chhattisgarh",
    "goa",
    "gujarat",
    "haryana",
    "himachal pradesh",
    "jharkhand",
    "karnataka",
    "kerala",
    "madhya pradesh",
    "maharashtra",
    "manipur",
    "meghalaya",
    "mizoram",
    "nagaland",
    "odisha",
    "punjab",
    "rajasthan",
    "sikkim",
    "tamil nadu",
    "telangana",
    "tripura",
    "uttar pradesh",
    "uttarakhand",
    "west bengal",
    "delhi",
    "new delhi",
    "chandigarh",
    "jammu and kashmir",
    "ladakh",
    "puducherry",
}

CITY_TO_STATE = {
    "jaipur": "Rajasthan",
    "jodhpur": "Rajasthan",
    "udaipur": "Rajasthan",
    "kota": "Rajasthan",
    "ajmer": "Rajasthan",
    "bikaner": "Rajasthan",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "mumbai": "Maharashtra",
    "pune": "Maharashtra",
    "nagpur": "Maharashtra",
    "nashik": "Maharashtra",
    "thane": "Maharashtra",
    "bengaluru": "Karnataka",
    "bangalore": "Karnataka",
    "mysuru": "Karnataka",
    "hyderabad": "Telangana",
    "chennai": "Tamil Nadu",
    "coimbatore": "Tamil Nadu",
    "madurai": "Tamil Nadu",
    "kolkata": "West Bengal",
    "ahmedabad": "Gujarat",
    "surat": "Gujarat",
    "vadodara": "Gujarat",
    "rajkot": "Gujarat",
    "lucknow": "Uttar Pradesh",
    "kanpur": "Uttar Pradesh",
    "noida": "Uttar Pradesh",
    "ghaziabad": "Uttar Pradesh",
    "prayagraj": "Uttar Pradesh",
    "allahabad": "Uttar Pradesh",
    "varanasi": "Uttar Pradesh",
    "agra": "Uttar Pradesh",
    "chandigarh": "Chandigarh",
    "gurugram": "Haryana",
    "gurgaon": "Haryana",
    "faridabad": "Haryana",
    "indore": "Madhya Pradesh",
    "bhopal": "Madhya Pradesh",
    "jabalpur": "Madhya Pradesh",
    "patna": "Bihar",
    "kochi": "Kerala",
    "ernakulam": "Kerala",
    "thiruvananthapuram": "Kerala",
    "bhubaneswar": "Odisha",
    "guwahati": "Assam",
    "dehradun": "Uttarakhand",
    "raipur": "Chhattisgarh",
    "ranchi": "Jharkhand",
}

EMAIL_REGEX = re.compile(
    r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,12}\b"
)
PIN_CODE_REGEX = re.compile(r"\b([1-9][0-9]{5})\b")
PHONE_CANDIDATE_REGEX = re.compile(
    r"(?:\+?\s*91[\s\-\.]?)?(?:\(?0?\d{2,4}\)?[\s\-\.]?)?\d{3,5}[\s\-\.]?\d{4,6}"
)
LEGAL_KEYWORDS = {
    "advocate",
    "advocates",
    "lawyer",
    "lawyers",
    "law firm",
    "legal",
    "attorney",
    "chambers",
    "associates",
    "counsel",
    "solicitor",
    "notary",
    "high court",
    "district court",
    "bar council",
    "bar association",
    "litigation",
    "ll.b",
    "llb",
    "llm",
    "vakil",
}


def clean_whitespace(text: Optional[str]) -> str:
    """Collapse repeated whitespace and trim."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text)).strip()


def parse_location(location: str) -> Tuple[str, str, str]:
    """Parse free-form location into (city, state, country)."""
    raw = clean_whitespace(location)
    if not raw:
        return "", "", "India"

    parts = [p.strip() for p in raw.split(",") if p.strip()]
    city = ""
    state = ""
    country = "India"

    if len(parts) >= 3:
        if parts[1].lower() in CITY_TO_STATE and parts[2].lower() in INDIAN_STATES:
            # e.g., "Vaishali Nagar, Jaipur, Rajasthan"
            city = parts[1]
            state = parts[2]
        elif parts[1].lower() in CITY_TO_STATE and parts[2].lower() == "india":
            # e.g., "Andheri West, Mumbai, India"
            city = parts[1]
        else:
            city = parts[0]
            state = parts[1]
            country = parts[2]
    elif len(parts) == 2:
        p0, p1 = parts[0], parts[1]
        if p1.lower() == "india":
            if p0.lower() in INDIAN_STATES:
                state = p0.title()
            else:
                city = p0
        elif p1.lower() in CITY_TO_STATE and p0.lower() not in CITY_TO_STATE:
            # e.g., "Vaishali Nagar, Jaipur" -> city=Jaipur, state=Rajasthan
            city = p1
        else:
            city = p0
            state = p1
    else:
        token = parts[0]
        if token.lower() in INDIAN_STATES and token.lower() not in {"delhi", "new delhi", "chandigarh"}:
            state = token.title()
        else:
            city = token

    if city and not state:
        state = CITY_TO_STATE.get(city.lower(), "")

    return city.title() if city else "", state.title() if state else "", country


def extract_domain(url: str) -> str:
    """Return lowercase domain without leading www."""
    if not url:
        return ""
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        host = (parsed.netloc or "").lower().split(":")[0]
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def normalize_url(url: Optional[str]) -> str:
    """Canonicalize URL (strip fragment, trailing slash normalization, default https)."""
    if not url:
        return ""
    raw = clean_whitespace(url)
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    try:
        parsed = urlparse(raw)
        if not parsed.netloc:
            return ""
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        path = parsed.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return urlunparse((scheme, netloc, path, "", parsed.query, ""))
    except Exception:
        return ""


def is_shared_platform(url: str) -> bool:
    """Return True if URL belongs to a multi-tenant directory or social network."""
    domain = extract_domain(url)
    if not domain:
        return False
    return any(
        domain == d or domain.endswith(f".{d}") for d in SHARED_PLATFORM_DOMAINS
    )


def is_non_lead_domain(url: str) -> bool:
    """Return True if URL belongs to a news, wiki, or job board domain."""
    domain = extract_domain(url)
    if not domain:
        return False
    return any(domain == d or domain.endswith(f".{d}") for d in NON_LEAD_DOMAINS)


def extract_pin_codes(text: str) -> List[str]:
    """Extract plausible 6-digit Indian PIN codes from text."""
    if not text:
        return []
    return list(dict.fromkeys(PIN_CODE_REGEX.findall(text)))


def extract_emails_from_text(text: str) -> List[str]:
    """Extract valid-looking, non-placeholder email addresses (including [at]/[dot] obfuscations)."""
    if not text:
        return []
    # Normalize common public email obfuscations like "name [at] domain [dot] com"
    deobfuscated = re.sub(
        r"\s*(?:\[|\()\s*at\s*(?:\]|\))\s*", "@", text, flags=re.IGNORECASE
    )
    deobfuscated = re.sub(
        r"\s*(?:\[|\()\s*dot\s*(?:\]|\))\s*", ".", deobfuscated, flags=re.IGNORECASE
    )
    matches = EMAIL_REGEX.findall(deobfuscated)
    cleaned: List[str] = []
    for raw in matches:
        email = raw.strip().lower().rstrip(".")
        if any(
            email.endswith(ext)
            for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")
        ):
            continue
        domain = email.split("@")[-1]
        if domain in DUMMY_EMAIL_DOMAINS:
            continue
        if email.startswith(("noreply@", "no-reply@", "donotreply@")):
            continue
        if email not in cleaned:
            cleaned.append(email)
    return cleaned


def extract_indian_phones_from_text(text: str) -> List[str]:
    """Extract and E.164-format valid Indian phone numbers from text."""
    if not text:
        return []
    found: List[str] = []

    # First try phonenumbers PhoneNumberMatcher which handles Indian spacing/prefixes reliably
    try:
        for match in phonenumbers.PhoneNumberMatcher(text, "IN"):
            num = match.number
            if phonenumbers.is_valid_number_for_region(num, "IN"):
                formatted = phonenumbers.format_number(
                    num, phonenumbers.PhoneNumberFormat.E164
                )
                if formatted not in found:
                    found.append(formatted)
    except Exception:
        pass

    # Fallback regex scan for compact 10-digit numbers not caught by matcher
    if not found:
        for candidate in PHONE_CANDIDATE_REGEX.findall(text):
            digits = re.sub(r"\D", "", candidate)
            if len(digits) < 10 or len(digits) > 13:
                continue
            try:
                parsed = phonenumbers.parse(candidate, "IN")
                if phonenumbers.is_valid_number_for_region(parsed, "IN"):
                    formatted = phonenumbers.format_number(
                        parsed, phonenumbers.PhoneNumberFormat.E164
                    )
                    if formatted not in found:
                        found.append(formatted)
            except Exception:
                continue

    return found


def has_legal_relevance(title: str, snippet: str, url: str = "") -> bool:
    """Check whether a search result/page is genuinely related to legal professionals."""
    if is_non_lead_domain(url):
        return False
    combined = f"{title} {snippet} {url}".lower()
    if any(kw in combined for kw in LEGAL_KEYWORDS):
        return True
    return False


class DomainRateLimiter:
    """Thread-safe per-domain rate limiter."""

    def __init__(self, min_interval: float = 1.2) -> None:
        self.min_interval = max(0.1, min_interval)
        self._lock = threading.Lock()
        self._last_access: Dict[str, float] = {}

    def wait(self, domain: str) -> None:
        key = domain.lower() or "default"
        with self._lock:
            now = time.monotonic()
            last = self._last_access.get(key, 0.0)
            elapsed = now - last
            sleep_for = self.min_interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)
            self._last_access[key] = time.monotonic()


class RobotsTxtChecker:
    """Caches and evaluates robots.txt rules per origin without bypassing blocks."""

    def __init__(self, session: requests.Session, user_agent: str, timeout: int = 8) -> None:
        self._session = session
        self._user_agent = user_agent
        self._timeout = timeout
        self._cache: Dict[str, Optional[RobotFileParser]] = {}
        self._lock = threading.Lock()

    def can_fetch(self, url: str) -> bool:
        try:
            parsed = urlparse(url)
            origin = f"{parsed.scheme}://{parsed.netloc}"
        except Exception:
            return False

        with self._lock:
            if origin in self._cache:
                rp = self._cache[origin]
                found = True
            else:
                rp = None
                found = False

        if not found:
            rp = self._fetch_robots(origin)
            with self._lock:
                self._cache[origin] = rp

        if rp is None:
            # No robots.txt (404) or unreachable -> allow standard public crawl with rate limit
            return True
        try:
            return rp.can_fetch(self._user_agent, url) and rp.can_fetch("*", url)
        except Exception:
            return True

    def _fetch_robots(self, origin: str) -> Optional[RobotFileParser]:
        robots_url = f"{origin}/robots.txt"
        try:
            resp = self._session.get(robots_url, timeout=self._timeout)
            if resp.status_code in (401, 403):
                # Explicitly restricted robots/root -> treat conservatively as disallowed
                rp = RobotFileParser()
                rp.parse(["User-agent: *", "Disallow: /"])
                return rp
            if resp.status_code != 200 or not resp.text:
                return None
            rp = RobotFileParser()
            rp.parse(resp.text.splitlines())
            return rp
        except Exception:
            return None


def make_http_session(
    user_agent: Optional[str] = None,
    max_retries: Optional[int] = None,
) -> requests.Session:
    """Build a requests Session with sane retry & timeout headers."""
    settings = get_settings()
    session = requests.Session()
    retries = settings.max_retries if max_retries is None else max_retries
    retry = Retry(
        total=retries,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD", "POST"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(
        {
            "User-Agent": user_agent or settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
        }
    )
    return session