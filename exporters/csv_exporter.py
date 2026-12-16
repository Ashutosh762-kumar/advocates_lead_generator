"""CSV export formatter for advocate/lawyer leads."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

from database.models import LeadRecord
from utils.helpers import parse_location

EXPORT_COLUMNS: List[Tuple[str, str]] = [
    ("advocate_name", "Advocate / Lawyer Name"),
    ("law_firm_name", "Law Firm Name"),
    ("designation", "Professional Designation"),
    ("specialization", "Specialization"),
    ("phone", "Public Business Phone Number"),
    ("phone_status", "Phone Verification Status"),
    ("phone_verification_note", "Phone Verification Evidence"),
    ("email", "Professional Email Address"),
    ("email_status", "Email Verification Status"),
    ("email_verification_note", "Email Verification Evidence"),
    ("verification_status", "Overall Verification Status"),
    ("office_address", "Office Address"),
    ("city", "City"),
    ("state", "State"),
    ("pin_code", "PIN Code"),
    ("website_url", "Website URL"),
    ("linkedin_url", "LinkedIn Profile URL"),
    ("facebook_url", "Facebook Business Page URL"),
    ("google_maps_url", "Google Maps / Business Listing URL"),
    ("years_experience", "Years of Experience"),
    ("bar_registration", "Bar Registration / Enrollment"),
    ("profile_description", "Professional Profile Description"),
    ("source_name", "Discovery Source"),
    ("source_website", "Source Website URL"),
    ("collection_date", "Data Collection Date"),
]


def build_export_filename(location: str, ext: str = "csv", suffix: str = "") -> str:
    """Build clean filename like lawyer_leads_jaipur_2026-12-16.csv."""
    city, _, _ = parse_location(location)
    slug = re.sub(r"[^a-z0-9]+", "_", (city or location or "all").lower()).strip("_")
    today = date.today().isoformat()
    extra = f"_{suffix}" if suffix else ""
    return f"lawyer_leads_{slug}{extra}_{today}.{ext.lstrip('.')}"


def leads_to_dataframe(leads: List[LeadRecord]) -> pd.DataFrame:
    """Convert LeadRecord list to a clean, export-ready DataFrame."""
    rows = []
    for lead in leads:
        data = lead.model_dump()
        rows.append({label: data.get(attr, "") for attr, label in EXPORT_COLUMNS})
    if not rows:
        return pd.DataFrame(columns=[label for _, label in EXPORT_COLUMNS])
    return pd.DataFrame(rows)


def export_leads_to_csv_bytes(leads: List[LeadRecord]) -> bytes:
    """Serialize leads to UTF-8-SIG CSV bytes suitable for Excel & Streamlit downloads."""
    df = leads_to_dataframe(leads)
    return df.to_csv(index=False).encode("utf-8-sig")


def export_leads_to_csv_file(leads: List[LeadRecord], output_path: Path) -> Path:
    """Write leads to a CSV file on disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(export_leads_to_csv_bytes(leads))
    return output_path