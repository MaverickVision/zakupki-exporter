from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, Any

from .models import SearchFilters, keyword_queries


_HISTORY_LOCK = threading.Lock()
HISTORY_VERSION = 1
PURCHASE_NUMBER_FIELD = "Номер закупки"


def search_fingerprint(filters: SearchFilters) -> dict[str, object]:
    return {
        "keywords": "\n".join(_normalize(query) for query in keyword_queries(filters.keywords)),
        "customer": _normalize(filters.customer),
        "supplier": _normalize(filters.supplier),
        "include_fz44": bool(filters.include_fz44),
        "include_fz223": bool(filters.include_fz223),
        "stages": sorted({str(stage) for stage in filters.stages if stage}),
    }


def search_history_key(filters: SearchFilters) -> str:
    payload = json.dumps(search_fingerprint(filters), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class SearchHistory:
    def __init__(self, project_dir: Path) -> None:
        self.path = project_dir / "state" / "seen-purchases.json"

    def seen_numbers(self, filters: SearchFilters) -> set[str]:
        key = search_history_key(filters)
        with _HISTORY_LOCK:
            data = self._read()
            bucket = data.get("searches", {}).get(key, {})
            return {str(number) for number in bucket.get("numbers", []) if str(number).strip()}

    def mark_seen(self, filters: SearchFilters, entries: Iterable[Any]) -> tuple[int, int]:
        key = search_history_key(filters)
        fingerprint = search_fingerprint(filters)
        new_numbers = _entry_numbers(entries)
        if not new_numbers:
            return (0, len(self.seen_numbers(filters)))

        with _HISTORY_LOCK:
            data = self._read()
            searches = data.setdefault("searches", {})
            bucket = searches.setdefault(
                key,
                {
                    "fingerprint": fingerprint,
                    "numbers": [],
                    "created_at": _utc_now(),
                },
            )
            bucket["fingerprint"] = fingerprint
            existing = {str(number) for number in bucket.get("numbers", []) if str(number).strip()}
            before = len(existing)
            existing.update(new_numbers)
            bucket["numbers"] = sorted(existing)
            bucket["count"] = len(existing)
            bucket["updated_at"] = _utc_now()
            self._write(data)
            return (len(existing) - before, len(existing))

    def import_from_exports(self, filters: SearchFilters, base_dirs: Iterable[Path]) -> tuple[int, int]:
        numbers: set[str] = set()
        key = search_history_key(filters)
        visited_exports: set[Path] = set()
        for base_dir in base_dirs:
            exports_dir = Path(base_dir) / "exports"
            if not exports_dir.exists():
                continue
            for filters_path in exports_dir.glob("*/filters.json"):
                export_dir = filters_path.parent.resolve()
                if export_dir in visited_exports:
                    continue
                visited_exports.add(export_dir)
                if not _export_matches_key(filters_path, key):
                    continue
                numbers.update(_read_export_numbers(export_dir / "result.json"))
        return self.mark_seen(filters, numbers)

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": HISTORY_VERSION, "searches": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": HISTORY_VERSION, "searches": {}}
        if not isinstance(data, dict):
            return {"version": HISTORY_VERSION, "searches": {}}
        data.setdefault("version", HISTORY_VERSION)
        data.setdefault("searches", {})
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(self.path)


def _normalize(value: str) -> str:
    return " ".join(value.casefold().split())


def _entry_numbers(entries: Iterable[Any]) -> set[str]:
    numbers: set[str] = set()
    for entry in entries:
        number = getattr(entry, "number", entry)
        normalized = str(number or "").strip()
        if normalized:
            numbers.add(normalized)
    return numbers


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _export_matches_key(filters_path: Path, key: str) -> bool:
    try:
        payload = json.loads(filters_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    try:
        return search_history_key(SearchFilters.from_dict(payload)) == key
    except (TypeError, ValueError):
        return False


def _read_export_numbers(result_path: Path) -> set[str]:
    try:
        rows = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(rows, list):
        return set()
    numbers: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        number = row.get(PURCHASE_NUMBER_FIELD) or row.get("number")
        normalized = str(number or "").strip()
        if normalized:
            numbers.add(normalized)
    return numbers
