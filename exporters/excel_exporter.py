"""Formatted Excel (.xlsx) export generator using OpenPyXL."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import List

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from database.models import LeadRecord
from exporters.csv_exporter import EXPORT_COLUMNS, leads_to_dataframe


def export_leads_to_excel_bytes(leads: List[LeadRecord]) -> bytes:
    """Generate a formatted .xlsx workbook with Leads and Summary sheets."""
    df = leads_to_dataframe(leads)
    wb = openpyxl.Workbook()

    # --- Sheet 1: Lawyer Leads ---
    ws = wb.active
    ws.title = "Lawyer Leads"
    ws.freeze_panes = "A2"

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    body_align = Alignment(vertical="top", wrap_text=False)

    headers = list(df.columns)
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center")

    for row_values in df.itertuples(index=False, name=None):
        ws.append([("" if v is None else str(v)) for v in row_values])

    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=len(headers)):
        for cell in row:
            cell.alignment = body_align

    # Auto-fit column widths with reasonable bounds
    for col_idx, header in enumerate(headers, start=1):
        col_letter = get_column_letter(col_idx)
        max_len = len(str(header))
        for r in range(2, min(ws.max_row + 1, 250)):
            val = ws.cell(row=r, column=col_idx).value
            if val:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 14), 48)

    if ws.max_row >= 1:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"

    # --- Sheet 2: Summary ---
    summary_ws = wb.create_sheet(title="Summary")
    summary_ws.append(["Metric", "Value"])
    for c in (1, 2):
        cell = summary_ws.cell(row=1, column=c)
        cell.fill = header_fill
        cell.font = header_font

    total = len(leads)
    with_phone = sum(1 for l in leads if l.phone)
    with_email = sum(1 for l in leads if l.email)
    with_addr = sum(1 for l in leads if l.office_address)
    verified = sum(1 for l in leads if l.verification_status == "Verified")
    partial = sum(1 for l in leads if l.verification_status == "Partially Verified")

    summary_rows = [
        ("Total Exported Leads", total),
        ("Leads with Phone Number", with_phone),
        ("Leads with Email Address", with_email),
        ("Leads with Office Address", with_addr),
        ("Verified Leads", verified),
        ("Partially Verified Leads", partial),
        (
            "Compliance Note",
            "Contains only publicly available B2B professional information with source URLs.",
        ),
    ]
    for k, v in summary_rows:
        summary_ws.append([k, v])

    summary_ws.column_dimensions["A"].width = 32
    summary_ws.column_dimensions["B"].width = 65

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_leads_to_excel_file(leads: List[LeadRecord], output_path: Path) -> Path:
    """Write formatted .xlsx workbook to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(export_leads_to_excel_bytes(leads))
    return output_path