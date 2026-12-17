from __future__ import annotations

import argparse
import json
import mimetypes
import os
import socket
import threading
import time
import uuid
import webbrowser
from dataclasses import dataclass, field, asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .zakupki.models import ExportResult, SearchFilters, keyword_queries
from .zakupki.scraper import ZakupkiScraper, resolve_output_base
from .zakupki.state import StateStore
from .zakupki.history import search_history_key
from .folders import select_folder, list_folders
from .zakupki.exporter import topic_directory


PROJECT_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_DIR / "web"


@dataclass
class Job:
    id: str
    filters: SearchFilters
    status: str = "running"
    logs: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    export_dir: str = ""
    workbook_path: str = ""
    entries_count: int = 0
    error: str = ""
    notice: str = ""
    exported_count: int = 0
    error_count: int = 0
    skipped_count: int = 0
    current_page: int = 1
    current_query_index: int = 0
    queries_total: int = 1
    current_query: str = ""
    current_step: str = ""
    target_count: int = 30
    previous_total: int = 0
    topic_total: int = 0
    is_continuation: bool = False
    next_retry_at: float = 0
    can_resume: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def log(self, message: str) -> None:
        self.updated_at = time.time()
        self.current_step = message
        self.logs.append(message)
        self.logs = self.logs[-250:]

    def to_dict(self) -> dict[str, Any]:
        return {
            "filters": asdict(self.filters),
            "exported_count": self.exported_count,
            "error_count": self.error_count,
            "skipped_count": self.skipped_count,
            "current_page": self.current_page,
            "current_query_index": self.current_query_index,
            "queries_total": self.queries_total,
            "current_query": self.current_query,
            "current_step": self.current_step,
            "target_count": self.target_count,
            "previous_total": self.previous_total,
            "topic_total": self.topic_total,
            "is_continuation": self.is_continuation,
            "next_retry_at": self.next_retry_at,
            "can_resume": self.can_resume,
            "id": self.id,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "export_dir": self.export_dir,
            "workbook_path": self.workbook_path,
            "entries_count": self.entries_count,
            "error": self.error,
            "notice": self.notice,
            "logs": self.logs,
        }


class JobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, filters: SearchFilters) -> Job:
        queries = keyword_queries(filters.keywords)
        job = Job(
            id=uuid.uuid4().hex[:12],
            filters=filters,
            queries_total=len(queries),
            current_query=queries[0] if queries else "",
            target_count=filters.max_results,
        )
        with self._lock:
            if any(j.status in {"running", "waiting_retry"} and search_history_key(j.filters) == search_history_key(filters) for j in self._jobs.values()):
                raise ValueError("Обход с этими фильтрами уже выполняется")
            self._jobs[job.id] = job
        thread = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        thread.start()
        return job

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [job.to_dict() for job in sorted(self._jobs.values(), key=lambda item: item.created_at, reverse=True)]

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def _run_job(self, job: Job) -> None:
        scraper = ZakupkiScraper(PROJECT_DIR)
        def notify(**values):
            with self._lock:
                for key, value in values.items():
                    setattr(job, key, value)
                job.updated_at = time.time()
        scraper.notify = notify
        job.log("Задача запущена")
        try:
            result: ExportResult = scraper.run(job.filters, job.log, job.cancel_event)
            job.export_dir = str(result.export_dir)
            job.workbook_path = str(result.workbook_path)
            job.entries_count = len(result.entries)
            job.status = scraper.status
            job.error = scraper.error
            job.notice = getattr(scraper, "notice", "")
        except Exception as exc:
            job.error = str(exc)
            job.status = "error"
            job.log(f"Критическая ошибка: {exc}")
        finally:
            job.updated_at = time.time()


JOB_STORE = JobStore()


