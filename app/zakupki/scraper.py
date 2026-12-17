from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from pathlib import Path
from typing import Callable

from .client import ZakupkiClient, build_search_url, PausedError, CancelledError
from .state import StateStore, atomic_json, restore_entry
import time
from .exporter import create_export_dir, purchase_folder, write_export, write_metadata
from .history import SearchHistory
from .html_utils import clean_text
from .models import ExportResult, PurchaseEntry, SearchFilters, keyword_queries
from .parser import (
    parse_common_details,
    parse_document_links,
    parse_related_document_pages,
    parse_search_results,
    search_page_kind,
    parse_supplier_details,
)


ProgressCallback = Callable[[str], None]
DOCUMENT_DOWNLOAD_WORKERS = 2
MAX_SEARCH_PAGES = 50


def resolve_output_base(project_dir: Path, output_dir: str) -> Path:
    value = output_dir.strip()
    if not value:
        return project_dir / "exports"
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return project_dir / path


class ZakupkiScraper:
    def __init__(self, project_dir: Path, client: ZakupkiClient | None = None) -> None:
        self.project_dir = project_dir
        self.client = client or ZakupkiClient()

    def run(
        self,
        filters: SearchFilters,
        progress: ProgressCallback,
        cancel_event: threading.Event | None = None,
    ) -> ExportResult:
        cancel_event = cancel_event or threading.Event()
        self.client.cancel_event = cancel_event
        self.client.retries = filters.retries
        notify = getattr(self, "notify", lambda **values: None)
        self.client.on_wait = lambda timestamp: notify(status="waiting_retry" if timestamp else "running", next_retry_at=timestamp)
        self.client.on_progress = progress
        output_base = resolve_output_base(self.project_dir, filters.output_dir)
        export_dir = create_export_dir(output_base, filters)
        atomic_json(export_dir / "filters.json", asdict(filters))
        entries = []
        result = write_export(export_dir, entries)
        queries = keyword_queries(filters.keywords)
        notify(
            export_dir=str(export_dir),
            workbook_path=str(result.workbook_path),
            target_count=filters.max_results,
            queries_total=len(queries),
        )
        store = StateStore(self.project_dir)
        state = store.load(filters, output_base)
        if filters.search_mode == "restart":
            state.update(page=1, pending=[], excluded=[], exhausted=False, query_index=0)
        if len(queries) > 1 and not state.get("query_version"):
            state.update(page=1, query_index=0, exhausted=False, excluded=[])
        state["query_version"] = 1
        state.setdefault("query_index", 0)
        if state["query_index"] >= len(queries):
            state["query_index"] = 0
        retrying = filters.search_mode == "retry_errors"
        pending = list(state["errors"].values()) if retrying else state["pending"]
        completed, excluded = set(state["completed"]), set(state["excluded"])
        previous_total = len(completed | set(state["errors"].keys()))
        is_continuation = (
            filters.search_mode == "continue"
            and (previous_total > 0 or state["page"] > 1 or state["query_index"] > 0 or bool(pending))
        )
        notify(
            current_query_index=state["query_index"],
            current_query=queries[state["query_index"]],
            current_page=state["page"],
            previous_total=previous_total,
            topic_total=previous_total,
            is_continuation=is_continuation,
        )
        skipped, pages = 0, 0
        self.status, self.error, self.notice = "done", "", ""
        attempted = set()
        if retrying and not pending:
            self.status = "no_work"
            self.error = "Ошибок отдельных закупок нет. Для поиска выберите «Продолжить обход»."
        def save():
            state["completed"], state["excluded"] = sorted(completed), sorted(excluded)
            write_export(export_dir, entries)
            store.save(filters, state)
            topic_total = len(completed | set(state["errors"].keys()))
            notify(entries_count=len(entries), exported_count=sum(not e.errors for e in entries),
                   error_count=sum(bool(e.errors) for e in entries), skipped_count=skipped,
                   topic_total=topic_total,
                   current_page=state["page"], can_resume=bool(state["pending"] or not state["exhausted"] or state["errors"]))
        try:
            if state.get("next_retry_at", 0) > time.time():
                raise PausedError("ЕИС временно ограничивает запросы", state["next_retry_at"])
            state["next_retry_at"] = 0
            while len(entries) < filters.max_results:
                self.client.check_cancel() if isinstance(self.client, ZakupkiClient) else None
                if cancel_event.is_set():
                    raise CancelledError("Остановлено")
                if not pending:
                    if retrying or state["exhausted"] or pages >= MAX_SEARCH_PAGES:
                        break
                    page = state["page"]
                    current_query = queries[state["query_index"]]
                    notify(
                        current_page=page,
                        current_query_index=state["query_index"],
                        queries_total=len(queries),
                        current_query=current_query,
                    )
                    progress(f"Запрос {state['query_index'] + 1}/{len(queries)}: {current_query} · страница {page}")
                    try:
                        query_filters = replace(filters, keywords=queries[state["query_index"]])
                        html = self.client.fetch_text(build_search_url(query_filters, page))
                        found = parse_search_results(html)
                        if not found:
                            kind = search_page_kind(html)
                            if kind == "blocked":
                                raise PausedError("ЕИС требует проверку «Я не робот». Позиция сохранена; повторите позже.")
                            if kind != "empty":
                                diagnostic = export_dir / "search-response.html"
                                diagnostic.write_text(html, encoding="utf-8")
                                raise RuntimeError("ЕИС вернул неожиданную страницу вместо результатов поиска; ответ сохранён в search-response.html")
                    except (CancelledError, PausedError):
                        raise
                    except Exception as exc:
                        raise PausedError(str(exc)) from exc
                    pages += 1
                    if not found:
                        progress(f"Закупки по запросу «{queries[state['query_index']]}» закончились (страница {page})")
                        if state["query_index"] + 1 < len(queries):
                            state.update(query_index=state["query_index"] + 1, page=1)
                            store.save(filters, state)
                            continue
                        state["exhausted"] = True
                        progress("Все доступные закупки по заданным фильтрам закончились")
                        break
                    pending = [asdict(entry) for entry in found]
                    state["pending"] = pending
                    state["page"] = page + 1
                    store.save(filters, state)
                raw = pending[0]
                entry = restore_entry(raw)
                number = entry.number
                if not retrying and (number in attempted or (filters.skip_seen and number in completed) or number in excluded):
                    pending.pop(0)
                    skipped += 1
                    save()
                    continue
                entry.errors, entry.document_links, entry.downloaded_documents = [], [], 0
                try:
                    progress(f"Обработка закупки {number}")
                    self._enrich_entry(entry, progress)
                    if not entry.errors and not self._matches_post_filters(entry, filters):
                        excluded.add(number)
                        state["errors"].pop(number, None)
                        pending.pop(0)
                        skipped += 1
                        save()
                        continue
                    if entry.errors:
                        raise RuntimeError("; ".join(entry.errors))
                    folder = purchase_folder(export_dir, entry)
                    self._download_documents(entry, folder / "documents", progress, cancel_event)
                    if cancel_event.is_set():
                        raise CancelledError("Остановлено")
                    write_metadata(folder, entry)
                except (CancelledError, PausedError, OSError):
                    raise
                except Exception as exc:
                    if str(exc) not in entry.errors:
                        entry.errors.append(str(exc))
                    progress(f"Ошибка по {number}: {exc}")
                attempted.add(number)
                entries.append(entry)
                if entry.errors:
                    completed.discard(number)
                    state["errors"][number] = asdict(entry)
                else:
                    completed.add(number)
                    state["errors"].pop(number, None)
                pending.pop(0)
                save()
        except CancelledError:
            self.status = "cancelled"
        except PausedError as exc:
            self.status, self.error = "paused", str(exc)
            state["next_retry_at"] = exc.next_retry_at
            notify(next_retry_at=exc.next_retry_at)
            progress(str(exc))
        finally:
            save()
        if self.status == "done" and any(entry.errors for entry in entries):
            self.status = "done_with_errors"
        if self.status in {"done", "done_with_errors"}:
            if state["exhausted"]:
                if entries:
                    self.notice = f"Выгрузка завершена: все доступные закупки по заданным фильтрам закончились (обработано {len(entries)})."
                else:
                    self.notice = "Закупки по заданным фильтрам закончились (новых закупок не найдено)."
            elif len(entries) >= filters.max_results:
                self.notice = f"Достигнут лимит порции ({filters.max_results}). Нажмите «Продолжить», чтобы выгрузить следующие закупки."
        # Preserve compatibility with the original successful-number history.
        SearchHistory(self.project_dir).mark_seen(filters, [e for e in entries if not e.errors])
        return write_export(export_dir, entries)

    def _enrich_entry(self, entry: PurchaseEntry, progress: ProgressCallback) -> None:
        if entry.common_url:
            html = self.client.fetch_text(entry.common_url)
            details = parse_common_details(html)
            entry.status = details.get("status") or entry.status
            entry.contact_person = details.get("contact_person") or entry.contact_person
            entry.deadline = details.get("deadline") or entry.deadline
            entry.initial_price = details.get("initial_price") or entry.initial_price
            if not entry.customer:
                entry.customer = details.get("customer") or entry.customer

        status = entry.status.lower()
        has_result_stage = "заверш" in status or "контракт" in status or "договор" in status
        if entry.supplier_url and has_result_stage:
            try:
                html = self.client.fetch_text(entry.supplier_url)
                details = parse_supplier_details(html)
                entry.supplier = details.get("supplier") or entry.supplier
                entry.final_price = details.get("final_price") or entry.final_price
            except (PausedError, CancelledError, OSError):
                raise
            except Exception as exc:
                entry.errors.append(f"Не удалось получить исполнителя/итоговую цену: {exc}")
                progress(f"Нет данных результата по {entry.number}")

    def _download_documents(
        self,
        entry: PurchaseEntry,
        documents_dir: Path,
        progress: ProgressCallback,
        cancel_event: threading.Event,
    ) -> None:
        if not entry.docs_url:
            entry.errors.append("Не найдена ссылка на раздел документов")
            return

        page_urls = [entry.docs_url]
        pages_seen = set(page_urls)
        try:
            docs_html = self.client.fetch_text(entry.docs_url)
            for related_url in parse_related_document_pages(docs_html):
                if related_url not in pages_seen:
                    pages_seen.add(related_url)
                    page_urls.append(related_url)
            entry.document_links.extend(parse_document_links(docs_html, entry.docs_url))
        except (PausedError, CancelledError, OSError):
            raise
        except Exception as exc:
            entry.errors.append(f"Не удалось открыть раздел документов: {exc}")
            return

        for page_url in page_urls[1:]:
            if cancel_event.is_set():
                return
            try:
                page_html = self.client.fetch_text(page_url)
                entry.document_links.extend(parse_document_links(page_html, page_url))
            except (PausedError, CancelledError, OSError):
                raise
            except Exception as exc:
                entry.errors.append(f"Не удалось открыть связанную страницу документов {page_url}: {exc}")

        unique_links = []
        seen_urls = set()
        for link in entry.document_links:
            if link.url in seen_urls:
                continue
            seen_urls.add(link.url)
            unique_links.append(link)
        entry.document_links = unique_links

        download_plan = _unique_download_names(entry.document_links)
        total_files = len(download_plan)
        if total_files:
            progress(f"{entry.number}: скачивание документов (0/{total_files})…")
        if total_files <= 1:
            for idx, (link, name) in enumerate(download_plan, start=1):
                if cancel_event.is_set():
                    return
                try:
                    self.client.download_file(link.url, documents_dir, name)
                    entry.downloaded_documents += 1
                    progress(f"{entry.number}: скачивание документов ({idx}/{total_files})…")
                except (PausedError, CancelledError, OSError):
                    raise
                except Exception as exc:
                    entry.errors.append(f"Не скачан файл {name}: {exc}")
        else:
            workers = min(DOCUMENT_DOWNLOAD_WORKERS, total_files)
            retries = getattr(self.client, "retries", 4)
            completed_files = 0
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(
                        _download_one_document,
                        link.url,
                        documents_dir,
                        name,
                        cancel_event,
                        self.client.on_wait,
                        retries,
                        progress,
                    ): (link, name)
                    for link, name in download_plan
                    if not cancel_event.is_set()
                }
                for future in as_completed(futures):
                    link, name = futures[future]
                    if cancel_event.is_set():
                        return
                    completed_files += 1
                    try:
                        future.result()
                        entry.downloaded_documents += 1
                    except (PausedError, CancelledError, OSError):
                        raise
                    except Exception as exc:
                        entry.errors.append(f"Не скачан файл {name}: {exc}")
                    progress(f"{entry.number}: скачивание документов ({completed_files}/{total_files})…")
        progress(f"{entry.number}: скачано документов {entry.downloaded_documents}")

    def _matches_post_filters(self, entry: PurchaseEntry, filters: SearchFilters) -> bool:
        if filters.customer and filters.customer.lower() not in clean_text(entry.customer).lower():
            return False
        if filters.supplier and filters.supplier.lower() not in clean_text(entry.supplier).lower():
            return False
        return True


def _download_one_document(
    url: str,
    documents_dir: Path,
    name: str,
    cancel_event=None,
    on_wait=None,
    retries: int = 4,
    on_progress=None,
) -> Path:
    client = ZakupkiClient(delay_seconds=0.05, timeout_seconds=90, retries=retries, prefer_curl=True)
    client.cancel_event = cancel_event or threading.Event()
    client.on_wait = on_wait or (lambda timestamp: None)
    client.on_progress = on_progress or (lambda message: None)
    return client.download_file(url, documents_dir, name)


def _unique_download_names(document_links):
    planned = []
    seen: dict[str, int] = {}
    for link in document_links:
        name = link.name or "document"
        key = name.casefold()
        count = seen.get(key, 0) + 1
        seen[key] = count
        if count > 1:
            path = Path(name)
            suffix = path.suffix
            stem = name[: -len(suffix)] if suffix else name
            name = f"{stem} ({count}){suffix}"
        planned.append((link, name))
    return planned
