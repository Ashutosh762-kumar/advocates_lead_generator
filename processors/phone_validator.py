"""Indian phone number normalization and evidence-based verification."""

from __future__ import annotations

import re
from typing import Tuple

import phonenumbers
from phonenumbers import PhoneNumberType

from database.models import LeadRecord, VerificationStatus


class PhoneValidator:
    """Validates and normalizes Indian mobile & landline phone numbers."""

    def __init__(self, default_region: str = "IN") -> None:
        self.default_region = default_region

    def validate(
        self,
        raw_phone: str,
        corroborated: bool = False,
    ) -> Tuple[str, str, str]:
        """Return (normalized_e164, verification_status, verification_note)."""
        raw = (raw_phone or "").strip()
        if not raw:
            return "", VerificationStatus.UNVERIFIED.value, "No phone number present"

        # Strip common noise characters while keeping '+'
        cleaned = re.sub(r"[^\d+]", "", raw)
        if not cleaned:
            return "", VerificationStatus.UNVERIFIED.value, "Malformed phone characters"

        try:
            parsed = phonenumbers.parse(raw, self.default_region)
        except phonenumbers.NumberParseException as exc:
            return "", VerificationStatus.UNVERIFIED.value, f"Parse error: {exc}"

        if not phonenumbers.is_valid_number_for_region(parsed, self.default_region):
            if phonenumbers.is_possible_number(parsed):
                e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
                return (
                    e164,
                    VerificationStatus.UNVERIFIED.value,
                    "Possible length but failed Indian numbering-plan check",
                )
            return "", VerificationStatus.UNVERIFIED.value, "Invalid Indian phone format"

        e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
        num_type = phonenumbers.number_type(parsed)
        if num_type in (PhoneNumberType.MOBILE, PhoneNumberType.FIXED_LINE_OR_MOBILE):
            kind = "Indian Mobile"
        elif num_type == PhoneNumberType.FIXED_LINE:
            kind = "Indian Landline"
        elif num_type == PhoneNumberType.TOLL_FREE:
            kind = "Toll-Free"
        else:
            kind = "Indian Number"

        if corroborated:
            return (
                e164,
                VerificationStatus.VERIFIED.value,
                f"Valid {kind} (+91) corroborated by structured/authoritative source",
            )
        return (
            e164,
            VerificationStatus.PARTIALLY_VERIFIED.value,
            f"Valid {kind} (+91) format; extracted from text without secondary corroboration",
        )

    def apply(self, lead: LeadRecord) -> LeadRecord:
        norm, status, note = self.validate(lead.phone, corroborated=lead.phone_corroborated)
        return lead.model_copy(
            update={
                "phone": norm,
                "phone_status": status,
                "phone_verification_note": note,
            }
        )