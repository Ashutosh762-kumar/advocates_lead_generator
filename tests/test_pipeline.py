"""Unit and integration tests for the Lawyer Lead Generation System."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import openpyxl
from bs4 import BeautifulSoup

from config import Settings
from database.db import DatabaseManager
from database.models import LeadRecord, ScrapeSession, VerificationStatus
from exporters.csv_exporter import build_export_filename, export_leads_to_csv_bytes
from exporters.excel_exporter import export_leads_to_excel_bytes
from processors.cleaner import DataCleaner
from processors.deduplicator import LeadDeduplicator
from processors.email_validator import EmailValidator, compute_overall_verification_status
from processors.phone_validator import PhoneValidator
from scrapers.facebook_source import FacebookSourceScraper
from scrapers.linkedin_source import LinkedInSourceScraper
from scrapers.website_scraper import WebsiteScraper
from utils.helpers import extract_emails_from_text


def test_data_cleaner_normalizes_and_filters() -> None:
    cleaner = DataCleaner()
    raw = LeadRecord(
        advocate_name="Adv. Rajesh Kumar Sharma",
        phone="09829012345",
        office_address="C-Scheme, Jaipur 302001",
        source_website="https://sharmalegal.in/",
        source_name="DuckDuckGo Search",
    )
    cleaned = cleaner.clean_lead(raw, target_location="Jaipur, Rajasthan, India")
    assert cleaned is not None
    assert cleaned.advocate_name == "Rajesh Kumar Sharma"
    assert cleaned.designation == "Advocate"
    assert cleaned.city == "Jaipur"
    assert cleaned.state == "Rajasthan"
    assert cleaned.pin_code == "302001"

    noise = LeadRecord(
        advocate_name="10 Best Lawyers in Jaipur",
        source_website="https://en.wikipedia.org/wiki/Lawyer",
        source_name="DuckDuckGo Search",
    )
    assert cleaner.clean_lead(noise, target_location="Jaipur, Rajasthan") is None


def test_phone_validator_corroboration_and_indian_formats() -> None:
    pv = PhoneValidator("IN")
    norm, status, _ = pv.validate("9829012345", corroborated=False)
    assert norm == "+919829012345"
    assert status == VerificationStatus.PARTIALLY_VERIFIED.value

    norm_v, status_v, _ = pv.validate("0141-2345678", corroborated=True)
    assert norm_v == "+911412345678"
    assert status_v == VerificationStatus.VERIFIED.value

    norm_bad, status_bad, _ = pv.validate("12345", corroborated=True)
    assert norm_bad == ""
    assert status_bad == VerificationStatus.UNVERIFIED.value


def test_email_validator_never_claims_verified_without_mx() -> None:
    settings_no_mx = Settings(enable_mx_check=False)
    ev = EmailValidator(settings_no_mx)

    norm, status, note = ev.validate("Contact@SharmaLegal.IN")
    assert norm == "contact@sharmalegal.in"
    assert status == VerificationStatus.PARTIALLY_VERIFIED.value
    assert "not tested" in note.lower()

    bad_norm, bad_status, _ = ev.validate("not-an-email")
    assert bad_norm == ""
    assert bad_status == VerificationStatus.UNVERIFIED.value

    dummy_norm, dummy_status, _ = ev.validate("info@example.com")
    assert dummy_norm == ""
    assert dummy_status == VerificationStatus.UNVERIFIED.value


def test_deduplicator_never_merges_on_name_alone() -> None:
    dedup = LeadDeduplicator()
    lead_a = LeadRecord(
        advocate_name="Amit Sharma",
        city="Jaipur",
        phone="+919829000001",
        office_address="MI Road, Jaipur",
        source_website="https://a.example.in",
    )
    lead_b = LeadRecord(
        advocate_name="Amit Sharma",
        city="Jaipur",
        phone="+919829000002",
        office_address="Vaishali Nagar, Jaipur",
        source_website="https://b.example.in",
    )
    # Different phones, different addresses, same name -> MUST NOT merge
    merged, removed = dedup.deduplicate([lead_a, lead_b])
    assert len(merged) == 2
    assert removed == 0

    # Same email across two sources -> MUST merge and preserve both sources
    lead_c = LeadRecord(
        advocate_name="Amit Sharma",
        email="amit@sharmachambers.in",
        website_url="https://sharmachambers.in",
        source_website="https://sharmachambers.in",
        source_name="Website Scraper",
    )
    lead_d = LeadRecord(
        advocate_name="Adv. Amit Sharma",
        email="amit@sharmachambers.in",
        phone="+919829000003",
        source_website="https://directory.example.in/amit",
        source_name="DuckDuckGo Search",
    )
    merged2, removed2 = dedup.deduplicate([lead_c, lead_d])
    assert len(merged2) == 1
    assert removed2 == 1
    assert merged2[0].phone == "+919829000003"
    assert "sharmachambers.in" in merged2[0].source_website
    assert "directory.example.in" in merged2[0].source_website


def test_database_incremental_sync_and_suppression(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test_leads.db")
    sess = ScrapeSession(
        session_id="sess_test_1",
        location="Jaipur, Rajasthan, India",
        city="Jaipur",
        state="Rajasthan",
        requested_leads=10,
    )
    db.create_session(sess)

    lead = LeadRecord(
        advocate_name="Meera Rathore",
        law_firm_name="Rathore Legal Associates",
        phone="+919829111222",
        email="meera@rathorelegal.in",
        city="Jaipur",
        state="Rajasthan",
        source_website="https://rathorelegal.in",
        source_name="Website Scraper",
        phone_status=VerificationStatus.VERIFIED.value,
        verification_status=VerificationStatus.VERIFIED.value,
    )
    saved = db.sync_session_leads("sess_test_1", [lead])
    assert len(saved) == 1
    assert saved[0].id is not None

    loaded = db.get_leads("sess_test_1")
    assert len(loaded) == 1
    assert loaded[0].advocate_name == "Meera Rathore"

    # Opt-out exclusion adds to suppression list
    db.exclude_lead(saved[0].id, add_to_suppression=True)
    assert db.get_leads("sess_test_1") == []
    assert db.is_suppressed(lead) is True


def test_csv_and_excel_exporters() -> None:
    lead = LeadRecord(
        advocate_name="Vikram Singh",
        law_firm_name="Singh & Partners",
        designation="Advocate",
        specialization="Criminal Lawyer",
        phone="+919829333444",
        phone_status=VerificationStatus.VERIFIED.value,
        email="office@singhpartners.in",
        email_status=VerificationStatus.PARTIALLY_VERIFIED.value,
        verification_status=VerificationStatus.VERIFIED.value,
        office_address="24, Civil Lines, Jaipur",
        city="Jaipur",
        state="Rajasthan",
        pin_code="302006",
        website_url="https://singhpartners.in",
        source_website="https://singhpartners.in",
        source_name="Website Scraper",
    )
    fname = build_export_filename("Jaipur, Rajasthan, India", "csv")
    assert fname.startswith("lawyer_leads_jaipur_")
    assert fname.endswith(".csv")

    csv_bytes = export_leads_to_csv_bytes([lead])
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "Vikram Singh" in csv_text
    assert "+919829333444" in csv_text

    xlsx_bytes = export_leads_to_excel_bytes([lead])
    wb = openpyxl.load_workbook(BytesIO(xlsx_bytes))
    assert "Lawyer Leads" in wb.sheetnames
    assert "Summary" in wb.sheetnames
    ws = wb["Lawyer Leads"]
    assert ws.cell(row=2, column=1).value == "Vikram Singh"


def test_website_scraper_html_and_jsonld_extraction() -> None:
    html = """
    <html>
      <head>
        <title>Verma &amp; Associates - Criminal &amp; Civil Advocates in Jaipur</title>
        <meta name="description" content="Trusted criminal and civil litigation law firm in Jaipur with 14 years of experience." />
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "LegalService",
          "name": "Verma & Associates",
          "telephone": "+91 98290 55667",
          "email": "chambers@vermalawjaipur.in",
          "address": {
            "@type": "PostalAddress",
            "streetAddress": "12, Tonk Road",
            "addressLocality": "Jaipur",
            "addressRegion": "Rajasthan",
            "postalCode": "302015"
          }
        }
        </script>
      </head>
      <body>
        <h1>Verma &amp; Associates</h1>
        <p>Bar Council Registration No: R/1234/2011. 14 years of experience in High Court.</p>
        <a href="tel:+919829055667">Call</a>
        <a href="mailto:chambers@vermalawjaipur.in">Email</a>
        <a href="https://www.linkedin.com/company/verma-associates-jaipur">LinkedIn</a>
      </body>
    </html>
    """
    ws = WebsiteScraper()
    soup = BeautifulSoup(html, "lxml")
    lead = ws._extract_lead_from_pages(
        pages_html=[("https://vermalawjaipur.in/", soup)],
        primary_url="https://vermalawjaipur.in",
        location="Jaipur, Rajasthan, India",
        requested_specialization="Criminal Lawyer",
    )
    assert lead is not None
    assert lead.law_firm_name == "Verma & Associates"
    assert lead.phone == "+919829055667"
    assert lead.phone_corroborated is True
    assert lead.email == "chambers@vermalawjaipur.in"
    assert lead.pin_code == "302015"
    assert lead.bar_registration == "R/1234/2011"
    assert lead.years_experience == "14 years"
    assert "linkedin.com/company/verma-associates-jaipur" in lead.linkedin_url

    overall = compute_overall_verification_status(
        lead.model_copy(update={"phone_status": VerificationStatus.VERIFIED.value})
    )
    assert overall == VerificationStatus.VERIFIED.value


def test_email_only_and_social_no_api_sources() -> None:
    # Obfuscated email extraction + email-only lead preservation
    emails = extract_emails_from_text("Reach us at chambers [at] jaipurlaw [dot] in for consult")
    assert emails == ["chambers@jaipurlaw.in"]

    cleaner = DataCleaner()
    email_only = LeadRecord(
        advocate_name="Ramesh Verma",
        email="chambers@jaipurlaw.in",
        city="Jaipur",
        source_website="https://jaipurlaw.in",
        source_name="Website Scraper",
    )
    cleaned = cleaner.clean_lead(email_only, target_location="Jaipur, Rajasthan")
    assert cleaned is not None
    assert cleaned.email == "chambers@jaipurlaw.in"
    assert cleaned.phone == ""

    li = LinkedInSourceScraper()
    fb = FacebookSourceScraper()
    assert any("linkedin.com/in" in q for q in li.build_queries("Jaipur, Rajasthan", "Criminal Lawyer"))
    assert any("facebook" in q for q in fb.build_queries("Jaipur, Rajasthan", "Criminal Lawyer"))


def test_config_source_names_match_engine() -> None:
    from config import get_source_status
    from scrapers.engine import LeadGenerationEngine

    engine = LeadGenerationEngine()
    engine_names = (
        {s.name for s in engine.search_scrapers}
        | {engine.directory_scraper.name, engine.website_scraper.name}
    )
    config_names = {item["name"] for item in get_source_status()}
    assert config_names == engine_names