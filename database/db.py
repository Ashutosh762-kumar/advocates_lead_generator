"""SQLite database manager for leads, scrape sessions, and opt-out suppression lists."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from config import get_settings
from database.models import LeadRecord, ScrapeSession
from utils.helpers import extract_domain
from utils.logger import get_logger

logger = get_logger(__name__)

LEAD_COLUMNS = [
    "session_id",
    "advocate_name",
    "law_firm_name",
    "designation",
    "specialization",
    "phone",
    "email",
    "office_address",
    "city",
    "state",
    "pin_code",
    "website_url",
    "linkedin_url",
    "facebook_url",
    "google_maps_url",
    "source_website",
    "source_name",
    "collection_date",
    "years_experience",
    "bar_registration",
    "profile_description",
    "email_status",
    "email_verification_note",
    "phone_status",
    "phone_verification_note",
    "verification_status",
    "phone_corroborated",
    "is_excluded",
    "created_at",
    "updated_at",
]


class DatabaseManager:
    """Thread-safe SQLite repository for lead generation data."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        settings = get_settings()
        self.db_path = Path(db_path) if db_path else settings.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scrape_sessions (
                    session_id TEXT PRIMARY KEY,
                    location TEXT NOT NULL,
                    city TEXT DEFAULT '',
                    state TEXT DEFAULT '',
                    specialization TEXT DEFAULT '',
                    requested_leads INTEGER DEFAULT 25,
                    status TEXT DEFAULT 'running',
                    started_at TEXT NOT NULL,
                    completed_at TEXT DEFAULT '',
                    profiles_discovered INTEGER DEFAULT 0,
                    records_collected INTEGER DEFAULT 0,
                    duplicates_removed INTEGER DEFAULT 0,
                    valid_leads INTEGER DEFAULT 0,
                    source_summary_json TEXT DEFAULT '{}',
                    notes TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS leads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    advocate_name TEXT DEFAULT '',
                    law_firm_name TEXT DEFAULT '',
                    designation TEXT DEFAULT '',
                    specialization TEXT DEFAULT '',
                    phone TEXT DEFAULT '',
                    email TEXT DEFAULT '',
                    office_address TEXT DEFAULT '',
                    city TEXT DEFAULT '',
                    state TEXT DEFAULT '',
                    pin_code TEXT DEFAULT '',
                    website_url TEXT DEFAULT '',
                    linkedin_url TEXT DEFAULT '',
                    facebook_url TEXT DEFAULT '',
                    google_maps_url TEXT DEFAULT '',
                    source_website TEXT DEFAULT '',
                    source_name TEXT DEFAULT '',
                    collection_date TEXT DEFAULT '',
                    years_experience TEXT DEFAULT '',
                    bar_registration TEXT DEFAULT '',
                    profile_description TEXT DEFAULT '',
                    email_status TEXT DEFAULT 'Unverified',
                    email_verification_note TEXT DEFAULT '',
                    phone_status TEXT DEFAULT 'Unverified',
                    phone_verification_note TEXT DEFAULT '',
                    verification_status TEXT DEFAULT 'Unverified',
                    phone_corroborated INTEGER DEFAULT 0,
                    is_excluded INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES scrape_sessions(session_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_leads_session_id ON leads(session_id);
                CREATE INDEX IF NOT EXISTS idx_leads_city ON leads(city);
                CREATE INDEX IF NOT EXISTS idx_leads_phone ON leads(phone);
                CREATE INDEX IF NOT EXISTS idx_leads_email ON leads(email);

                CREATE TABLE IF NOT EXISTS suppression_list (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    identifier_type TEXT NOT NULL,
                    identifier_value TEXT NOT NULL,
                    reason TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(identifier_type, identifier_value)
                );
                """
            )

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------
    def create_session(self, session: ScrapeSession) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO scrape_sessions (
                    session_id, location, city, state, specialization, requested_leads,
                    status, started_at, completed_at, profiles_discovered,
                    records_collected, duplicates_removed, valid_leads,
                    source_summary_json, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session.session_id,
                    session.location,
                    session.city,
                    session.state,
                    session.specialization,
                    session.requested_leads,
                    session.status,
                    session.started_at,
                    session.completed_at,
                    session.profiles_discovered,
                    session.records_collected,
                    session.duplicates_removed,
                    session.valid_leads,
                    json.dumps(session.source_summary, ensure_ascii=False),
                    session.notes,
                ),
            )

    def update_session(self, session: ScrapeSession) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE scrape_sessions SET
                    status = ?,
                    completed_at = ?,
                    profiles_discovered = ?,
                    records_collected = ?,
                    duplicates_removed = ?,
                    valid_leads = ?,
                    source_summary_json = ?,
                    notes = ?
                WHERE session_id = ?
                """,
                (
                    session.status,
                    session.completed_at,
                    session.profiles_discovered,
                    session.records_collected,
                    session.duplicates_removed,
                    session.valid_leads,
                    json.dumps(session.source_summary, ensure_ascii=False),
                    session.notes,
                    session.session_id,
                ),
            )

    def get_sessions(self, limit: int = 50) -> List[ScrapeSession]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM scrape_sessions ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_session(r) for r in rows]

    def get_session(self, session_id: str) -> Optional[ScrapeSession]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return self._row_to_session(row) if row else None

    def delete_session(self, session_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM scrape_sessions WHERE session_id = ?", (session_id,))

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> ScrapeSession:
        try:
            summary = json.loads(row["source_summary_json"] or "{}")
        except Exception:
            summary = {}
        return ScrapeSession(
            session_id=row["session_id"],
            location=row["location"],
            city=row["city"] or "",
            state=row["state"] or "",
            specialization=row["specialization"] or "",
            requested_leads=row["requested_leads"] or 0,
            status=row["status"] or "",
            started_at=row["started_at"] or "",
            completed_at=row["completed_at"] or "",
            profiles_discovered=row["profiles_discovered"] or 0,
            records_collected=row["records_collected"] or 0,
            duplicates_removed=row["duplicates_removed"] or 0,
            valid_leads=row["valid_leads"] or 0,
            source_summary=summary,
            notes=row["notes"] or "",
        )

    # ------------------------------------------------------------------
    # Leads
    # ------------------------------------------------------------------
    def sync_session_leads(self, session_id: str, leads: List[LeadRecord]) -> List[LeadRecord]:
        """Atomically replace active leads for a session during incremental saves.

        Preserves any leads the user explicitly marked excluded in this session.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM leads WHERE session_id = ? AND is_excluded = 0",
                (session_id,),
            )
            placeholders = ", ".join(["?"] * len(LEAD_COLUMNS))
            col_names = ", ".join(LEAD_COLUMNS)
            sql = f"INSERT INTO leads ({col_names}) VALUES ({placeholders})"

            saved: List[LeadRecord] = []
            for lead in leads:
                lead.session_id = session_id
                lead.updated_at = now
                if not lead.created_at:
                    lead.created_at = now
                values = [
                    lead.session_id,
                    lead.advocate_name,
                    lead.law_firm_name,
                    lead.designation,
                    lead.specialization,
                    lead.phone,
                    lead.email,
                    lead.office_address,
                    lead.city,
                    lead.state,
                    lead.pin_code,
                    lead.website_url,
                    lead.linkedin_url,
                    lead.facebook_url,
                    lead.google_maps_url,
                    lead.source_website,
                    lead.source_name,
                    lead.collection_date,
                    lead.years_experience,
                    lead.bar_registration,
                    lead.profile_description,
                    lead.email_status,
                    lead.email_verification_note,
                    lead.phone_status,
                    lead.phone_verification_note,
                    lead.verification_status,
                    1 if lead.phone_corroborated else 0,
                    1 if lead.is_excluded else 0,
                    lead.created_at,
                    lead.updated_at,
                ]
                cur = conn.execute(sql, values)
                lead.id = cur.lastrowid
                saved.append(lead)
        return saved

    def get_leads(
        self,
        session_id: Optional[str] = None,
        include_excluded: bool = False,
    ) -> List[LeadRecord]:
        clauses: List[str] = []
        params: List[Any] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if not include_excluded:
            clauses.append("is_excluded = 0")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM leads {where} ORDER BY id ASC"
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_lead(r) for r in rows]

    def exclude_lead(
        self,
        lead_id: int,
        add_to_suppression: bool = True,
        reason: str = "Excluded by user / opt-out request",
    ) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            if not row:
                return
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            conn.execute(
                "UPDATE leads SET is_excluded = 1, updated_at = ? WHERE id = ?",
                (now, lead_id),
            )
            if add_to_suppression:
                if row["email"]:
                    self._insert_suppression_conn(conn, "email", row["email"].lower(), reason)
                if row["phone"]:
                    self._insert_suppression_conn(conn, "phone", row["phone"], reason)
                if not row["email"] and not row["phone"] and row["website_url"]:
                    dom = extract_domain(row["website_url"])
                    if dom:
                        self._insert_suppression_conn(conn, "domain", dom, reason)

    def delete_lead(self, lead_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM leads WHERE id = ?", (lead_id,))

    @staticmethod
    def _row_to_lead(row: sqlite3.Row) -> LeadRecord:
        return LeadRecord(
            id=row["id"],
            session_id=row["session_id"] or "",
            advocate_name=row["advocate_name"] or "",
            law_firm_name=row["law_firm_name"] or "",
            designation=row["designation"] or "",
            specialization=row["specialization"] or "",
            phone=row["phone"] or "",
            email=row["email"] or "",
            office_address=row["office_address"] or "",
            city=row["city"] or "",
            state=row["state"] or "",
            pin_code=row["pin_code"] or "",
            website_url=row["website_url"] or "",
            linkedin_url=row["linkedin_url"] or "",
            facebook_url=row["facebook_url"] or "",
            google_maps_url=row["google_maps_url"] or "",
            source_website=row["source_website"] or "",
            source_name=row["source_name"] or "",
            collection_date=row["collection_date"] or "",
            years_experience=row["years_experience"] or "",
            bar_registration=row["bar_registration"] or "",
            profile_description=row["profile_description"] or "",
            email_status=row["email_status"] or "Unverified",
            email_verification_note=row["email_verification_note"] or "",
            phone_status=row["phone_status"] or "Unverified",
            phone_verification_note=row["phone_verification_note"] or "",
            verification_status=row["verification_status"] or "Unverified",
            phone_corroborated=bool(row["phone_corroborated"]),
            is_excluded=bool(row["is_excluded"]),
            created_at=row["created_at"] or "",
            updated_at=row["updated_at"] or "",
        )

    # ------------------------------------------------------------------
    # Suppression / Opt-out List (DPDP Act Compliance)
    # ------------------------------------------------------------------
    def _insert_suppression_conn(
        self,
        conn: sqlite3.Connection,
        identifier_type: str,
        identifier_value: str,
        reason: str,
    ) -> None:
        val = identifier_value.strip().lower()
        if not val:
            return
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT OR IGNORE INTO suppression_list
                (identifier_type, identifier_value, reason, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (identifier_type.strip().lower(), val, reason.strip(), now),
        )

    def add_suppression(
        self, identifier_type: str, identifier_value: str, reason: str = "Opt-out"
    ) -> None:
        with self._lock, self._connect() as conn:
            self._insert_suppression_conn(conn, identifier_type, identifier_value, reason)

    def remove_suppression(self, suppression_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM suppression_list WHERE id = ?", (suppression_id,))

    def get_suppression_list(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM suppression_list ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_suppression_sets(self) -> Dict[str, set]:
        items = self.get_suppression_list()
        buckets: Dict[str, set] = {"email": set(), "phone": set(), "domain": set(), "name": set()}
        for item in items:
            t = (item.get("identifier_type") or "").lower()
            v = (item.get("identifier_value") or "").strip().lower()
            if t in buckets and v:
                buckets[t].add(v)
        return buckets

    def is_suppressed(self, lead: LeadRecord, sets: Optional[Dict[str, set]] = None) -> bool:
        s = sets if sets is not None else self.get_suppression_sets()
        if lead.email and lead.email.strip().lower() in s["email"]:
            return True
        if lead.phone and lead.phone.strip().lower() in s["phone"]:
            return True
        if lead.website_url:
            dom = extract_domain(lead.website_url)
            if dom and dom in s["domain"]:
                return True
        name_key = (lead.advocate_name or lead.law_firm_name or "").strip().lower()
        if name_key and name_key in s["name"]:
            return True
        return False