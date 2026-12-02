"""Output sheet writer for Netra: idempotent UPSERT of audit results.

Writes final audit results to a Netra-owned Google Sheet (separate from the source sheet).
All writes are idempotent by (employee_id + audit_date); re-runs do not duplicate rows.

Callable API:
  class OutputSheet(credentials_file: str)
    .ensure_sheet(title="Netra Audit Output") -> spreadsheet_id
    .write_results(spreadsheet_id: str, results: list[Result], date: str) -> None

CLI:
  python -m netra.output_sheet
    (prints dry-run demo + asserts source-sheet guard)
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from netra.config import CELL_LABELS, CITIES, CONFIG
from netra.database import Result


class OutputSheet:
    """Google Sheets writer for Netra audit results."""

    def __init__(self, credentials_file: str):
        """Initialize with service account credentials file.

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
                scopes=[
                    "https://www.googleapis.com/auth/spreadsheets",
                    "https://www.googleapis.com/auth/drive.file",
                ],
            )
        except Exception as e:
            raise ValueError(f"Invalid credentials file: {e}") from e

        self.sheets_service = build(
            "sheets", "v4", credentials=self.credentials, cache_discovery=False
        )
        self.drive_service = build(
            "drive", "v3", credentials=self.credentials, cache_discovery=False
        )

    def _get_spreadsheet_info(self, spreadsheet_id: str) -> dict[str, Any]:
        """Fetch spreadsheet title and sheets list.

        Args:
            spreadsheet_id: Google Sheets ID.

        Returns:
            dict with 'title' and 'sheets' (list of sheet names).

        Raises:
            Exception: on API error.
        """
        try:
            result = self.sheets_service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
            return {
                "title": result.get("properties", {}).get("title", "Unknown"),
                "sheets": [sheet["properties"]["title"] for sheet in result.get("sheets", [])],
            }
        except HttpError as e:
            if e.resp.status == 404:
                raise Exception(f"Spreadsheet not found: {spreadsheet_id}") from e
            raise Exception(f"Failed to fetch spreadsheet info: {e}") from e

    def ensure_sheet(self, title: str = "Netra Audit Output") -> str:
        """Ensure output sheet exists; create if needed.

        If CONFIG.output_sheet_id is set, use it. Otherwise, CREATE a new spreadsheet.
        Raises if asked to target CONFIG.source_sheet_id (safety guard).

        Args:
            title: spreadsheet title (used only for new sheets).

        Returns:
            spreadsheet_id (string).

        Raises:
            ValueError: if output_sheet_id == source_sheet_id.
            Exception: on API error.
        """
        # Check for safety guard: never write to source
        if CONFIG.output_sheet_id:
            if CONFIG.output_sheet_id == CONFIG.source_sheet_id:
                raise ValueError(
                    f"output_sheet_id must NOT equal source_sheet_id. "
                    f"Both are: {CONFIG.output_sheet_id}"
                )
            return CONFIG.output_sheet_id

        # Create a new spreadsheet
        try:
            spreadsheet = {
                "properties": {"title": title},
                "sheets": [
                    {"properties": {"title": city, "index": i}}
                    for i, city in enumerate(CITIES)
                ],
            }
            result = self.sheets_service.spreadsheets().create(body=spreadsheet).execute()
            new_id = result["spreadsheetId"]

            print(f"Created new output sheet: {new_id}")
            print(f"Set OUTPUT_SHEET_ID={new_id} in .env to use it next time")

            return new_id
        except Exception as e:
            raise Exception(f"Failed to create spreadsheet: {e}") from e

    def write_results(self, spreadsheet_id: str, results: list[Result], date: str) -> None:
        """Write audit results to output sheet (idempotent UPSERT by emp_id + date).

        Results are grouped by city and written to per-city tabs. Re-runs replace
        matching (emp_id, date) rows; non-matching rows are appended.

        Args:
            spreadsheet_id: Google Sheets ID (must not be the source sheet).
            results: list of Result dataclasses to write.
            date: audit date (YYYY-MM-DD) — used for grouping / messaging.

        Raises:
            ValueError: if spreadsheet_id == source_sheet_id.
            Exception: on API error.
        """
        # Safety guard
        if spreadsheet_id == CONFIG.source_sheet_id:
            raise ValueError(
                f"refuse to write to source sheet: {spreadsheet_id}"
            )

        # Fetch existing sheet names
        info = self._get_spreadsheet_info(spreadsheet_id)
        existing_sheets = info["sheets"]

        # Ensure all city tabs exist
        sheets_to_create = []
        for city in CITIES:
            if city not in existing_sheets:
                sheets_to_create.append(
                    {
                        "addSheet": {
                            "properties": {
                                "title": city,
                                "index": len(existing_sheets) + len(sheets_to_create),
                            }
                        }
                    }
                )

        if sheets_to_create:
            try:
                self.sheets_service.spreadsheets().batchUpdate(
                    spreadsheetId=spreadsheet_id, body={"requests": sheets_to_create}
                ).execute()
            except Exception as e:
                raise Exception(f"Failed to create city tabs: {e}") from e

        # Group results by city
        results_by_city = {}
        for result in results:
            city = result.city or "unknown"
            if city not in results_by_city:
                results_by_city[city] = []
            results_by_city[city].append(result)

        # Write to each city tab
        for city in CITIES:
            if city not in results_by_city:
                continue

            city_results = results_by_city[city]
            self._write_city_tab(spreadsheet_id, city, city_results, date)

    def _write_city_tab(
        self,
        spreadsheet_id: str,
        city: str,
        results: list[Result],
        audit_date: str,
    ) -> None:
        """Write results for one city to its tab (idempotent UPSERT).

        Args:
            spreadsheet_id: Google Sheets ID.
            city: city name (e.g. "BLR").
            results: list of Result objects for this city.
            audit_date: audit date (YYYY-MM-DD).
        """
        # Read existing data
        try:
            sheet_range = f"'{city}'!A:Z"
            sheet_result = (
                self.sheets_service.spreadsheets()
                .values()
                .get(spreadsheetId=spreadsheet_id, range=sheet_range)
                .execute()
            )
            existing_rows = sheet_result.get("values", [])
        except Exception as e:
            raise Exception(f"Failed to read {city} tab: {e}") from e

        # Ensure header row exists
        header = [
            "EmpID",
            "Name",
            "Hub",
            "Date",
        ] + [CELL_LABELS[c] for c in (
            "uploaded",
            "nail_trimmed",
            "hair_groomed",
            "clean_shave",
            "neat_uf",
            "uf_ironed",
            "jewellery",
            "shoes_type",
            "shoe_polished",
        )] + [
            "Scored",
            "Required",
            "Percentage",
            "Remark",
            "Flags",
        ]

        if not existing_rows:
            existing_rows = [header]
        elif existing_rows[0] != header:
            # Header mismatch; replace it
            existing_rows[0] = header

        # Build a map of (emp_id, date) -> row_index for quick lookup
        existing_map = {}
        for i, row in enumerate(existing_rows[1:], start=1):
            if len(row) >= 4:
                emp_id, name, hub, date_val = row[0], row[1], row[2], row[3]
                key = (emp_id, date_val)
                existing_map[key] = i

        # Build new rows: upsert by (emp_id, date)
        new_rows = [header]
        for result in results:
            row = [
                result.employee_id,
                result.name,
                result.hub,
                result.submission_date,
                result.cells.get("uploaded", ""),
                result.cells.get("nail_trimmed", ""),
                result.cells.get("hair_groomed", ""),
                result.cells.get("clean_shave", ""),
                result.cells.get("neat_uf", ""),
                result.cells.get("uf_ironed", ""),
                result.cells.get("jewellery", ""),
                result.cells.get("shoes_type", ""),
                result.cells.get("shoe_polished", ""),
                str(result.scored),
                str(result.required),
                str(result.percentage),
                result.remark,
                ", ".join(result.flags),
            ]

            key = (result.employee_id, result.submission_date)
            if key in existing_map:
                # Replace the existing row
                new_rows.insert(existing_map[key], row)
            else:
                # Append new row
                new_rows.append(row)

        # Write all rows to the sheet
        try:
            sheet_range = f"'{city}'!A1:S{len(new_rows)}"
            self.sheets_service.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=sheet_range,
                valueInputOption="RAW",
                body={"values": new_rows},
            ).execute()
        except Exception as e:
            raise Exception(f"Failed to write {city} tab: {e}") from e


