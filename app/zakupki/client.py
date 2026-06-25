from __future__ import annotations

import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.cookiejar import CookieJar
from pathlib import Path

from .html_utils import dedupe_path, safe_child_path
from .models import SearchFilters


SEARCH_URL = "https://zakupki.gov.ru/epz/order/extendedsearch/results.html"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
)


class ZakupkiClient:
    def __init__(
        self,
        delay_seconds: float = 0.2,
        timeout_seconds: int = 45,
        retries: int = 2,
        prefer_curl: bool = True,
    ) -> None:
        self.delay_seconds = delay_seconds
        self.timeout_seconds = timeout_seconds
        self.retries = retries
        self.prefer_curl = prefer_curl
        self.cookie_jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookie_jar))
        self._last_request = 0.0

    def fetch_text(self, url: str) -> str:
        data, headers = self.fetch_bytes(url)
        encoding = headers.get_content_charset() or "utf-8"
        return data.decode(encoding, errors="replace")

    def fetch_bytes(self, url: str) -> tuple[bytes, object]:
        if self.prefer_curl:
            try:
                return self._fetch_bytes_with_curl(url)
            except RuntimeError:
                pass

        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            self._wait()
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            try:
                with self.opener.open(request, timeout=self.timeout_seconds) as response:
                    self._last_request = time.monotonic()
                    return response.read(), response.headers
            except urllib.error.HTTPError as exc:
                if exc.code < 500 or attempt == self.retries:
                    return self._fetch_bytes_with_curl(url, RuntimeError(f"HTTP {exc.code} for {url}"))
                last_error = exc
            except (TimeoutError, urllib.error.URLError) as exc:
                last_error = exc
                if attempt == self.retries:
                    reason = getattr(exc, "reason", exc)
                    return self._fetch_bytes_with_curl(url, RuntimeError(f"Network error for {url}: {reason}"))
            time.sleep(min(2 * attempt, 8))
        return self._fetch_bytes_with_curl(url, RuntimeError(f"Network error for {url}: {last_error}"))

    def download_file(self, url: str, target_dir: Path, preferred_name: str) -> Path:
        target_dir.mkdir(parents=True, exist_ok=True)
        path = choose_download_path(target_dir, preferred_name)
        if self.prefer_curl:
            self._download_file_with_curl(url, path)
            validate_downloaded_file(path, url)
            return path

        data, headers = self.fetch_bytes(url)
        validate_download_bytes(data, url)
        name = _filename_from_disposition(headers.get("Content-Disposition", "")) or preferred_name
        path = choose_download_path(target_dir, name)
        path.write_bytes(data)
        validate_downloaded_file(path, url)
        return path

    def _wait(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.delay_seconds:
            time.sleep(self.delay_seconds - elapsed)

    def _fetch_bytes_with_curl(self, url: str, original_error: Exception | None = None) -> tuple[bytes, object]:
        self._wait()
        command = [
            "curl.exe",
            "-L",
            "--fail",
            "--silent",
            "--show-error",
            "--max-time",
            str(self.timeout_seconds),
            "-A",
            USER_AGENT,
            url,
        ]
        try:
            completed = subprocess.run(command, check=True, capture_output=True)
        except (FileNotFoundError, subprocess.CalledProcessError) as exc:
            if original_error is None:
                raise RuntimeError(f"curl fallback failed: {exc}") from exc
            raise RuntimeError(f"{original_error}; curl fallback failed: {exc}") from exc
        self._last_request = time.monotonic()
        return completed.stdout, EmptyHeaders()

    def _download_file_with_curl(self, url: str, path: Path) -> None:
        self._wait()
        temp_path = temporary_download_path(path.parent)
        command = [
            "curl.exe",
            "-L",
            "--fail",
            "--silent",
            "--show-error",
            "--max-time",
            str(self.timeout_seconds),
            "-A",
            USER_AGENT,
            "-o",
            str(temp_path),
            url,
        ]
        try:
            subprocess.run(command, check=True, capture_output=True)
            validate_downloaded_file(temp_path, url)
            temp_path.replace(path)
        except (FileNotFoundError, subprocess.CalledProcessError) as exc:
            temp_path.unlink(missing_ok=True)
            raise RuntimeError(f"curl download failed for {url}: {exc}") from exc
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        self._last_request = time.monotonic()


class EmptyHeaders:
    def get_content_charset(self) -> str | None:
        return None

    def get(self, key: str, default: str = "") -> str:
        return default


def build_search_url(filters: SearchFilters, page: int, records_per_page: int = 20) -> str:
    search_string = filters.keywords or filters.customer or filters.supplier
    params: dict[str, str] = {
        "searchString": search_string,
        "morphology": "on",
        "pageNumber": str(page),
        "recordsPerPage": f"_{records_per_page}",
        "sortBy": "UPDATE_DATE",
        "sortDirection": "false",
    }
    if filters.include_fz44:
        params["fz44"] = "on"
    if filters.include_fz223:
        params["fz223"] = "on"
    for stage in filters.stages:
        params[stage] = "on"
    return SEARCH_URL + "?" + urllib.parse.urlencode(params)


def _filename_from_disposition(value: str) -> str:
    if not value:
        return ""
    parts = value.split(";")
    for part in parts:
        key, _, raw_value = part.strip().partition("=")
        if key.lower() in {"filename", "filename*"} and raw_value:
            return urllib.parse.unquote(raw_value.strip('"').split("''")[-1])
    return ""


def choose_download_path(target_dir: Path, preferred_name: str) -> Path:
    path = safe_child_path(target_dir, preferred_name, fallback="document")
    if not path.exists():
        return path
    if is_incomplete_or_error_file(path):
        path.unlink(missing_ok=True)
        return path
    return dedupe_path(path)


def temporary_download_path(target_dir: Path) -> Path:
    return target_dir / f".download-{uuid.uuid4().hex}.part"


def validate_download_bytes(data: bytes, url: str) -> None:
    if not data:
        raise RuntimeError(f"Downloaded empty response from {url}")
    if _looks_like_html(data[:512]):
        raise RuntimeError(f"Downloaded HTML page instead of a document from {url}")


def validate_downloaded_file(path: Path, url: str) -> None:
    if not path.exists():
        raise RuntimeError(f"Downloaded file was not created for {url}")
    if path.stat().st_size == 0:
        path.unlink(missing_ok=True)
        raise RuntimeError(f"Downloaded empty file from {url}")
    with path.open("rb") as file:
        head = file.read(512)
    if _looks_like_html(head):
        path.unlink(missing_ok=True)
        raise RuntimeError(f"Downloaded HTML page instead of a document from {url}")


def is_incomplete_or_error_file(path: Path) -> bool:
    if not path.exists() or not path.is_file():
        return False
    if path.stat().st_size == 0:
        return True
    with path.open("rb") as file:
        return _looks_like_html(file.read(512))


def _looks_like_html(data: bytes) -> bool:
    head = data.lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or b"<title>" in head[:200]
