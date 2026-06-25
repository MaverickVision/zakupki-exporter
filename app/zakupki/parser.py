from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urlparse

from .html_utils import (
    BASE_URL,
    basename_from_url,
    clean_text,
    extract_anchors,
    normalize_url,
    token_after,
    visible_text,
    visible_tokens,
)
from .models import DocumentLink, PurchaseEntry


def parse_search_results(markup: str, base_url: str = BASE_URL) -> list[PurchaseEntry]:
    blocks = re.split(r'<div\s+class="search-registry-entry-block[^"]*"', markup or "")
    entries: list[PurchaseEntry] = []
    for block in blocks[1:]:
        entry = parse_search_block(block, base_url)
        if entry.number:
            entries.append(entry)
    return entries


def parse_search_block(block: str, base_url: str = BASE_URL) -> PurchaseEntry:
    tokens = visible_tokens(block)
    text = "\n".join(tokens)
    anchors = extract_anchors(block, base_url)
    hrefs = [anchor.href for anchor in anchors]

    number = _first_match(text, r"№\s*([0-9]{10,})")
    if not number:
        number = _first_match(" ".join(hrefs), r"(?:regNumber|purchaseNoticeNumber)=([0-9]{10,})")

    law = "223-ФЗ" if "223-ФЗ" in text[:1200] else "44-ФЗ" if "44-ФЗ" in text[:1200] else ""
    common_url = next((href for href in hrefs if "common-info.html" in href), "")
    docs_url = next((href for href in hrefs if "documents.html" in href), "")
    if not common_url:
        common_url = derive_common_url(docs_url, number)
    if common_url and law == "44-ФЗ":
        docs_url = common_url.replace("common-info.html", "documents.html")

    title = _registry_body_value(block, "Объект закупки") or token_after(tokens, ["Объект закупки"])
    if not title:
        title = _registry_body_value(block, "Наименование закупки") or token_after(tokens, ["Наименование закупки", "Предмет договора"])
    customer = _registry_body_anchor(block, ["Заказчик", "Организация, осуществляющая"]) or token_after(tokens, ["Заказчик", "Организация, осуществляющая"])
    initial_price = _price_block_value(block) or _first_match(text, r"Начальная(?:\s+\([^)]+\))?\s+цена\s*\n?([0-9][0-9\s.,]+)")
    deadline = _data_block_value(block, "Окончание подачи заявок") or token_after(tokens, ["Окончание подачи заявок", "Дата и время окончания срока подачи заявок"])
    status = _extract_status(tokens)

    entry = PurchaseEntry(
        number=number,
        law=law,
        title=title,
        deadline=deadline,
        initial_price=clean_text(initial_price),
        customer=customer,
        status=status,
        common_url=common_url,
        docs_url=docs_url,
    )
    entry.supplier_url = derive_supplier_url(entry)
    return entry


def derive_common_url(docs_url: str, number: str) -> str:
    if not docs_url:
        return ""
    if "/notice223/documents.html" in docs_url:
        params = parse_qs(urlparse(docs_url).query)
        notice_guid = (params.get("noticeGuid") or [""])[0]
        return normalize_url(
            "/epz/order/notice/notice223/common-info.html?"
            + urlencode({"noticeGuid": notice_guid, "regNumber": number})
        )
    return docs_url.replace("documents.html", "common-info.html")


def derive_supplier_url(entry: PurchaseEntry) -> str:
    if entry.law == "44-ФЗ" and entry.common_url:
        return entry.common_url.replace("common-info.html", "supplier-results.html")
    if entry.law == "223-ФЗ" and entry.number:
        return normalize_url(f"/epz/order/notice/notice223/contract-info.html?purchaseNoticeNumber={entry.number}")
    return ""


def parse_common_details(markup: str) -> dict[str, str]:
    tokens = visible_tokens(markup)
    text = visible_text(markup)
    return {
        "status": _extract_status(tokens),
        "contact_person": token_after(tokens, ["Ответственное должностное лицо", "Контактное лицо"]),
        "deadline": token_after(
            tokens,
            [
                "Дата и время окончания срока подачи заявок",
                "Окончание подачи заявок",
            ],
        ),
        "initial_price": _first_match(
            text,
            r"Начальная(?:\s+\([^)]+\))?\s+цена(?:\s+контракта)?\s*\n?([0-9][0-9\s.,]+)",
        ),
        "customer": token_after(tokens, ["Заказчик"]),
    }