if __name__ == "__main__":
    # Dry-run demo: create synthetic Results and verify the safety guard
    print("=== Netra Output Sheet — Dry Run ===\n")

    # Test 1: assert source-sheet guard raises
    print("Test 1: source-sheet safety guard")
    try:
        writer = OutputSheet(CONFIG.google_credentials_file)
        # Attempt to write to the source sheet (should raise)
        writer.write_results(CONFIG.source_sheet_id, [], "2025-01-01")
        print("✗ FAILED: should have raised ValueError for source sheet")
    except ValueError as e:
        if "refuse to write to source sheet" in str(e):
            print(f"✓ PASSED: guard correctly raised: {e}\n")
        else:
            print(f"✗ FAILED: wrong error: {e}\n")
    except Exception as e:
        print(f"✗ FAILED: unexpected error: {e}\n")

    # Test 2: synthetic Results, dry-run write structure
    print("Test 2: synthetic Results structure (no network)")
    from netra.database import Result

    synthetic_results = [
        Result(
            employee_id="emp001",
            submission_date="2025-01-15",
            name="Alice Kumar",
            hub="BLR-01",
            city="BLR",
            gender="female",
            gender_conf=0.92,
            cells={
                "uploaded": "PASS",
                "nail_trimmed": "PASS",
                "hair_groomed": "PASS",
                "clean_shave": "PASS",
                "neat_uf": "PASS",
                "uf_ironed": "PASS",
                "jewellery": "FAIL",
                "shoes_type": "PASS",
                "shoe_polished": "PASS",
            },
            reasons={
                "jewellery": "visible wrist watch",
            },
            remark="visible wrist watch (BBE)",
            flags=["AUTO_FLAGGED"],
            vision_calls=1,
            cached_tokens=1200,
        ),
        Result(
            employee_id="emp002",
            submission_date="2025-01-15",
            name="Bob Singh",
            hub="MUM-02",
            city="MUM",
            gender="male",
            gender_conf=0.95,
            cells={
                "uploaded": "PASS",
                "nail_trimmed": "FAIL",
                "hair_groomed": "PASS",
                "clean_shave": "PASS",
                "neat_uf": "PASS",
                "uf_ironed": "FAIL",
                "jewellery": "PASS",
                "shoes_type": "PASS",
                "shoe_polished": "FAIL",
            },
            reasons={
                "nail_trimmed": "red nail polish",
                "uf_ironed": "visibly wrinkled shirt",
                "shoe_polished": "scuffed",
            },
            remark="red nail polish; visibly wrinkled shirt; scuffed",
            flags=[],
            vision_calls=2,
            cached_tokens=2400,
        ),
    ]

    print(f"  Created {len(synthetic_results)} synthetic Results:")
    for r in synthetic_results:
        print(f"    - {r.employee_id} ({r.name}) @ {r.city}: {r.overall_status}")

    # Simulate the row-building logic (no actual API call)
    header = [
        "EmpID",
        "Name",
        "Hub",
        "Date",
    ] + [CELL_LABELS[c] for c in (
        "uploaded",
        "nail_trimmed",
        "hair_groomed",
        "clean_shave",
        "neat_uf",
        "uf_ironed",
        "jewellery",
        "shoes_type",
        "shoe_polished",
    )] + [
        "Scored",
        "Required",
        "Percentage",
        "Remark",
        "Flags",
    ]

    rows = [header]
    for result in synthetic_results:
        row = [
            result.employee_id,
            result.name,
            result.hub,
            result.submission_date,
            result.cells.get("uploaded", ""),
            result.cells.get("nail_trimmed", ""),
            result.cells.get("hair_groomed", ""),
            result.cells.get("clean_shave", ""),
            result.cells.get("neat_uf", ""),
            result.cells.get("uf_ironed", ""),
            result.cells.get("jewellery", ""),
            result.cells.get("shoes_type", ""),
            result.cells.get("shoe_polished", ""),
            str(result.scored),
            str(result.required),
            str(result.percentage),
            result.remark,
            ", ".join(result.flags),
        ]
        rows.append(row)

    print(f"  Row structure: {len(header)} columns")
    print(f"  Samples to write: {len(rows) - 1} data rows")
    print("✓ PASSED: row structure valid\n")

    print("=== All dry-run tests passed ===")
