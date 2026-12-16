"""Streamlit Dashboard for the AI-Powered Advocate & Lawyer Lead Generation System."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import pandas as pd
import streamlit as st

from config import SPECIALIZATIONS, get_settings, get_source_status
from database.db import DatabaseManager
from database.models import LeadRecord
from exporters.csv_exporter import build_export_filename, export_leads_to_csv_bytes
from exporters.excel_exporter import export_leads_to_excel_bytes
from scrapers.engine import (
    TARGET_FOCUS_ALL,
    TARGET_FOCUS_INDIVIDUAL_ONLY,
    TARGET_FOCUS_MOSTLY_INDIVIDUAL,
    LeadGenerationEngine,
    PipelineProgress,
)

st.set_page_config(
    page_title="Advocate & Lawyer Lead Generator",
    page_icon="⚖️",
    layout="wide",
    initial_sidebar_state="expanded",
)


@st.cache_resource
def get_db() -> DatabaseManager:
    settings = get_settings()
    return DatabaseManager(settings.db_path)


def _leads_to_display_df(leads: list[LeadRecord]) -> pd.DataFrame:
    rows = []
    for l in leads:
        rows.append(
            {
                "ID": l.id,
                "Advocate Name": l.advocate_name or "—",
                "Law Firm": l.law_firm_name or "—",
                "Designation": l.designation or "—",
                "Specialization": l.specialization or "—",
                "Phone": l.phone,
                "Phone Status": l.phone_status,
                "Email": l.email,
                "Email Status": l.email_status,
                "Verification": l.verification_status,
                "Office Address": l.office_address,
                "City": l.city,
                "State": l.state,
                "PIN Code": l.pin_code,
                "Website": l.website_url,
                "LinkedIn": l.linkedin_url,
                "Facebook": l.facebook_url,
                "Google Maps": l.google_maps_url,
                "Experience": l.years_experience,
                "Bar Reg.": l.bar_registration,
                "Source": l.source_name,
                "Source URL": l.source_website,
                "Collected": l.collection_date,
            }
        )
    return pd.DataFrame(rows)


def main() -> None:
    settings = get_settings()
    db = get_db()
    source_statuses = get_source_status()

    st.title("⚖️ AI-Powered Advocate & Lawyer Lead Generation System")
    st.caption(
        "100% API-key-free public B2B discovery, multi-signal deduplication, evidence-based "
        "contact verification, and DPDP-compliant lead management."
    )

    # ------------------------------------------------------------------
    # Sidebar: Previous Sessions
    # ------------------------------------------------------------------
    with st.sidebar:
        st.header("Previous Sessions")
        sessions = db.get_sessions(limit=30)
        session_options = {"ALL": "All Saved Leads (All Sessions)"}
        for s in sessions:
            label = f"{s.location} | {s.valid_leads} leads | {s.started_at[:16]}"
            session_options[s.session_id] = label

        default_sess_key = st.session_state.get("selected_session_id", "ALL")
        if default_sess_key not in session_options:
            default_sess_key = "ALL"

        selected_session_id = st.selectbox(
            "View Session",
            options=list(session_options.keys()),
            index=list(session_options.keys()).index(default_sess_key),
            format_func=lambda k: session_options[k],
        )
        st.session_state["selected_session_id"] = selected_session_id

        if selected_session_id != "ALL":
            if st.button("Delete Selected Session", type="secondary", width="stretch"):
                db.delete_session(selected_session_id)
                st.session_state["selected_session_id"] = "ALL"
                st.rerun()

    # ------------------------------------------------------------------
    # Tabs: Lead Generator | Suppression / Opt-Out List
    # ------------------------------------------------------------------
    tab_main, tab_compliance = st.tabs(
        ["🔍 Lead Discovery & Dashboard", "🛡️ Opt-Out & Suppression List (DPDP)"]
    )

    with tab_main:
        # --------------------------------------------------------------
        # Input Section
        # --------------------------------------------------------------
        with st.container(border=True):
            st.subheader("1. Search Configuration")
            col1, col2, col3 = st.columns([2.2, 1.0, 1.8])
            with col1:
                location_input = st.text_input(
                    "Location / Area",
                    value="",
                    placeholder="Enter city, area, or state (e.g., Delhi, India or Vaishali Nagar, Jaipur)",
                )
            with col2:
                num_leads = st.number_input(
                    "Number of Leads",
                    min_value=1,
                    max_value=500,
                    value=25,
                    step=5,
                )
            with col3:
                specialization = st.selectbox(
                    "Lawyer Specialization (Optional)",
                    options=SPECIALIZATIONS,
                    index=0,
                )

            all_source_names = [s["name"] for s in source_statuses]
            st.caption(
                f"Active API-Free Sources ({len(all_source_names)}): "
                + ", ".join(all_source_names)
            )
            with st.expander("Advanced Source & Target Selection", expanded=False):
                target_focus = st.selectbox(
                    "Target Profile Type",
                    options=[
                        TARGET_FOCUS_INDIVIDUAL_ONLY,
                        TARGET_FOCUS_MOSTLY_INDIVIDUAL,
                        TARGET_FOCUS_ALL,
                    ],
                    index=0,
                    help="By default, focuses exclusively on individual advocates and lawyers (excluding law-firm-only listings).",
                )
                selected_sources = st.multiselect(
                    "Enabled Sources (all run without API keys)",
                    options=all_source_names,
                    default=all_source_names,
                )

            start_clicked = st.button(
                "🚀 Start Scraping",
                type="primary",
                width="content",
            )

        # --------------------------------------------------------------
        # Scraping Execution & Live Progress
        # --------------------------------------------------------------
        if start_clicked:
            if not location_input.strip():
                st.error("Please enter a valid Location / Area.")
            elif not selected_sources:
                st.error("Please select at least one data source.")
            else:
                st.subheader("2. Live Scraping Progress")
                progress_bar = st.progress(0.0, text="Initializing scraping engine...")
                m_col1, m_col2, m_col3, m_col4, m_col5 = st.columns(5)
                ph_source = m_col1.empty()
                ph_disc = m_col2.empty()
                ph_coll = m_col3.empty()
                ph_dups = m_col4.empty()
                ph_valid = m_col5.empty()
                status_box = st.empty()

                def on_progress(p: PipelineProgress) -> None:
                    progress_bar.progress(
                        max(0.0, min(1.0, p.progress_fraction)),
                        text=p.message,
                    )
                    ph_source.metric("Current Source", p.current_source)
                    ph_disc.metric("Profiles Discovered", p.profiles_discovered)
                    ph_coll.metric("Records Collected", p.records_collected)
                    ph_dups.metric("Duplicates Removed", p.duplicates_removed)
                    ph_valid.metric("Valid Unique Leads", p.valid_leads)
                    status_box.info(p.message)

                engine = LeadGenerationEngine(db=db, settings=settings)
                session = engine.run(
                    location=location_input.strip(),
                    requested_leads=int(num_leads),
                    specialization=specialization,
                    enabled_sources=selected_sources,
                    progress_callback=on_progress,
                    target_focus=target_focus,
                )
                st.session_state["selected_session_id"] = session.session_id
                if session.valid_leads < session.requested_leads:
                    st.warning(
                        f"Completed: collected {session.valid_leads} unique public leads "
                        f"(fewer than the {session.requested_leads} requested were available "
                        f"from enabled permitted sources; no synthetic records generated)."
                    )
                else:
                    st.success(
                        f"Completed! Saved {session.valid_leads} unique valid leads "
                        f"(session `{session.session_id}`)."
                    )

        # --------------------------------------------------------------
        # Results Dashboard
        # --------------------------------------------------------------
        active_sess_id = st.session_state.get("selected_session_id", "ALL")
        active_session = (
            db.get_session(active_sess_id) if active_sess_id != "ALL" else None
        )
        all_leads = db.get_leads(
            session_id=None if active_sess_id == "ALL" else active_sess_id
        )

        st.divider()
        st.subheader("3. Results Dashboard")

        if active_session and active_session.source_summary:
            with st.expander("Source Run Breakdown (Selected Session)", expanded=False):
                st.json(active_session.source_summary)

        # Statistics Row
        total_leads = len(all_leads)
        with_phone = sum(1 for l in all_leads if l.phone)
        with_email = sum(1 for l in all_leads if l.email)
        with_address = sum(1 for l in all_leads if l.office_address)
        verified_leads = sum(
            1 for l in all_leads if l.verification_status == "Verified"
        )
        dups_removed = (
            active_session.duplicates_removed
            if active_session
            else sum(s.duplicates_removed for s in db.get_sessions(limit=100))
        )

        s1, s2, s3, s4, s5, s6 = st.columns(6)
        s1.metric("Total Leads Found", total_leads)
        s2.metric("With Phone Numbers", with_phone)
        s3.metric("With Email Addresses", with_email)
        s4.metric("With Office Addresses", with_address)
        s5.metric("Verified Leads", verified_leads)
        s6.metric("Duplicates Removed", dups_removed)

        if not all_leads:
            st.info(
                "No leads stored for the current selection yet. Enter a location above "
                "and click **Start Scraping** to collect live leads."
            )
        else:
            # Filters & Sorting
            f1, f2, f3, f4, f5, f6 = st.columns([1.8, 1.4, 1.2, 1.2, 1.2, 1.3])
            with f1:
                search_q = st.text_input(
                    "Search by Name / Firm",
                    placeholder="Type advocate or firm name...",
                ).strip().lower()
            with f2:
                spec_vals = sorted(
                    {
                        s.strip()
                        for l in all_leads
                        for s in (l.specialization or "").split(",")
                        if s.strip()
                    }
                )
                spec_filter = st.selectbox(
                    "Specialization",
                    options=["All"] + spec_vals,
                )
            with f3:
                city_vals = sorted({l.city for l in all_leads if l.city})
                city_filter = st.selectbox("City", options=["All"] + city_vals)
            with f4:
                email_filter = st.selectbox(
                    "Email Availability",
                    options=[
                        "All",
                        "Has Email",
                        "Email Only (No Phone)",
                        "Both Phone & Email",
                        "Verified Email Only",
                    ],
                )
            with f5:
                phone_filter = st.selectbox(
                    "Phone Availability",
                    options=[
                        "All",
                        "Has Phone",
                        "Phone or Email (Any Contact)",
                        "Phone Only (No Email)",
                        "Verified Phone Only",
                    ],
                )
            with f6:
                sort_by = st.selectbox(
                    "Sort By",
                    options=[
                        "Verification Status",
                        "Advocate Name",
                        "Law Firm",
                        "City",
                        "Collection Date",
                    ],
                )

            filtered: list[LeadRecord] = []
            for l in all_leads:
                if search_q:
                    hay = f"{l.advocate_name} {l.law_firm_name} {l.profile_description}".lower()
                    if search_q not in hay:
                        continue
                if spec_filter != "All":
                    if spec_filter.lower() not in (l.specialization or "").lower():
                        continue
                if city_filter != "All" and l.city.lower() != city_filter.lower():
                    continue
                if email_filter == "Has Email" and not l.email:
                    continue
                if email_filter == "Email Only (No Phone)" and not (l.email and not l.phone):
                    continue
                if email_filter == "Both Phone & Email" and not (l.email and l.phone):
                    continue
                if email_filter == "Verified Email Only" and l.email_status != "Verified":
                    continue
                if phone_filter == "Has Phone" and not l.phone:
                    continue
                if phone_filter == "Phone or Email (Any Contact)" and not (l.phone or l.email):
                    continue
                if phone_filter == "Phone Only (No Email)" and not (l.phone and not l.email):
                    continue
                if phone_filter == "Verified Phone Only" and l.phone_status != "Verified":
                    continue
                filtered.append(l)

            rank = {"Verified": 0, "Partially Verified": 1, "Unverified": 2}
            if sort_by == "Verification Status":
                filtered.sort(
                    key=lambda x: (
                        rank.get(x.verification_status, 9),
                        0 if x.phone else 1,
                        0 if x.email else 1,
                    )
                )
            elif sort_by == "Advocate Name":
                filtered.sort(key=lambda x: (x.advocate_name or x.law_firm_name).lower())
            elif sort_by == "Law Firm":
                filtered.sort(key=lambda x: (x.law_firm_name or "zzz").lower())
            elif sort_by == "City":
                filtered.sort(key=lambda x: (x.city or "zzz").lower())
            elif sort_by == "Collection Date":
                filtered.sort(key=lambda x: x.collection_date, reverse=True)

            st.caption(f"Showing **{len(filtered)}** of **{len(all_leads)}** leads.")
            disp_df = _leads_to_display_df(filtered)
            st.dataframe(
                disp_df,
                width="stretch",
                hide_index=True,
                column_config={
                    "Website": st.column_config.LinkColumn("Website"),
                    "LinkedIn": st.column_config.LinkColumn("LinkedIn"),
                    "Facebook": st.column_config.LinkColumn("Facebook"),
                    "Google Maps": st.column_config.LinkColumn("Google Maps"),
                    "Source URL": st.column_config.LinkColumn("Source URL"),
                },
            )

            # Export Section
            st.subheader("4. Export Leads")
            export_loc = (
                active_session.location
                if active_session
                else (filtered[0].city if filtered else "all")
            )
            e1, e2, e3, e4 = st.columns(4)
            with e1:
                st.download_button(
                    label="⬇️ Download Filtered CSV",
                    data=export_leads_to_csv_bytes(filtered),
                    file_name=build_export_filename(export_loc, "csv", "filtered"),
                    mime="text/csv",
                    width="stretch",
                    disabled=not filtered,
                )
            with e2:
                st.download_button(
                    label="⬇️ Download Filtered Excel (.xlsx)",
                    data=export_leads_to_excel_bytes(filtered),
                    file_name=build_export_filename(export_loc, "xlsx", "filtered"),
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    width="stretch",
                    disabled=not filtered,
                )
            with e3:
                st.download_button(
                    label="⬇️ Download All Leads CSV",
                    data=export_leads_to_csv_bytes(all_leads),
                    file_name=build_export_filename(export_loc, "csv"),
                    mime="text/csv",
                    width="stretch",
                )
            with e4:
                st.download_button(
                    label="⬇️ Download All Leads Excel (.xlsx)",
                    data=export_leads_to_excel_bytes(all_leads),
                    file_name=build_export_filename(export_loc, "xlsx"),
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    width="stretch",
                )

            # Lead Inspector & Opt-Out Action
            with st.expander("Inspect Individual Lead / Exclude or Opt-Out", expanded=False):
                lead_map = {
                    f"#{l.id} · {l.display_name()} ({l.city or 'N/A'})": l
                    for l in filtered
                    if l.id is not None
                }
                if lead_map:
                    chosen_key = st.selectbox("Select Lead", options=list(lead_map.keys()))
                    chosen = lead_map[chosen_key]
                    ic1, ic2 = st.columns(2)
                    with ic1:
                        st.markdown(f"**Advocate Name:** {chosen.advocate_name or '—'}")
                        st.markdown(f"**Law Firm:** {chosen.law_firm_name or '—'}")
                        st.markdown(f"**Designation:** {chosen.designation or '—'}")
                        st.markdown(f"**Specialization:** {chosen.specialization or '—'}")
                        st.markdown(f"**Office Address:** {chosen.office_address or '—'}")
                        st.markdown(
                            f"**City / State / PIN:** {chosen.city or '—'} / {chosen.state or '—'} / {chosen.pin_code or '—'}"
                        )
                    with ic2:
                        st.markdown(
                            f"**Phone:** {chosen.phone or '—'} (`{chosen.phone_status}` — {chosen.phone_verification_note})"
                        )
                        st.markdown(
                            f"**Email:** {chosen.email or '—'} (`{chosen.email_status}` — {chosen.email_verification_note})"
                        )
                        st.markdown(f"**Source:** {chosen.source_name}")
                        st.markdown(f"**Source URL:** {chosen.source_website}")
                        st.markdown(f"**Years Experience:** {chosen.years_experience or '—'}")
                        st.markdown(f"**Bar Registration:** {chosen.bar_registration or '—'}")
                    if chosen.profile_description:
                        st.caption(f"Profile summary: {chosen.profile_description}")

                    b1, b2 = st.columns(2)
                    with b1:
                        if st.button("🚫 Exclude & Add to Opt-Out Suppression List"):
                            db.exclude_lead(chosen.id, add_to_suppression=True)
                            st.success("Lead excluded and added to suppression list.")
                            st.rerun()
                    with b2:
                        if st.button("🗑️ Delete Record Only"):
                            db.delete_lead(chosen.id)
                            st.success("Lead deleted from database.")
                            st.rerun()

    # ------------------------------------------------------------------
    # Tab 2: Suppression / Opt-Out Management
    # ------------------------------------------------------------------
    with tab_compliance:
        st.subheader("Opt-Out & Suppression List (DPDP Compliance)")
        st.write(
            "Contacts added here are automatically excluded from future scraping runs "
            "and exports."
        )
        with st.form("add_suppression_form", clear_on_submit=True):
            sc1, sc2, sc3 = st.columns([1.2, 2.0, 2.0])
            with sc1:
                id_type = st.selectbox("Identifier Type", ["email", "phone", "domain", "name"])
            with sc2:
                id_val = st.text_input("Value", placeholder="e.g., advocate@example.in or +9198...")
            with sc3:
                reason = st.text_input("Reason", value="Opt-out request")
            submitted = st.form_submit_button("Add to Suppression List")
            if submitted and id_val.strip():
                db.add_suppression(id_type, id_val.strip(), reason.strip())
                st.success(f"Added `{id_val.strip()}` to suppression list.")
                st.rerun()

        sup_items = db.get_suppression_list()
        if sup_items:
            st.dataframe(pd.DataFrame(sup_items), width="stretch", hide_index=True)
            del_id = st.selectbox(
                "Remove Suppression Entry ID",
                options=[item["id"] for item in sup_items],
            )
            if st.button("Remove Selected Suppression Entry"):
                db.remove_suppression(int(del_id))
                st.rerun()
        else:
            st.info("Suppression list is currently empty.")


if __name__ == "__main__":
    main()