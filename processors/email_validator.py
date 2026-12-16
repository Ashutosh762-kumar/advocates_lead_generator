"""Email syntax validation and optional live DNS MX verification."""

from __future__ import annotations

import threading
from typing import Dict, Optional, Tuple

import dns.exception
import dns.resolver
from email_validator import EmailNotValidError, validate_email

from config import Settings, get_settings
from database.models import LeadRecord, VerificationStatus
from utils.helpers import DUMMY_EMAIL_DOMAINS


class EmailValidator:
    """Validates email syntax and optionally checks domain MX records."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._mx_cache: Dict[str, Tuple[str, str]] = {}
        self._lock = threading.Lock()

    def validate(self, raw_email: str) -> Tuple[str, str, str]:
        """Return (normalized_email, verification_status, verification_note).

        Never marks an email as Verified based on syntax alone.
        """
        raw = (raw_email or "").strip().lower()
        if not raw:
            return "", VerificationStatus.UNVERIFIED.value, "No email address present"

        try:
            info = validate_email(raw, check_deliverability=False)
            norm = info.normalized.lower()
            domain = info.domain.lower()
        except EmailNotValidError as exc:
            return "", VerificationStatus.UNVERIFIED.value, f"Invalid syntax: {exc}"

        if domain in DUMMY_EMAIL_DOMAINS:
            return "", VerificationStatus.UNVERIFIED.value, "Placeholder/non-contact domain"

        if not self.settings.enable_mx_check:
            return (
                norm,
                VerificationStatus.PARTIALLY_VERIFIED.value,
                "Syntax valid; DNS MX check disabled (deliverability not tested)",
            )

        status, note = self._check_domain_mx(domain)
        return norm, status, note

    def _check_domain_mx(self, domain: str) -> Tuple[str, str]:
        with self._lock:
            cached = self._mx_cache.get(domain)
        if cached is not None:
            return cached

        resolver = dns.resolver.Resolver()
        resolver.timeout = self.settings.mx_timeout_seconds
        resolver.lifetime = self.settings.mx_timeout_seconds

        result: Tuple[str, str]
        try:
            answers = resolver.resolve(domain, "MX")
            mx_hosts = sorted(
                str(r.exchange).rstrip(".") for r in answers if getattr(r, "exchange", None)
            )
            if mx_hosts:
                result = (
                    VerificationStatus.VERIFIED.value,
                    f"Syntax valid; MX verified ({mx_hosts[0]}); SMTP mailbox not probed",
                )
            else:
                result = (
                    VerificationStatus.UNVERIFIED.value,
                    "Syntax valid, but domain returned empty MX records",
                )
        except dns.resolver.NXDOMAIN:
            result = (
                VerificationStatus.UNVERIFIED.value,
                f"Domain {domain} does not exist (NXDOMAIN)",
            )
        except dns.resolver.NoAnswer:
            # Check if A record exists (some small servers rely on implicit MX via A)
            try:
                resolver.resolve(domain, "A")
                result = (
                    VerificationStatus.PARTIALLY_VERIFIED.value,
                    "Syntax valid; domain resolves (A record) but has no explicit MX record",
                )
            except Exception:
                result = (
                    VerificationStatus.UNVERIFIED.value,
                    f"No MX or A record found for {domain}",
                )
        except (dns.exception.Timeout, dns.resolver.NoNameservers, Exception) as exc:
            result = (
                VerificationStatus.PARTIALLY_VERIFIED.value,
                f"Syntax valid; MX check inconclusive ({type(exc).__name__})",
            )

        with self._lock:
            self._mx_cache[domain] = result
        return result

    def apply(self, lead: LeadRecord) -> LeadRecord:
        norm, status, note = self.validate(lead.email)
        return lead.model_copy(
            update={
                "email": norm,
                "email_status": status,
                "email_verification_note": note,
            }
        )


def compute_overall_verification_status(lead: LeadRecord) -> str:
    """Compute overall lead verification status strictly from verifiable evidence."""
    v = VerificationStatus.VERIFIED.value
    p = VerificationStatus.PARTIALLY_VERIFIED.value
    u = VerificationStatus.UNVERIFIED.value

    has_identity = bool(lead.advocate_name or lead.law_firm_name)
    has_source = bool(lead.source_website)

    if not has_identity or not has_source:
        return u

    if lead.email_status == v or lead.phone_status == v:
        return v
    if lead.email_status == p or lead.phone_status == p:
        return p
    return u