from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from .client import ZakupkiClient, build_search_url
from .exporter import create_export_dir, purchase_folder, write_export, write_metadata
from .history import SearchHistory
from .html_utils import clean_text
from .models import ExportResult, PurchaseEntry, SearchFilters
from .parser import (
    parse_common_details,
    parse_document_links,
    parse_related_document_pages,
    parse_search_results,
    parse_supplier_details,
)


ProgressCallback = Callable[[str], None]
DOCUMENT_DOWNLOAD_WORKERS = 4
MAX_SEARCH_PAGES = 50


def resolve_output_base(project_dir: Path, output_dir: str) -> Path:
    value = output_dir.strip()
    if not value:
        return project_dir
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
        output_base = resolve_output_base(self.project_dir, filters.output_dir)
        export_dir = create_export_dir(output_base)
        progress(f"Папка выгрузки: {export_dir}")

        history = SearchHistory(self.project_dir)
        seen_numbers: set[str] = set()
        if filters.skip_seen:
            try:
                import_bases = [self.project_dir]
                if output_base.resolve() != self.project_dir.resolve():
                    import_bases.append(output_base)
                imported_count, _ = history.import_from_exports(filters, import_bases)
                if imported_count:
                    progress(f"История дублей пополнена из старых выгрузок: {imported_count}")
                seen_numbers = history.seen_numbers(filters)
                if seen_numbers:
                    progress(f"История дублей: уже выгружено {len(seen_numbers)} закупок для этих фильтров")
            except Exception as exc:
                progress(f"Не удалось прочитать историю дублей, запуск продолжится без нее: {exc}")

        entries: list[PurchaseEntry] = []
        page = 1
        while len(entries) < filters.max_results and page <= MAX_SEARCH_PAGES and not cancel_event.is_set():
            url = build_search_url(filters, page)
            progress(f"Загрузка страницы поиска {page}")
            html = self.client.fetch_text(url)
            found = parse_search_results(html)
            if not found:
                progress("Поиск больше не вернул карточек")
                break

            for entry in found:
                if cancel_event.is_set() or len(entries) >= filters.max_results:
                    break
                number = entry.number.strip()
                if filters.skip_seen and number and number in seen_numbers:
                    progress(f"Пропуск дубля {number}: уже выгружалась по этим фильтрам")
                    continue
                progress(f"Обработка закупки {entry.number}")
                try:
                    self._enrich_entry(entry, progress)
                    if not self._matches_post_filters(entry, filters):
                        progress(f"Пропуск {entry.number}: не прошла фильтры заказчика/исполнителя")
                        continue
                    folder = purchase_folder(export_dir, entry)
                    self._download_documents(entry, folder / "documents", progress, cancel_event)
                    write_metadata(folder, entry)
                except Exception as exc:  # Keep batch export useful even when one purchase fails.
                    entry.errors.append(str(exc))
                    progress(f"Ошибка по {entry.number}: {exc}")
                entries.append(entry)
                if filters.skip_seen and number:
                    seen_numbers.add(number)

            page += 1

        result = write_export(export_dir, entries)
        if page > MAX_SEARCH_PAGES and len(entries) < filters.max_results and not cancel_event.is_set():
            progress(f"Достигнут лимит просмотра страниц ({MAX_SEARCH_PAGES}); новых закупок найдено: {len(entries)}")
        if filters.skip_seen and entries and not cancel_event.is_set():
            try:
                added_count, total_count = history.mark_seen(filters, entries)
                progress(f"История дублей обновлена: новых {added_count}, всего {total_count}")
            except Exception as exc:
                progress(f"Не удалось обновить историю дублей: {exc}")
        (export_dir / "filters.json").write_text(
            json.dumps(asdict(filters), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        progress(f"Готово: {result.workbook_path}")
        return result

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
        except Exception as exc:
            entry.errors.append(f"Не удалось открыть раздел документов: {exc}")
            return

        for page_url in page_urls[1:]:
            if cancel_event.is_set():
                return
            try:
                page_html = self.client.fetch_text(page_url)
                entry.document_links.extend(parse_document_links(page_html, page_url))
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
        if len(download_plan) <= 1:
            for link, name in download_plan:
                if cancel_event.is_set():
                    return
                try:
                    self.client.download_file(link.url, documents_dir, name)
                    entry.downloaded_documents += 1
                except Exception as exc:
                    entry.errors.append(f"Не скачан файл {name}: {exc}")
        else:
            workers = min(DOCUMENT_DOWNLOAD_WORKERS, len(download_plan))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(_download_one_document, link.url, documents_dir, name): (link, name)
                    for link, name in download_plan
                    if not cancel_event.is_set()
                }
                for future in as_completed(futures):
                    link, name = futures[future]
                    if cancel_event.is_set():
                        return
                    try:
                        future.result()
                        entry.downloaded_documents += 1
                    except Exception as exc:
                        entry.errors.append(f"Не скачан файл {name}: {exc}")
        progress(f"{entry.number}: скачано документов {entry.downloaded_documents}")

    def _matches_post_filters(self, entry: PurchaseEntry, filters: SearchFilters) -> bool:
        if filters.customer and filters.customer.lower() not in clean_text(entry.customer).lower():
            return False
        if filters.supplier and filters.supplier.lower() not in clean_text(entry.supplier).lower():
            return False
        return True


def _download_one_document(url: str, documents_dir: Path, name: str) -> Path:
    client = ZakupkiClient(delay_seconds=0.05, timeout_seconds=90, retries=2, prefer_curl=True)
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
