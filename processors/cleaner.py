"""Data cleaning, normalization, and irrelevant-result filtering."""

from __future__ import annotations

import re
from typing import List

from database.models import LeadRecord
from utils.helpers import (
    CITY_TO_STATE,
    clean_whitespace,
    extract_pin_codes,
    is_non_lead_domain,
    normalize_url,
    parse_location,
)

GENERIC_LISTICLE_RE = re.compile(
    r"^(?:top\s+\d*|best\s+\d*|\d+\s+best|list\s+of|find\s+(?:best\s+)?|hire\s+|"
    r"(?:criminal|civil|corporate|family|property|tax|cyber|divorce)?\s*"
    r"(?:lawyers?|advocates?|attorneys?|law\s+firms?)\s+(?:in|for|near)\s+)",
    re.IGNORECASE,
)

NOISE_TITLE_WORDS = (
    "wikipedia",
    "quora",
    "salary",
    "fees structure",
    "how to become",
    "bare act",
    "pdf download",
    "job vacancy",
    "recruitment",
    "internship",
    "news",
)


def normalize_person_or_firm_name(name: str) -> str:
    """Clean extra punctuation and whitespace while preserving acronyms like LLP."""
    cleaned = clean_whitespace(name).strip("|-–—:,.;& ")
    # Remove trailing generic SEO suffixes
    cleaned = re.sub(
        r"\s*(?:best lawyer|top advocate|contact number|phone number|reviews|"
        r"map,\s*location,\s*directions.*).*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    if cleaned.lower() in {"associates", "llp", "chambers", "law firm", "legal", "advocates"}:
        return ""
    return cleaned


class DataCleaner:
    """Normalizes fields and removes irrelevant or empty records."""

    def clean_lead(self, lead: LeadRecord, target_location: str = "") -> LeadRecord | None:
        """Clean and normalize a single LeadRecord; return None if irrelevant."""
        if lead.source_website and is_non_lead_domain(lead.source_website):
            return None

        adv_name = normalize_person_or_firm_name(lead.advocate_name)
        firm_name = normalize_person_or_firm_name(lead.law_firm_name)

        # Move "Adv." / "Advocate" prefix out of advocate_name into designation if present
        adv_prefix = re.match(r"^(?:Sr\.?\s*)?(?:Adv\.\s*|Advocate\s+)(.+)$", adv_name, re.I)
        designation = clean_whitespace(lead.designation)
        if adv_prefix:
            if not designation:
                designation = "Senior Advocate" if adv_name.lower().startswith("sr") else "Advocate"
            adv_name = clean_whitespace(adv_prefix.group(1))

        # Strip non-person city/domain/mashup noise from advocate_name
        low_adv = adv_name.lower()
        if low_adv and (
            low_adv in CITY_TO_STATE
            or re.search(r"\b[a-z0-9\-]+\.(?:com|in|co\.in|org|net|law|legal)\b", low_adv)
            or any(
                low_adv in {f"{c}lawyer", f"{c}lawyers", f"{c}advocate", f"{c}advocates", f"{c}legal"}
                for c in CITY_TO_STATE
            )
        ):
            adv_name = ""

        # Reject noise/generic titles if there's no contact channel
        combined_title = f"{adv_name} {firm_name}".lower()
        if any(nw in combined_title for nw in NOISE_TITLE_WORDS):
            return None
        if not adv_name and not firm_name:
            return None
        if GENERIC_LISTICLE_RE.match(adv_name or firm_name) and not (lead.phone or lead.email):
            return None

        # Normalize location fields
        default_city, default_state, _ = parse_location(target_location)
        city = clean_whitespace(lead.city).title() or default_city
        state = clean_whitespace(lead.state).title() or default_state
        if city and not state:
            state = CITY_TO_STATE.get(city.lower(), "")

        address = clean_whitespace(lead.office_address)
        pin_code = clean_whitespace(lead.pin_code)
        if not pin_code and address:
            pins = extract_pin_codes(address)
            if pins:
                pin_code = pins[0]

        # Ensure at least one meaningful identifier + source exists
        website_url = normalize_url(lead.website_url)
        linkedin_url = normalize_url(lead.linkedin_url)
        facebook_url = normalize_url(lead.facebook_url)
        google_maps_url = normalize_url(lead.google_maps_url)
        source_website = normalize_url(lead.source_website)

        # Must have either a contact channel, physical address, or profile URL
        if not any(
            [
                lead.phone,
                lead.email,
                address,
                website_url,
                linkedin_url,
                facebook_url,
                google_maps_url,
            ]
        ):
            return None

        return lead.model_copy(
            update={
                "advocate_name": adv_name,
                "law_firm_name": firm_name,
                "designation": designation,
                "specialization": clean_whitespace(lead.specialization),
                "phone": clean_whitespace(lead.phone),
                "email": clean_whitespace(lead.email).lower(),
                "office_address": address,
                "city": city,
                "state": state,
                "pin_code": pin_code,
                "website_url": website_url,
                "linkedin_url": linkedin_url,
                "facebook_url": facebook_url,
                "google_maps_url": google_maps_url,
                "source_website": source_website,
                "source_name": clean_whitespace(lead.source_name),
                "years_experience": clean_whitespace(lead.years_experience),
                "bar_registration": clean_whitespace(lead.bar_registration),
                "profile_description": clean_whitespace(lead.profile_description),
            }
        )

    def clean_batch(
        self, leads: List[LeadRecord], target_location: str = ""
    ) -> List[LeadRecord]:
        cleaned: List[LeadRecord] = []
        for lead in leads:
            res = self.clean_lead(lead, target_location=target_location)
            if res is not None:
                cleaned.append(res)
        return cleaned