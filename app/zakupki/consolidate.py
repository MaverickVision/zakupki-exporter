"""Consolidate local exports. Originals are archived, never deleted."""
import argparse
import hashlib
import json
import shutil
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from .models import SearchFilters, PurchaseEntry
from .history import search_history_key
from .exporter import topic_directory, purchase_folder, write_export
from .state import StateStore, atomic_json
from .html_utils import safe_child_path

FIELDS = {"Номер закупки": "number", "Закон": "law", "Название": "title",
          "Окончание подачи заявок": "deadline", "Начальная цена": "initial_price",
          "Итоговая цена": "final_price", "Заказчик": "customer", "Исполнитель": "supplier",
          "Контактное лицо": "contact_person", "Статус": "status", "Ссылка на закупку": "common_url"}

def entry_from_row(row):
    entry = PurchaseEntry(**{attr: str(row.get(label) or "") for label, attr in FIELDS.items()})
    entry.errors = [str(row["Ошибки"])] if row.get("Ошибки") else []
    return entry

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def active(path, base):
    return not any(part.startswith(("_archive", ".merge-")) for part in path.relative_to(base).parts)

def discover(base):
    groups, labelled = {}, set()
    for source in sorted(base.rglob("filters.json")):
        if not active(source, base):
            continue
        filters = SearchFilters.from_dict(read_json(source))
        key = search_history_key(filters)
        group = groups.setdefault(key, {"filters": filters, "sources": set(), "rows": []})
        group["sources"].add(source.parent)
        labelled.add(source.parent)
        report = source.parent / "result.json"
        if report.exists():
            for row in read_json(report):
                group["rows"].append((row, Path(row.get("Папка с документами") or source.parent)))
    # Interrupted old jobs may have only per-purchase metadata, no report.
    for meta in sorted(base.rglob("metadata.json")):
        if not active(meta, base):
            continue
        payload = read_json(meta)
        row = payload.get("purchase", {})
        if not row.get("Номер закупки"):
            continue
        source = meta.parent.parent
        candidates = [g for g in groups.values() if source in g["sources"]]
        if not candidates and source not in labelled:
            title = str(row.get("Название", "")).casefold()
            from .models import keyword_queries
            candidates = [g for g in groups.values()
                          if any(q.casefold() in title for q in keyword_queries(g["filters"].keywords) if q)
                          and not g["filters"].customer and not g["filters"].supplier]
        if len(candidates) == 1:
            candidates[0]["sources"].add(source)
            candidates[0]["rows"].append((row, meta.parent))
    return groups

def consolidate(base, project_dir, dry_run=False):
    base = Path(base).resolve()
    summary = []
    for key, group in discover(base).items():
        filters, sources = group["filters"], group["sources"]
        variants = {}
        for row, folder in group["rows"]:
            number = str(row.get("Номер закупки") or "")
            if number:
                variants.setdefault(number, []).append((row, folder))
        target = topic_directory(base, filters)
        record = {"topic": filters.keywords, "folder": str(target), "purchases": len(variants),
                  "sources": [str(p) for p in sorted(sources)]}
        summary.append(record)
        if dry_run or not variants:
            continue
        stage = base / (".merge-" + uuid.uuid4().hex)
        stage.mkdir()
        entries = []
        copied = 0
        for number, versions in variants.items():
            # Prefer complete metadata; retain every distinct document version.
            row, _ = max(versions, key=lambda item: (not bool(item[0].get("Ошибки")),
                                                     sum(bool(v) for v in item[0].values())))
            entry = entry_from_row(row)
            dest = purchase_folder(stage, entry)
            hashes, links = set(), {}
            for _, folder in versions:
                folder = folder.resolve()
                if not folder.is_relative_to(base):
                    raise ValueError(f"Документы вне папки выгрузок: {folder}")
                meta = folder / "metadata.json"
                if meta.exists():
                    for link in read_json(meta).get("document_links", []):
                        links[link["url"]] = link
                docs = folder / "documents"
                if not docs.is_dir():
                    continue
                for file in sorted(docs.rglob("*")):
                    if not file.is_file() or file.suffix == ".part":
                        continue
                    if not file.resolve().is_relative_to(base):
                        raise ValueError("Ссылка на файл за пределами выгрузок")
                    if file.stat().st_size == 0:
                        continue
                    with file.open("rb") as stream:
                        head = stream.read(512).lstrip().lower()
                    if head.startswith((b"<html", b"<!doctype html")):
                        continue
                    checksum = digest(file)
                    if checksum in hashes:
                        continue
                    filename = safe_child_path(dest / "documents", file.name)
                    if filename.exists():
                        filename = safe_child_path(dest / "documents", file.stem + "-" + checksum[:12] + file.suffix)
                    shutil.copy2(file, filename)
                    if digest(filename) != checksum:
                        raise OSError("Ошибка проверки скопированного файла")
                    hashes.add(checksum)
                    copied += 1
            entry.downloaded_documents = len(hashes)
            entry.documents_folder = str(target / dest.name)
            atomic_json(dest / "metadata.json", {"purchase": entry.to_row(), "document_links": list(links.values())})
            entries.append(entry)
        atomic_json(stage / "filters.json", asdict(filters))
        write_export(stage, entries)
        archive = base / "_archive" / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + key[:12])
        archive.mkdir(parents=True, exist_ok=True)
        moved = []
        try:
            if target.exists():
                sources.add(target)
            # Verify resolved paths before any recursive directory move.
            roots = [p for p in sorted(sources, key=lambda p: len(p.parts))
                     if not any(other != p and p.is_relative_to(other) for other in sources)]
            for source in roots:
                source = source.resolve()
                if source == base or not source.is_relative_to(base):
                    raise ValueError("Недопустимый источник переноса")
                destination = archive / source.name
                if destination.exists():
                    destination = archive / (source.name + "-" + uuid.uuid4().hex[:8])
                source.rename(destination)
                moved.append((source, destination))
            stage.rename(target)
        except Exception:
            for source, destination in reversed(moved):
                if not source.exists():
                    destination.rename(source)
            raise
        store = StateStore(project_dir)
        state = store.load(filters, base)
        completed = set(state["completed"])
        for entry in entries:
            if entry.errors:
                completed.discard(entry.number)
                state["errors"][entry.number] = asdict(entry)
            else:
                completed.add(entry.number)
                state["errors"].pop(entry.number, None)
        state["completed"] = sorted(completed)
        store.save(filters, state)
        record.update(files=copied, archive=str(archive))
        atomic_json(archive / "merge-manifest.json", record)
    return summary

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(json.dumps(consolidate(args.base, Path(__file__).resolve().parents[2], args.dry_run),
                     ensure_ascii=True, indent=2))