def parse_supplier_details(markup: str) -> dict[str, str]:
    tokens = visible_tokens(markup)
    text = visible_text(markup)
    supplier = token_after(
        tokens,
        [
            "Участники, с которыми планируется заключить контракт",
            "Победитель",
            "Поставщик",
            "Исполнитель",
        ],
        max_scan=20,
    )
    final_price = _first_match(
        text,
        r"(?:Предложения участников|Цена контракта|Итоговая цена)[^\n]*\n([0-9][0-9\s.,]+)",
    )
    supplier = "" if supplier.lower() in {"заказчикам", "поставщикам", "личный кабинет участника закупок"} else supplier
    return {"supplier": supplier, "final_price": clean_text(final_price)}


def parse_document_links(markup: str, source_page: str = "", base_url: str = BASE_URL) -> list[DocumentLink]:
    links: list[DocumentLink] = []
    seen: set[str] = set()
    for anchor in extract_anchors(markup, base_url):
        if "/download/" not in anchor.href:
            continue
        name = (
            anchor.attrs.get("title")
            or _tooltip_name(anchor.attrs.get("data-tooltip", ""))
            or anchor.text
            or basename_from_url(anchor.href)
        )
        name = clean_text(name)
        if anchor.href in seen:
            continue
        seen.add(anchor.href)
        links.append(DocumentLink(url=anchor.href, name=name, source_page=source_page))
    return links


def parse_related_document_pages(markup: str, base_url: str = BASE_URL) -> list[str]:
    wanted = ("documents.html", "changes-and-explanations.html", "protocols.html", "contract-info.html", "supplier-results.html")
    pages: list[str] = []
    seen: set[str] = set()
    for anchor in extract_anchors(markup, base_url):
        if not any(part in anchor.href for part in wanted):
            continue
        if anchor.href in seen:
            continue
        seen.add(anchor.href)
        pages.append(anchor.href)
    return pages


def _tooltip_name(value: str) -> str:
    match = re.search(r"custom-tooltiptext['\"]?>(.*?)</span>", value or "", re.I | re.S)
    return clean_text(match.group(1)) if match else clean_text(value)


def _registry_body_value(block: str, label: str) -> str:
    pattern = (
        r'<div[^>]*class="[^"]*registry-entry__body-title[^"]*"[^>]*>\s*'
        + re.escape(label)
        + r"\s*</div>\s*"
        r'<div[^>]*class="[^"]*registry-entry__body-value[^"]*"[^>]*>(.*?)</div>'
    )
    return _clean_inline_markup(_first_match_raw(block, pattern))


def _registry_body_anchor(block: str, labels: list[str]) -> str:
    label_pattern = "|".join(re.escape(label) for label in labels)
    pattern = (
        r'<div[^>]*class="[^"]*registry-entry__body-title[^"]*"[^>]*>\s*(?:'
        + label_pattern
        + r")\s*</div>.*?<a[^>]*>(.*?)</a>"
    )
    return _clean_inline_markup(_first_match_raw(block, pattern))


def _data_block_value(block: str, label: str) -> str:
    pattern = (
        r'<div[^>]*class="[^"]*data-block__title[^"]*"[^>]*>\s*'
        + re.escape(label)
        + r"\s*</div>\s*"
        r'<div[^>]*class="[^"]*data-block__value[^"]*"[^>]*>(.*?)</div>'
    )
    return _clean_inline_markup(_first_match_raw(block, pattern))


def _price_block_value(block: str) -> str:
    return _clean_inline_markup(
        _first_match_raw(block, r'<div[^>]*class="[^"]*price-block__value[^"]*"[^>]*>(.*?)</div>')
    )


def _clean_inline_markup(value: str) -> str:
    value = re.sub(r"</?(span|em|strong|mark)[^>]*>", "", value or "", flags=re.I)
    return clean_text(value)


def _extract_status(tokens: list[str]) -> str:
    known = [
        "Подача заявок",
        "Работа комиссии",
        "Закупка завершена",
        "Закупка отменена",
        "Определение поставщика завершено",
    ]
    for token in tokens[:80]:
        for status in known:
            if status.lower() in token.lower():
                return status
    return ""


def _first_match(text: str, pattern: str) -> str:
    match = re.search(pattern, text or "", re.I | re.S)
    return clean_text(match.group(1)) if match else ""


def _first_match_raw(text: str, pattern: str) -> str:
    match = re.search(pattern, text or "", re.I | re.S)
    return match.group(1) if match else ""
