from __future__ import annotations

import json
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from xml.sax.saxutils import escape

from .html_utils import MAX_SAFE_WINDOWS_PATH, sanitize_filename
from .models import ExportResult, PurchaseEntry, SearchFilters
from .history import search_fingerprint, search_history_key


HEADERS = [
    "Номер закупки",
    "Закон",
    "Название",
    "Окончание подачи заявок",
    "Начальная цена",
    "Итоговая цена",
    "Заказчик",
    "Исполнитель",
    "Папка с документами",
    "Контактное лицо",
    "Статус",
    "Документов скачано",
    "Ссылка на закупку",
    "Ошибки",
]


def topic_directory(base_dir: Path, filters: SearchFilters) -> Path:
    """Resolve a stable topic folder without creating it (also used by preview)."""
    stored = base_dir / "filters.json"
    if stored.is_file():
        data = json.loads(stored.read_text(encoding="utf-8"))
        if search_history_key(SearchFilters.from_dict(data)) == search_history_key(filters):
            return base_dir
    fingerprint = search_fingerprint(filters)
    label = fingerprint["keywords"] or fingerprint["customer"] or fingerprint["supplier"] or "все закупки"
    name = sanitize_filename(label, fallback="закупки", max_length=40)
    return base_dir / (name + "-" + search_history_key(filters)[:12])


def create_export_dir(base_dir: Path, filters: SearchFilters | None = None) -> Path:
    filters = filters or SearchFilters()
    export_dir = topic_directory(base_dir, filters)
    export_dir.mkdir(parents=True, exist_ok=True)
    # Bring older matching reports into the topic index once. Documents remain
    # at their original paths: never move or delete existing user exports.
    if not (export_dir / "result.json").exists():
        rows = {}
        for source in sorted(base_dir.glob("*/filters.json")):
            if source.parent == export_dir:
                continue
            try:
                old_filters = SearchFilters.from_dict(json.loads(source.read_text(encoding="utf-8")))
                if search_history_key(old_filters) != search_history_key(filters):
                    continue
                for row in _read_rows(source.parent / "result.json"):
                    number = str(row.get("Номер закупки", ""))
                    if number and (number not in rows or not row.get("Ошибки")):
                        rows[number] = row
            except (OSError, ValueError, TypeError):
                continue
        if rows:
            from .state import atomic_json
            atomic_json(export_dir / "result.json", list(rows.values()))
    return export_dir


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Некорректный существующий отчёт; файл оставлен без изменений")
    return rows


def purchase_folder(export_dir: Path, entry: PurchaseEntry) -> Path:
    folder_budget = MAX_SAFE_WINDOWS_PATH - len(str(export_dir)) - len("\\documents") - 100
    folder_name = sanitize_filename(
        f"{entry.number} - {entry.title}",
        fallback=entry.number or "purchase",
        max_length=max(48, min(84, folder_budget)),
    )
    # A repeated purchase (including a changed title) uses its existing folder.
    prefix = sanitize_filename(entry.number, fallback="purchase") + " - "
    existing = sorted(child for child in export_dir.iterdir()
                      if entry.number and child.is_dir() and child.name.startswith(prefix))
    folder = existing[0] if existing else export_dir / folder_name
    (folder / "documents").mkdir(parents=True, exist_ok=True)
    entry.documents_folder = str(folder)
    return folder


def write_metadata(folder: Path, entry: PurchaseEntry) -> None:
    payload = {
        "purchase": entry.to_row(),
        "document_links": [asdict(link) for link in entry.document_links],
    }
    (folder / "metadata.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def write_export(export_dir: Path, entries: list[PurchaseEntry]) -> ExportResult:
    workbook_path = export_dir / "result.xlsx"
    previous = _read_rows(export_dir / "result.json")
    by_number = {str(row.get("Номер закупки", "")): row for row in previous}
    for entry in entries:
        row = entry.to_row()
        key = entry.number
        old = by_number.get(key, {})
        # If refreshing fails before the folder is reached, keep the usable
        # existing document link and known fields, while recording the new error.
        if entry.errors:
            row = {field: value if value not in ("", None) else old.get(field, value)
                   for field, value in row.items()}
            if not entry.documents_folder:
                row["Документов скачано"] = old.get("Документов скачано", 0)
        by_number[key] = row
    rows = list(by_number.values())
    temp_workbook = export_dir / "result.tmp.xlsx"
    write_xlsx(temp_workbook, rows)
    temp_workbook.replace(workbook_path)
    summary_path = export_dir / "result.json"
    from .state import atomic_json
    atomic_json(summary_path, rows)
    return ExportResult(export_dir=export_dir, workbook_path=workbook_path, entries=entries)


def write_xlsx(path: Path, rows: list[dict[str, object]]) -> None:
    sheet_xml = _worksheet_xml(rows)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types_xml())
        archive.writestr("_rels/.rels", _root_rels_xml())
        archive.writestr("docProps/app.xml", _app_xml())
        archive.writestr("docProps/core.xml", _core_xml())
        archive.writestr("xl/workbook.xml", _workbook_xml())
        archive.writestr("xl/_rels/workbook.xml.rels", _workbook_rels_xml())
        archive.writestr("xl/styles.xml", _styles_xml())
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _worksheet_xml(rows: list[dict[str, object]]) -> str:
    all_rows = [dict(zip(HEADERS, HEADERS, strict=True)), *rows]
    xml_rows = []
    widths = "".join(f'<col min="{i}" max="{i}" width="{_width_for_header(header)}" customWidth="1"/>' for i, header in enumerate(HEADERS, 1))
    for row_index, row in enumerate(all_rows, 1):
        cells = []
        for col_index, header in enumerate(HEADERS, 1):
            value = "" if row.get(header) is None else str(row.get(header))
            style = ' s="1"' if row_index == 1 else ""
            cells.append(
                f'<c r="{_cell_ref(row_index, col_index)}" t="inlineStr"{style}>'
                f"<is><t>{escape(value)}</t></is></c>"
            )
        xml_rows.append(f'<row r="{row_index}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<cols>{widths}</cols><sheetData>{''.join(xml_rows)}</sheetData>"
        "</worksheet>"
    )


def _cell_ref(row: int, col: int) -> str:
    letters = ""
    while col:
        col, remainder = divmod(col - 1, 26)
        letters = chr(65 + remainder) + letters
    return f"{letters}{row}"


def _width_for_header(header: str) -> int:
    return min(max(len(header) + 4, 14), 52)


def _content_types_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
</Types>"""


def _root_rels_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
</Relationships>"""


def _workbook_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Закупки" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""


def _workbook_rels_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""


def _styles_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>
<fills count="1"><fill><patternFill patternType="none"/></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0"/></cellXfs>
</styleSheet>"""


def _app_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>Zakupki Exporter</Application></Properties>"""


def _core_xml() -> str:
    timestamp = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<dcterms:created xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:created>
<dcterms:modified xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:modified>
</cp:coreProperties>"""
