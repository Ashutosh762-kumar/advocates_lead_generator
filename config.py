"""Application configuration and runtime settings (100% API-key-free)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"

# Load optional .env overrides (no API keys required)
load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR.parent / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings."""

    base_dir: Path = BASE_DIR
    data_dir: Path = DATA_DIR
    log_dir: Path = LOG_DIR
    db_path: Path = field(
        default_factory=lambda: Path(os.getenv("DB_PATH") or (DATA_DIR / "leads.db"))
    )

    # HTTP & crawling policies
    request_timeout: int = field(default_factory=lambda: _env_int("REQUEST_TIMEOUT", 12))
    rate_limit_seconds: float = field(
        default_factory=lambda: _env_float("RATE_LIMIT_SECONDS", 1.2)
    )
    max_retries: int = 2
    max_pages_per_domain: int = 3
    max_websites_to_crawl: int = 45
    user_agent: str = (
        "AdvocateLeadResearchBot/1.0 (+https://example.org/b2b-legal-directory-research; "
        "respects robots.txt)"
    )

    # Validation
    enable_mx_check: bool = field(
        default_factory=lambda: _env_bool("ENABLE_MX_CHECK", True)
    )
    mx_timeout_seconds: float = field(
        default_factory=lambda: _env_float("MX_TIMEOUT_SECONDS", 3.0)
    )
    default_country_code: str = "IN"

    # Logging
    log_level: str = field(
        default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").strip().upper()
    )


SPECIALIZATIONS: List[str] = [
    "All / General Practice",
    "Criminal Lawyer",
    "Civil Lawyer",
    "Corporate Lawyer",
    "Family & Divorce Lawyer",
    "Property & Real Estate Lawyer",
    "Tax & GST Lawyer",
    "Intellectual Property (IP) Lawyer",
    "Labour & Employment Lawyer",
    "Consumer Protection Lawyer",
    "Cyber Crime Lawyer",
    "Banking & Finance Lawyer",
    "Constitutional & Writ Lawyer",
    "Arbitration & Dispute Resolution",
]


def get_settings() -> Settings:
    """Return a freshly loaded Settings instance and ensure local folders exist."""
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    return settings


def get_source_status() -> List[Dict[str, str]]:
    """Return metadata for every supported API-free data source."""
    return [
        {
            "key": "duckduckgo",
            "name": "DuckDuckGo Search",
            "type": "Free Web Search",
            "notes": "Searches the web via ddgs without any API key to discover firm contact pages and directories.",
        },
        {
            "key": "linkedin",
            "name": "LinkedIn Public Discovery (No API)",
            "type": "Professional Social",
            "notes": "Discovers public LinkedIn advocate and law firm profiles via free web search indices.",
        },
        {
            "key": "facebook",
            "name": "Facebook Public Discovery (No API)",
            "type": "Business Social",
            "notes": "Discovers public Facebook advocate and law firm pages via free web search indices.",
        },
        {
            "key": "directory_scraper",
            "name": "Public Directories & OpenStreetMap",
            "type": "Directory / POI",
            "notes": (
                "Queries OpenStreetMap Overpass (office=lawyer) and publicly accessible "
                "legal directories respecting robots.txt."
            ),
        },
        {
            "key": "website_scraper",
            "name": "Website Scraper",
            "type": "Website Enrichment",
            "notes": "Extracts emails, phones, and addresses from public firm contact/about pages while obeying robots.txt.",
        },
    ]