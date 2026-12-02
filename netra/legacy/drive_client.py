"""Google Drive client — image download + cleanup.

Downloads photo files (grooming submission images) to a temp directory using
Service Account credentials. No permanent storage — images are deleted after
processing (security requirement).

Handles 404 and permission errors clearly.
"""
from __future__ import annotations

import ssl
import threading
import time
from io import BytesIO
from pathlib import Path

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from netra.config import CONFIG

_MAX_RETRIES = 4
_BACKOFF = 1.5  # seconds: 1.5, 3, 4.5


class DriveClient:
    """Google Drive reader for Netra.

    The googleapiclient `service`/httplib2 transport is NOT thread-safe — sharing
    one across the scheduler's ThreadPool causes TLS "record layer failure" races.
    So each thread builds its OWN service (thread-local), and downloads retry on
    transient SSL/connection errors.
    """

    def __init__(self, credentials_file: str):
        cred_path = Path(credentials_file)
        if not cred_path.is_file():
            raise FileNotFoundError(f"Credentials file not found: {credentials_file}")
        try:
            self.credentials = Credentials.from_service_account_file(
                credentials_file,
                scopes=["https://www.googleapis.com/auth/drive.readonly"],
            )
        except Exception as e:
            raise ValueError(f"Invalid credentials file: {e}") from e
        self._local = threading.local()

    def _service(self):
        """A Drive service unique to the calling thread (transport not shareable)."""
        svc = getattr(self._local, "service", None)
        if svc is None:
            svc = build("drive", "v3", credentials=self.credentials, cache_discovery=False)
            self._local.service = svc
        return svc

    def download_image(self, file_id: str, dest_dir: str | None = None) -> str:
        """Download a Google Drive image file to local disk.

        Files are named `{file_id}.jpg` and placed in `dest_dir` (or CONFIG.tmp_dir).
        The tmp directory is created if it doesn't exist.

        Args:
            file_id: Google Drive file ID.
            dest_dir: destination directory (defaults to CONFIG.tmp_dir).

        Returns:
            absolute path to the downloaded file.

        Raises:
            FileNotFoundError: if the Drive file is not found (404).
            PermissionError: if access is denied (403).
            Exception: on other API errors.
        """
        dest_dir = dest_dir or CONFIG.tmp_dir
        dest_path = Path(dest_dir)
        dest_path.mkdir(parents=True, exist_ok=True)
        output_file = dest_path / f"{file_id}.jpg"

        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES):
            try:
                request = self._service().files().get_media(fileId=file_id)
                buffer = BytesIO()
                downloader = MediaIoBaseDownload(buffer, request)
                done = False
                while not done:
                    _status, done = downloader.next_chunk()
                with open(output_file, "wb") as f:
                    f.write(buffer.getvalue())
                return str(output_file.resolve())
            except HttpError as e:
                # 404/403 are permanent — don't retry.
                if e.resp.status == 404:
                    raise FileNotFoundError(f"Google Drive file not found: {file_id}") from e
                if e.resp.status == 403:
                    raise PermissionError(f"Permission denied for Google Drive file: {file_id}") from e
                # 5xx / rate limit — transient, retry.
                last_exc = e
            except (ssl.SSLError, ConnectionError, TimeoutError, OSError) as e:
                # TLS "record layer failure" + connection resets are transient under
                # concurrency — drop the thread-local service so the next attempt
                # rebuilds a clean transport, then retry.
                self._local.service = None
                last_exc = e
            if attempt < _MAX_RETRIES - 1:
                time.sleep(_BACKOFF * (attempt + 1))
        raise Exception(f"Failed to download file {file_id} after {_MAX_RETRIES} attempts: {last_exc}")

    def cleanup(self, paths: list[str]) -> None:
        """Delete temporary files.

        Args:
            paths: list of file paths to delete.
        """
        for path_str in paths:
            path = Path(path_str)
            if path.is_file():
                try:
                    path.unlink()
                except Exception:
                    pass  # Silently skip if already deleted or inaccessible

    def cleanup_dir(self, dir_path: str | None = None) -> None:
        """Empty a temp directory of all files.

        Args:
            dir_path: directory to clean (defaults to CONFIG.tmp_dir).
        """
        dir_path = dir_path or CONFIG.tmp_dir
        dir_obj = Path(dir_path)
        if dir_obj.is_dir():
            for file in dir_obj.glob("*"):
                if file.is_file():
                    try:
                        file.unlink()
                    except Exception:
                        pass
