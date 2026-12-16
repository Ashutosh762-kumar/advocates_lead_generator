"""Multi-signal deduplication and cross-source record merging.

IMPORTANT: Never merges two records based on advocate/firm name alone.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Dict, List, Set, Tuple

from database.models import LeadRecord
from utils.helpers import (
    clean_whitespace,
    extract_domain,
    is_shared_platform,
    normalize_url,
)


def _norm_token(text: str) -> str:
    return re.sub(r"[^a-z0-9\s]", "", (text or "").lower()).strip()


def _similarity(a: str, b: str) -> float:
    na, nb = _norm_token(a), _norm_token(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def _merge_csv_strings(existing: str, incoming: str) -> str:
    parts = [p.strip() for p in existing.split(",") if p.strip()] if existing else []
    for p in (incoming or "").split(","):
        p_clean = p.strip()
        if p_clean and p_clean not in parts:
            parts.append(p_clean)
    return ", ".join(parts)


def _pick_better(a: str, b: str) -> str:
    ca, cb = clean_whitespace(a), clean_whitespace(b)
    if not ca:
        return cb
    if not cb:
        return ca
    return cb if len(cb) > len(ca) else ca


def _should_merge(a: LeadRecord, b: LeadRecord) -> bool:
    """Return True only when corroborated by non-name signals or name + secondary signal."""
    # Signal 1: Exact normalized phone match
    if a.phone and b.phone and a.phone == b.phone:
        return True

    # Signal 2: Exact normalized email match
    if a.email and b.email and a.email.lower() == b.email.lower():
        return True

    # Signal 3: Matching private law firm website domain
    if a.website_url and b.website_url:
        if not is_shared_platform(a.website_url) and not is_shared_platform(b.website_url):
            dom_a = extract_domain(a.website_url)
            dom_b = extract_domain(b.website_url)
            if dom_a and dom_a == dom_b:
                return True

    # Signal 4: Matching exact social/Maps profile URLs
    for field in ("linkedin_url", "facebook_url", "google_maps_url"):
        ua = normalize_url(getattr(a, field))
        ub = normalize_url(getattr(b, field))
        if ua and ub and ua.lower() == ub.lower():
            return True

    # Signal 5: High name similarity PLUS at least one secondary corroborating signal
    name_a = a.advocate_name or a.law_firm_name
    name_b = b.advocate_name or b.law_firm_name
    if _similarity(name_a, name_b) >= 0.88:
        # Secondary 5a: Office address similarity
        if a.office_address and b.office_address:
            if _similarity(a.office_address, b.office_address) >= 0.72:
                return True
        # Secondary 5b: Same PIN code + same city
        if a.pin_code and b.pin_code and a.pin_code == b.pin_code:
            if not a.city or not b.city or a.city.lower() == b.city.lower():
                return True
        # Secondary 5c: Same distinct law firm name + same city (when advocate names match)
        if (
            a.advocate_name
            and b.advocate_name
            and a.law_firm_name
            and b.law_firm_name
            and _similarity(a.law_firm_name, b.law_firm_name) >= 0.85
            and (not a.city or not b.city or a.city.lower() == b.city.lower())
        ):
            return True

        # Secondary 5d: Distinct law firm entities (no conflicting advocate names) in same city
        if (
            a.law_firm_name
            and b.law_firm_name
            and not (a.advocate_name and b.advocate_name and _similarity(a.advocate_name, b.advocate_name) < 0.8)
            and len(_norm_token(a.law_firm_name)) >= 8
            and _similarity(a.law_firm_name, b.law_firm_name) >= 0.92
            and a.city
            and b.city
            and a.city.lower() == b.city.lower()
        ):
            return True

    return False


def _merge_records(primary: LeadRecord, incoming: LeadRecord) -> LeadRecord:
    """Merge incoming record into primary, preserving strongest evidence."""
    # If same phone was observed across distinct source websites, mark phone corroborated
    corroborated = primary.phone_corroborated or incoming.phone_corroborated
    if (
        primary.phone
        and incoming.phone
        and primary.phone == incoming.phone
        and extract_domain(primary.source_website) != extract_domain(incoming.source_website)
    ):
        corroborated = True

    return primary.model_copy(
        update={
            "advocate_name": _pick_better(primary.advocate_name, incoming.advocate_name),
            "law_firm_name": _pick_better(primary.law_firm_name, incoming.law_firm_name),
            "designation": _pick_better(primary.designation, incoming.designation),
            "specialization": _merge_csv_strings(
                primary.specialization, incoming.specialization
            ),
            "phone": primary.phone or incoming.phone,
            "email": primary.email or incoming.email,
            "office_address": _pick_better(primary.office_address, incoming.office_address),
            "city": primary.city or incoming.city,
            "state": primary.state or incoming.state,
            "pin_code": primary.pin_code or incoming.pin_code,
            "website_url": primary.website_url or incoming.website_url,
            "linkedin_url": primary.linkedin_url or incoming.linkedin_url,
            "facebook_url": primary.facebook_url or incoming.facebook_url,
            "google_maps_url": primary.google_maps_url or incoming.google_maps_url,
            "source_website": _merge_csv_strings(
                primary.source_website, incoming.source_website
            ),
            "source_name": _merge_csv_strings(primary.source_name, incoming.source_name),
            "years_experience": primary.years_experience or incoming.years_experience,
            "bar_registration": primary.bar_registration or incoming.bar_registration,
            "profile_description": _pick_better(
                primary.profile_description, incoming.profile_description
            ),
            "phone_corroborated": corroborated,
        }
    )


class LeadDeduplicator:
    """Deduplicates and merges LeadRecord collections using multi-signal matching."""

    def deduplicate(self, leads: List[LeadRecord]) -> Tuple[List[LeadRecord], int]:
        """Return (unique_merged_leads, duplicates_removed_count)."""
        merged: List[LeadRecord] = []
        duplicates_removed = 0

        for candidate in leads:
            matched_idx = None
            for idx, existing in enumerate(merged):
                if _should_merge(existing, candidate):
                    matched_idx = idx
                    break

            if matched_idx is not None:
                merged[matched_idx] = _merge_records(merged[matched_idx], candidate)
                duplicates_removed += 1
            else:
                merged.append(candidate)

        return merged, duplicates_removed