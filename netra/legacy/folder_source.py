"""Folder-route photo source — the reliable production path for resolving images.

The Google Form response sheet stores image links as `open?id=<id>`, but those
ids point to respondent-owned originals the service account cannot resolve. The
images that ARE reachable live in the form's "(File responses)" folders, named
`<original> - <Name>.jpg` with a `YYYYMMDD` date embedded. So we resolve a
submission's photos by **(name, date)** against those folders, not by sheet link.

This is the same join that the accuracy backtest used (proven to work).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from googleapiclient.discovery import build
from google.oauth2 import service_account

from netra.config import CONFIG

_DRIVE_SCOPE = ["https://www.googleapis.com/auth/drive.readonly"]

# The 9 grooming "(File responses)" folders (BLR + NCR + older form).
# Discovered by Drive search "name contains 'File responses'". If a new grooming
# form is added, append its full + nails response-folder ids here.
FULL_BODY_FOLDERS = [
    "YOUR_GOOGLE_RESOURCE_ID",
    "YOUR_GOOGLE_RESOURCE_ID",
    "YOUR_GOOGLE_RESOURCE_ID",
]
NAILS_FOLDERS = [
    "YOUR_GOOGLE_RESOURCE_ID",
    "YOUR_GOOGLE_RESOURCE_ID",
    "YOUR_GOOGLE_RESOURCE_ID",
]
# Combined-response folders that hold BOTH image types (older/NCR forms).
MIXED_FOLDERS = [
    "YOUR_GOOGLE_RESOURCE_ID",
    "YOUR_GOOGLE_RESOURCE_ID",
    "YOUR_GOOGLE_RESOURCE_ID",
]


def _parse_name_date(filename: str) -> tuple[str | None, str | None]:
    """`<anything> - <Name>.jpg` + an embedded YYYYMMDD -> (name_lower, YYYY-MM-DD)."""
    name = None
    if " - " in filename:
        name = filename.split(" - ", 1)[1].rsplit(".", 1)[0].strip().lower()
    m = re.search(r"(20\d{6})", filename)
    date = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:8]}" if m else None
    return name, date


@dataclass
class FolderIndex:
    """Maps (name, date) -> Drive file id, for full-body and nails separately."""
    full: dict[tuple[str, str], str]
    nails: dict[tuple[str, str], str]

    def resolve(self, name: str, date: str) -> tuple[str | None, str | None]:
        key = (name.strip().lower(), date)
        return self.full.get(key), self.nails.get(key)


class FolderSource:
    """Builds a (name,date) -> file-id index from the response folders."""

    def __init__(self, credentials_file: str | None = None) -> None:
        creds = service_account.Credentials.from_service_account_file(
            credentials_file or CONFIG.google_credentials_file, scopes=_DRIVE_SCOPE
        )
        self._svc = build("drive", "v3", credentials=creds)

    def _list_folder(self, folder_id: str) -> list[dict]:
        out: list[dict] = []
        token = None
        while True:
            try:
                resp = self._svc.files().list(
                    q=f"'{folder_id}' in parents",
                    fields="nextPageToken,files(id,name)",
                    pageSize=1000,
                    pageToken=token,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                ).execute()
            except Exception:
                return out
            out.extend(resp.get("files", []))
            token = resp.get("nextPageToken")
            if not token:
                break
        return out

    def build_index(self) -> FolderIndex:
        full: dict[tuple[str, str], str] = {}
        nails: dict[tuple[str, str], str] = {}

        def add(folder_ids, target):
            for fid in folder_ids:
                for f in self._list_folder(fid):
                    name, date = _parse_name_date(f["name"])
                    if name and date:
                        target.setdefault((name, date), f["id"])

        add(FULL_BODY_FOLDERS, full)
        add(NAILS_FOLDERS, nails)
        # mixed folders can contain either; index into both, harmless overlap
        add(MIXED_FOLDERS, full)
        add(MIXED_FOLDERS, nails)
        return FolderIndex(full=full, nails=nails)


if __name__ == "__main__":
    fs = FolderSource()
    idx = fs.build_index()
    print(f"folder index: {len(idx.full)} full-body, {len(idx.nails)} nails (by name+date)")
