from __future__ import annotations

import subprocess
import threading
import tempfile
from email.parser import Parser
from email.utils import parsedate_to_datetime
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


class PausedError(RuntimeError):
    def __init__(self, message, next_retry_at=0):
        super().__init__(message)
        self.next_retry_at = next_retry_at

class CancelledError(RuntimeError):
    pass

class RequestGate:
    def __init__(self):
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(2)
        self.next_start = 0
        self.cooldown = 0

    def acquire(self, client):
        while not self.slots.acquire(timeout=0.1):
            client.check_cancel()
        try:
            while True:
                client.check_cancel()
                with self.lock:
                    delay = max(self.next_start, self.cooldown) - time.time()
                    if delay <= 0:
                        self.next_start = time.time() + 1
                        return
                client.wait_delay(delay)
        except BaseException:
            self.slots.release()
            raise

GATE = RequestGate()

def retry_delay(value, fallback):
    try:
        return max(0, float(value))
    except (TypeError, ValueError):
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return fallback

class ZakupkiClient:
    def __init__(self, delay_seconds=1, timeout_seconds=45, retries=4, prefer_curl=True):
        self.timeout_seconds = timeout_seconds
        self.retries = retries
        self.prefer_curl = prefer_curl
        self.cancel_event = threading.Event()
        self.on_wait = lambda timestamp: None
        self.on_progress = lambda message: None
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.waited = 0
        self.browser_mode = False

    def check_cancel(self):
        if self.cancel_event.is_set():
            raise CancelledError("Остановлено пользователем")

    def wait_delay(self, delay):
        if self.waited + delay > 120:
            raise PausedError("Ожидание ЕИС превышает 120 секунд", time.time() + delay)
        self.on_wait(time.time() + delay)
        started = time.monotonic()
        if self.cancel_event.wait(delay):
            raise CancelledError("Остановлено пользователем")
        self.waited += time.monotonic() - started
        self.on_wait(0)

    def fetch_text(self, url):
        from . import browser
        if self.browser_mode or browser.active:
            data, headers = browser.fetch(url, self, html=True)
            return data.decode('utf-8', errors='replace')
        data, headers = self.fetch_bytes(url)
        markup = data.decode(headers.get_content_charset() or "utf-8", errors="replace")
        from .parser import search_page_kind
        if search_page_kind(markup) == "blocked":
            from . import browser
            self.browser_mode = True
            data, headers = browser.fetch(url, self, html=True)
            return data.decode(headers.get_content_charset() or 'utf-8', errors='replace')
        return markup

    def fetch_bytes(self, url):
        from . import browser
        if self.browser_mode or browser.active:
            return browser.fetch(url, self)
        self.waited = 0
        for attempt in range(self.retries):
            self.check_cancel()
            GATE.acquire(self)
            try:
                if self.prefer_curl:
                    try:
                        return self._fetch_bytes_with_curl(url)
                    except FileNotFoundError:
                        self.prefer_curl = False
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
                with self.opener.open(request, timeout=self.timeout_seconds) as response:
                    return response.read(), response.headers
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and not 500 <= exc.code <= 599:
                    raise RuntimeError(f"ЕИС: HTTP {exc.code}") from exc
                delay = retry_delay(exc.headers.get("Retry-After"), 15 * 2 ** attempt)
                reason = f"ЕИС: HTTP {exc.code}"
                limited = exc.code == 429
                if limited:
                    with GATE.lock:
                        GATE.cooldown = max(GATE.cooldown, time.time() + delay)
            except (urllib.error.URLError, TimeoutError, subprocess.CalledProcessError) as exc:
                delay, reason, limited = 15 * 2 ** attempt, "Сетевая ошибка при обращении к ЕИС", False
            finally:
                GATE.slots.release()
            if attempt + 1 == self.retries:
                if limited:
                    raise PausedError(reason, time.time() + delay)
                raise RuntimeError(reason)
            self.on_progress(f"{reason}, повтор {attempt + 2}/{self.retries} через {int(round(delay))} сек…")
            self.wait_delay(delay)
        raise RuntimeError("Не удалось загрузить данные")

    def _fetch_bytes_with_curl(self, url):
        # Separate header file preserves redirect/final headers without mixing binary data.
        with tempfile.TemporaryDirectory() as directory:
            header_path = Path(directory) / "headers"
            result = subprocess.run(["curl.exe", "-L", "--silent", "--show-error",
                "--max-time", str(self.timeout_seconds), "-A", USER_AGENT,
                "-D", str(header_path), url], check=True, capture_output=True)
            raw = header_path.read_text(encoding="iso-8859-1")
            blocks = [block for block in raw.split("\n\n") if block.startswith("HTTP/")]
            if not blocks:
                raise urllib.error.URLError("Нет HTTP-заголовков")
            lines = blocks[-1].splitlines()
            status = int(lines[0].split()[1])
            headers = Parser().parsestr("\n".join(lines[1:]))
            if status >= 400:
                raise urllib.error.HTTPError(url, status, "", headers, None)
            return result.stdout, headers

    def download_file(self, url, target_dir, preferred_name):
        target_dir.mkdir(parents=True, exist_ok=True)
        target = safe_child_path(target_dir, preferred_name, fallback="document")
        data, headers = self.fetch_bytes(url)
        validate_download_bytes(data, url)
        temp = temporary_download_path(target_dir)
        try:
            temp.write_bytes(data)
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
        return target

    def _download_file_with_curl(self, url, path):
        # Compatibility wrapper; all production downloads use the shared retry policy.
        temp = temporary_download_path(path.parent)
        try:
            subprocess.run(["curl.exe", "-L", "--fail", "--silent", "--max-time",
                str(self.timeout_seconds), "-o", str(temp), url], check=True, capture_output=True)
            validate_downloaded_file(temp, url)
            temp.replace(path)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("Ошибка скачивания документа") from exc
        finally:
            temp.unlink(missing_ok=True)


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
