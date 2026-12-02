"""Google Sheets client — submission + audit score retrieval.

Reads submission rows (images + employee metadata) and human auditor ground-truth
scores from a Google Sheets workbook via Service Account (readonly scope).

Defensive header matching (English substrings, not fixed index) handles multiple
sheet shapes. Dates are normalized DD/MM/YYYY -> YYYY-MM-DD. Drive file IDs are
extracted from both open?id= and /file/d/ link formats.

Cell → config key map: Uploaded(2pt) · Nail trimmed(1pt) · Hair(1pt) · Clean
shave(1pt) · Neat UF(1pt) · UF Ironed(1pt) · Jewellery(1pt) · Shoes(1pt) ·
Shoe Polished(1pt). Values: 0/1/2 = FAIL/PASS.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

from netra.config import CONFIG, ALL_CELLS, Submission  # Submission = shared contract (moved to config)


# --------------------------------------------------------------------------- #
# Header matching helpers
# --------------------------------------------------------------------------- #
def _find_column_index(
    headers: list[str], *substrings: str, exclude: tuple[str, ...] = ()
) -> int | None:
    """Find the first column matching ANY substring (case-insensitive), in the
    ORDER given (earlier substrings win), skipping any header containing an
    `exclude` term.

    Order matters: pass the most specific label first. E.g. for the person name,
    "specialist name"/"your name" must be tried BEFORE a bare "name", otherwise
    "ServiceHub / Clinic Name" (a hub column) would wrongly win.
    """
    excl = tuple(e.lower() for e in exclude)
    for substring in substrings:
        pattern = substring.lower()
        for i, header in enumerate(headers):
            h = header.lower()
            if pattern in h and not any(e in h for e in excl):
                return i
    return None


def _extract_drive_file_id(cell_value: str | None) -> str | None:
    """Extract Drive file ID from URL or None.

    Handles both:
      - https://drive.google.com/open?id=FILE_ID
      - https://drive.google.com/file/d/FILE_ID/
    """
    if not cell_value or not isinstance(cell_value, str):
        return None

    cell_value = cell_value.strip()

    # Try open?id= format
    match = re.search(r"open\?id=([A-Za-z0-9_-]+)", cell_value)
    if match:
        return match.group(1)

    # Try /file/d/ID/ format
    match = re.search(r"/file/d/([A-Za-z0-9_-]+)", cell_value)
    if match:
        return match.group(1)

    return None


def _parse_sheet_date(date_str: str | None) -> str | None:
    """Parse DD/MM/YYYY from sheet -> YYYY-MM-DD.

    Returns None if unparseable.
    """
    if not date_str or not isinstance(date_str, str):
        return None

    date_str = date_str.strip()
    if not date_str:
        return None

    try:
        dt = datetime.strptime(date_str, "%d/%m/%Y")
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Sheets client
# --------------------------------------------------------------------------- #
class SheetsClient:
    """Google Sheets reader for Netra."""

    def __init__(self, credentials_file: str):
        """Initialise with service account credentials file.

        Args:
            credentials_file: path to service account JSON file.

        Raises:
            FileNotFoundError: if credentials file does not exist.
            ValueError: if credentials file is invalid.
        """
        cred_path = Path(credentials_file)
        if not cred_path.is_file():
            raise FileNotFoundError(f"Credentials file not found: {credentials_file}")

        try:
            self.credentials = Credentials.from_service_account_file(
                credentials_file,
                scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
            )
        except Exception as e:
            raise ValueError(f"Invalid credentials file: {e}") from e

        self.service = build("sheets", "v4", credentials=self.credentials, cache_discovery=False)

    def _list_sheet_names(self, spreadsheet_id: str) -> list[str]:
        """Fetch sheet titles from the workbook.

        Returns:
            list of sheet names (tab titles).

        Raises:
            Exception: on API error (404, 403, network).
        """
        try:
            result = self.service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
            return [sheet["properties"]["title"] for sheet in result.get("sheets", [])]
        except Exception as e:
            raise Exception(
                f"Failed to list sheets in {spreadsheet_id}. "
                f"Ensure the service account is shared on the sheet: {e}"
            ) from e

    def _read_sheet_values(self, spreadsheet_id: str, sheet_name: str) -> list[list]:
        """Read all values from a named sheet/tab.

        Returns:
            rows (list of lists). Empty list if sheet is empty or not found.

        Raises:
            Exception: on API error (403, network).
        """
        try:
            result = (
                self.service.spreadsheets()
                .values()
                .get(
                    spreadsheetId=spreadsheet_id,
                    range=f"'{sheet_name}'!A:Z",  # Read up to Z
                )
                .execute()
            )
            return result.get("values", [])
        except Exception as e:
            raise Exception(f"Failed to read sheet '{sheet_name}': {e}") from e

    def read_submissions(
        self,
        spreadsheet_id: str,
        audit_date: str | None = None,
    ) -> list[Submission]:
        """Read submission rows from the workbook (all submission tabs).

        Defensively matches headers by English substring, not fixed index.
        Normalises dates DD/MM/YYYY -> YYYY-MM-DD.

        Args:
            spreadsheet_id: Google Sheets ID.
            audit_date: (optional) filter to rows with this audit_date (YYYY-MM-DD).
                        If None, return all rows.

        Returns:
            list of Submission dataclasses.

        Raises:
            Exception: on API error (403 = service account not shared; 404 = sheet not found).
        """
        submissions: list[Submission] = []

        # Discover all sheet names
        try:
            sheet_names = self._list_sheet_names(spreadsheet_id)
        except Exception as e:
            # Unpack API errors for clarity
            if "403" in str(e):
                raise Exception(
                    f"HTTP 403: Service account not shared on this sheet. "
                    f"Share the service account email with the sheet and retry."
                ) from e
            raise

        # Read each sheet and parse rows
        for sheet_name in sheet_names:
            rows = self._read_sheet_values(spreadsheet_id, sheet_name)
            if not rows or len(rows) < 2:
                continue  # Skip empty or header-only sheets

            headers = rows[0]

            # Locate columns by English substrings
            idx_emp_id = _find_column_index(headers, "employee id", "emp id")
            # Person name — try specific labels first, EXCLUDE hub/clinic columns
            # ("ServiceHub / Clinic Name" also contains "name" and would wrongly win).
            idx_name = _find_column_index(
                headers, "specialist name", "specialist name", "your name", "medic name", "name",
                exclude=("clinic", "occ", "acc", "hub", "centre", "center"),
            )
            idx_hub = _find_column_index(headers, "hub", "occ", "acc", "clinic")
            idx_city = _find_column_index(headers, "city")
            idx_date = _find_column_index(headers, "today's date", "date")
            idx_full = _find_column_index(headers, "full grooming", "full body")
            idx_nails = _find_column_index(headers, "finger", "nail", "nails")

            # Parse data rows
            for row in rows[1:]:
                # Ensure row is long enough
                max_idx = max(
                    (idx for idx in [idx_emp_id, idx_name, idx_hub, idx_city, idx_date, idx_full, idx_nails] if idx is not None),
                    default=-1,
                )
                if max_idx >= len(row):
                    continue  # Skip malformed rows

                # Extract fields
                emp_id = str(row[idx_emp_id]).strip() if idx_emp_id is not None else ""
                name = str(row[idx_name]).strip() if idx_name is not None else ""
                hub = str(row[idx_hub]).strip() if idx_hub is not None else ""
                city = str(row[idx_city]).strip() if idx_city is not None else ""
                parsed_date = _parse_sheet_date(row[idx_date]) if idx_date is not None else None
                full_file_id = _extract_drive_file_id(row[idx_full]) if idx_full is not None else None
                nails_file_id = _extract_drive_file_id(row[idx_nails]) if idx_nails is not None else None

                # Skip rows with no date
                if not parsed_date:
                    continue

                # Filter by audit_date if given
                if audit_date and parsed_date != audit_date:
                    continue

                sub = Submission(
                    employee_id=emp_id,
                    name=name,
                    hub=hub,
                    city=city,
                    audit_date=parsed_date,
                    full_body_file_id=full_file_id,
                    nails_file_id=nails_file_id,
                    raw_row=row,
                )
                submissions.append(sub)

        return submissions

    def derive_uploaded(self, sub: Submission, audit_date: str) -> str:
        """Derive the "Uploaded (match col A & C)" verdict for a submission.

        Cell 1 is computed, not vision-scored. Returns PASS if the submission
        row exists AND sub.audit_date == audit_date AND at least the full-body
        image is present. Else FAIL.

        Args:
            sub: Submission dataclass.
            audit_date: expected audit date (YYYY-MM-DD).

        Returns:
            "PASS" or "FAIL".
        """
        if sub.audit_date != audit_date:
            return "FAIL"
        if sub.full_body_file_id is None:
            return "FAIL"
        return "PASS"

    def read_human_scores(self, spreadsheet_id: str) -> list[dict]:
        """Read auditor ground-truth scores (the SCORE tabs).

        Defensively matches headers. Skips blank cells. 0=FAIL, 1/2=PASS.

        Cell → config key map:
          Uploaded→uploaded(2) · Nail trimmed→nail_trimmed(1) · Hair→hair_groomed(1)
          · Clean shave→clean_shave(1) · Neat UF→neat_uf(1) · UF Ironed→uf_ironed(1)
          · Jewellery→jewellery(1) · Shoes→shoes_type(1) · Shoe Polished→shoe_polished(1)

        Args:
            spreadsheet_id: Google Sheets ID.

        Returns:
            list of dicts: {
                'employee_id': str,
                'audit_date': str (YYYY-MM-DD),
                'city': str,
                'name': str,
                'cells': {cell_key: 'PASS'|'FAIL'},
                'remark': str,
            }

        Raises:
            Exception: on API error.
        """
        scores: list[dict] = []

        # Config cell key map
        CELL_KEYS = [
            ("uploaded", 2),  # weight 2
            ("nail_trimmed", 1),
            ("hair_groomed", 1),
            ("clean_shave", 1),
            ("neat_uf", 1),
            ("uf_ironed", 1),
            ("jewellery", 1),
            ("shoes_type", 1),
            ("shoe_polished", 1),
        ]

        # Discover all sheet names
        sheet_names = self._list_sheet_names(spreadsheet_id)

        # Read each sheet and parse rows
        for sheet_name in sheet_names:
            rows = self._read_sheet_values(spreadsheet_id, sheet_name)
            if not rows or len(rows) < 2:
                continue

            headers = rows[0]

            # Locate standard columns
            idx_emp_id = _find_column_index(headers, "emp id", "employee id")
            idx_date = _find_column_index(headers, "date")
            idx_city = _find_column_index(headers, "city")
            idx_name = _find_column_index(headers, "name")
            idx_remark = _find_column_index(headers, "remark", "remarks")

            # Locate the 9 cell-score columns
            cell_indices: dict[str, int | None] = {}
            for cell_key, _weight in CELL_KEYS:
                # Map cell key to header search terms
                search_terms = {
                    "uploaded": ("uploaded",),
                    "nail_trimmed": ("nail trimmed", "nail", "nails"),
                    "hair_groomed": ("hair well", "hair", "groomed"),
                    "clean_shave": ("clean shave", "shave"),
                    "neat_uf": ("neat uf", "neat uniform"),
                    "uf_ironed": ("uf ironed", "ironed"),
                    "jewellery": ("unwanted jewellery", "jewellery", "jewelry"),
                    "shoes_type": ("shoes", "shoes (sports"),
                    "shoe_polished": ("shoe polished", "polished"),
                }
                cell_indices[cell_key] = _find_column_index(headers, *search_terms.get(cell_key, (cell_key,)))

            # Parse data rows
            for row in rows[1:]:
                emp_id = str(row[idx_emp_id]).strip() if idx_emp_id is not None and idx_emp_id < len(row) else ""
                date_str = row[idx_date] if idx_date is not None and idx_date < len(row) else None
                city = str(row[idx_city]).strip() if idx_city is not None and idx_city < len(row) else ""
                name = str(row[idx_name]).strip() if idx_name is not None and idx_name < len(row) else ""
                remark = str(row[idx_remark]).strip() if idx_remark is not None and idx_remark < len(row) else ""

                # Parse date
                parsed_date = _parse_sheet_date(date_str)
                if not parsed_date or not emp_id:
                    continue

                # Parse cell scores
                cells: dict[str, str] = {}
                for cell_key, _weight in CELL_KEYS:
                    idx = cell_indices[cell_key]
                    if idx is None or idx >= len(row):
                        continue
                    cell_val = row[idx]
                    if isinstance(cell_val, (int, float)):
                        score = int(cell_val)
                    else:
                        try:
                            score = int(str(cell_val).strip())
                        except (ValueError, AttributeError):
                            continue  # blank or unparseable; skip
                    # 0=FAIL, 1/2=PASS
                    cells[cell_key] = "PASS" if score > 0 else "FAIL"

                score_record = {
                    "employee_id": emp_id,
                    "audit_date": parsed_date,
                    "city": city,
                    "name": name,
                    "cells": cells,
                    "remark": remark,
                }
                scores.append(score_record)

        return scores


# --------------------------------------------------------------------------- #
# CLI check
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import sys

    try:
        client = SheetsClient(CONFIG.google_credentials_file)
        submissions = client.read_submissions(CONFIG.source_sheet_id)

        print(f"✓ Import OK")
        print(f"Parsed {len(submissions)} submissions from {CONFIG.source_sheet_id}")
        if submissions:
            first = submissions[0]
            print(f"First submission: {first.employee_id} ({first.name}) on {first.audit_date}")

        sys.exit(0)
    except FileNotFoundError as e:
        print(f"✗ Credentials not found: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        if "403" in str(e):
            print(
                f"✗ HTTP 403: Service account not shared on the sheet. "
                f"Share the service account email with the sheet and retry.",
                file=sys.stderr,
            )
        else:
            print(f"✗ Error: {e}", file=sys.stderr)
        sys.exit(1)
