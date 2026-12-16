"""Pydantic data models for advocate/lawyer leads, sessions, and scraper results."""

from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class VerificationStatus(str, Enum):
    VERIFIED = "Verified"
    PARTIALLY_VERIFIED = "Partially Verified"
    UNVERIFIED = "Unverified"


class LeadRecord(BaseModel):
    """Structured advocate/lawyer/law firm lead record."""

    id: Optional[int] = None
    session_id: str = ""

    # Core extracted fields (Section 3)
    advocate_name: str = ""
    law_firm_name: str = ""
    designation: str = ""
    specialization: str = ""
    phone: str = ""
    email: str = ""
    office_address: str = ""
    city: str = ""
    state: str = ""
    pin_code: str = ""
    website_url: str = ""
    linkedin_url: str = ""
    facebook_url: str = ""
    google_maps_url: str = ""
    source_website: str = ""
    source_name: str = ""
    collection_date: str = Field(default_factory=lambda: date.today().isoformat())

    # Additional optional public fields
    years_experience: str = ""
    bar_registration: str = ""
    profile_description: str = ""

    # Verification & corroboration evidence
    email_status: str = VerificationStatus.UNVERIFIED.value
    email_verification_note: str = ""
    phone_status: str = VerificationStatus.UNVERIFIED.value
    phone_verification_note: str = ""
    verification_status: str = VerificationStatus.UNVERIFIED.value
    phone_corroborated: bool = False

    # Compliance & auditing
    is_excluded: bool = False
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    updated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def display_name(self) -> str:
        """Best human-readable identifier for this lead."""
        return self.advocate_name or self.law_firm_name or "Unnamed Legal Practice"

    def has_contact(self) -> bool:
        return bool(self.phone or self.email or self.website_url)


class ScrapeSession(BaseModel):
    """Metadata and counters for a scraping run."""

    session_id: str
    location: str
    city: str = ""
    state: str = ""
    specialization: str = "All / General Practice"
    requested_leads: int = 25
    status: str = "running"
    started_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    completed_at: str = ""
    profiles_discovered: int = 0
    records_collected: int = 0
    duplicates_removed: int = 0
    valid_leads: int = 0
    source_summary: Dict[str, dict] = Field(default_factory=dict)
    notes: str = ""


class SourceResult(BaseModel):
    """Return payload from an individual scraper module."""

    source_name: str
    success: bool = True
    leads: List[LeadRecord] = Field(default_factory=list)
    discovered_urls: List[str] = Field(default_factory=list)
    discovered_count: int = 0
    error_message: str = ""
    skipped_reason: str = ""