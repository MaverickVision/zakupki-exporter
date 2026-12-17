from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import re


def _bool_from_input(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"", "0", "false", "off", "no", "нет"}:
            return False
        if normalized in {"1", "true", "on", "yes", "да"}:
            return True
    return bool(value)


@dataclass(slots=True)
class SearchFilters:
    keywords: str = ""
    customer: str = ""
    supplier: str = ""
    include_fz44: bool = True
    include_fz223: bool = True
    stages: list[str] = field(default_factory=lambda: ["af", "pc"])
    max_results: int = 30
    retries: int = 4
    output_dir: str = ""
    skip_seen: bool = True
    search_mode: str = "continue"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SearchFilters":
        if data.get("search_mode", "continue") not in {"continue", "restart", "retry_errors"}:
            raise ValueError("Неизвестный режим поиска")
        max_results = int(data.get("max_results") or 30)
        max_results = max(1, min(max_results, 200))
        raw_retries = data.get("retries")
        retries = 4 if raw_retries in (None, "") else int(raw_retries)
        retries = max(1, min(retries, 10))
        stages = data.get("stages") or ["af", "pc"]
        if isinstance(stages, str):
            stages = [stages]
        return cls(
            keywords=str(data.get("keywords") or "").strip(),
            customer=str(data.get("customer") or "").strip(),
            supplier=str(data.get("supplier") or "").strip(),
            include_fz44=_bool_from_input(data.get("include_fz44"), True),
            include_fz223=_bool_from_input(data.get("include_fz223"), True),
            stages=[str(stage) for stage in stages if str(stage) in {"af", "ca", "pc", "pa"}],
            max_results=max_results,
            retries=retries,
            output_dir=str(data.get("output_dir") or "").strip(),
            skip_seen=_bool_from_input(data.get("skip_seen"), True),
            search_mode=data.get("search_mode", "continue"),
        )


@dataclass(slots=True)
class DocumentLink:
    url: str
    name: str
    source_page: str = ""
    section: str = ""


@dataclass(slots=True)
class PurchaseEntry:
    number: str = ""
    law: str = ""
    title: str = ""
    deadline: str = ""
    initial_price: str = ""
    final_price: str = ""
    customer: str = ""
    supplier: str = ""
    contact_person: str = ""
    status: str = ""
    common_url: str = ""
    docs_url: str = ""
    supplier_url: str = ""
    documents_folder: str = ""
    downloaded_documents: int = 0
    errors: list[str] = field(default_factory=list)
    document_links: list[DocumentLink] = field(default_factory=list)

    def to_row(self) -> dict[str, str | int]:
        return {
            "Номер закупки": self.number,
            "Закон": self.law,
            "Название": self.title,
            "Окончание подачи заявок": self.deadline,
            "Начальная цена": self.initial_price,
            "Итоговая цена": self.final_price,
            "Заказчик": self.customer,
            "Исполнитель": self.supplier,
            "Папка с документами": self.documents_folder,
            "Контактное лицо": self.contact_person,
            "Статус": self.status,
            "Документов скачано": self.downloaded_documents,
            "Ссылка на закупку": self.common_url,
            "Ошибки": "; ".join(self.errors),
        }


@dataclass(slots=True)
class ExportResult:
    export_dir: Path
    workbook_path: Path
    entries: list[PurchaseEntry]


def keyword_queries(value: str) -> list[str]:
    """Spaces stay inside a query; separators create independent searches."""
    result, seen = [], set()
    for part in re.split(r"[,;\n\r]+", value):
        query = " ".join(part.split())
        if query and query.casefold() not in seen:
            result.append(query)
            seen.add(query.casefold())
    return result or [""]