class Handler(BaseHTTPRequestHandler):
    server_version = "ZakupkiExporter/0.1"

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/settings":
            self._send_json(StateStore(PROJECT_DIR).settings())
            return
        if self.path == "/api/jobs":
            self._send_json({"jobs": JOB_STORE.list()})
            return
        if self.path.startswith("/api/jobs/"):
            job_id = self.path.rsplit("/", 1)[-1]
            job = JOB_STORE.get(job_id)
            if not job:
                self._send_json({"error": "job not found"}, HTTPStatus.NOT_FOUND)
                return
            self._send_json(job.to_dict())
            return
        self._serve_static()

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._post()
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def _post(self) -> None:
        if self.path == "/api/list-folders":
            payload = self._read_json()
            self._send_json(list_folders(str(payload.get("path", ""))))
            return
        if self.path == "/api/select-folder":
            payload = self._read_json()
            self._send_json({"path": select_folder(str(payload.get("path", "")))})
            return
        if self.path == "/api/settings":
            filters = SearchFilters.from_dict(self._read_json())
            self._send_json(StateStore(PROJECT_DIR).settings(asdict(filters)))
            return
        if self.path == "/api/search-state":
            filters = SearchFilters.from_dict(self._read_json())
            output = resolve_output_base(PROJECT_DIR, filters.output_dir)
            state = StateStore(PROJECT_DIR).load(filters, output)
            queries = keyword_queries(filters.keywords)
            self._send_json({"page": state["page"], "query_index": state.get("query_index", 0), "queries_total": len(queries), "pending": len(state["pending"]), "errors": len(state["errors"]), "exhausted": state["exhausted"], "output_root": str(output.resolve()), "topic_dir": str(topic_directory(output, filters).resolve())})
            return
        if self.path == "/api/jobs":
            payload = self._read_json()
            filters = SearchFilters.from_dict(payload)
            StateStore(PROJECT_DIR).settings(asdict(filters))
            job = JOB_STORE.start(filters)
            self._send_json(job.to_dict(), HTTPStatus.CREATED)
            return
        if self.path.startswith("/api/jobs/") and self.path.endswith("/cancel"):
            job_id = self.path.split("/")[-2]
            job = JOB_STORE.get(job_id)
            if not job:
                self._send_json({"error": "job not found"}, HTTPStatus.NOT_FOUND)
                return
            job.cancel_event.set()
            job.log("Запрошена остановка")
            self._send_json(job.to_dict())
            return
        if self.path.startswith("/api/jobs/") and self.path.endswith("/open-output"):
            job_id = self.path.split("/")[-2]
            job = JOB_STORE.get(job_id)
            if not job or not job.export_dir:
                self._send_json({"error": "output folder not ready"}, HTTPStatus.NOT_FOUND)
                return
            _open_folder(Path(job.export_dir))
            self._send_json({"ok": True})
            return
        self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _serve_static(self) -> None:
        if self.path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.end_headers()
            return
        relative = "index.html" if self.path in {"/", ""} else self.path.lstrip("/")
        path = (WEB_DIR / relative).resolve()
        if not str(path).startswith(str(WEB_DIR.resolve())) or not path.exists() or not path.is_file():
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if not length:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _open_folder(path: Path) -> None:
    resolved = path.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise FileNotFoundError(str(resolved))
    if os.name == "nt":
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    else:
        raise RuntimeError("Opening folders is only implemented for Windows")


def find_available_port(host: str, preferred_port: int) -> int:
    for port in range(preferred_port, 65536):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
            try:
                candidate.bind((host, port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"No free TCP port found starting from {preferred_port}")


def run(host: str, port: int, open_browser: bool = False, auto_port: bool = False) -> None:
    actual_port = find_available_port(host, port) if auto_port else port
    server = ThreadingHTTPServer((host, actual_port), Handler)
    browser_host = "127.0.0.1" if host in {"0.0.0.0", ""} else host
    url = f"http://{browser_host}:{actual_port}"
    print(f"Zakupki Exporter: {url}", flush=True)
    print(f"Project directory: {PROJECT_DIR}")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Local zakupki.gov.ru exporter")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--auto-port", action="store_true")
    args = parser.parse_args()
    run(args.host, args.port, open_browser=args.open_browser, auto_port=args.auto_port)


if __name__ == "__main__":
    main()
