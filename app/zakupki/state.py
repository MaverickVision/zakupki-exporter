"""Atomic local settings and resumable search state."""
import json
import threading
from dataclasses import asdict
from pathlib import Path
from .history import SearchHistory, search_history_key
from .models import PurchaseEntry, DocumentLink

LOCK = threading.RLock()

def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)

def restore_entry(data):
    data = dict(data)
    data["document_links"] = [DocumentLink(**v) for v in data.get("document_links", [])]
    return PurchaseEntry(**data)

class StateStore:
    def __init__(self, root):
        self.root = Path(root)

    def settings(self, value=None):
        target = self.root / "state" / "settings.json"
        with LOCK:
            if value is not None:
                atomic_json(target, value)
            return json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}

    def path(self, filters):
        return self.root / "state" / ("search-" + search_history_key(filters) + ".json")

    def load(self, filters, output_root=None):
        target = self.path(filters)
        with LOCK:
            if target.exists():
                return json.loads(target.read_text(encoding="utf-8"))
            state = {"page": 1, "pending": [], "completed": sorted(SearchHistory(self.root).seen_numbers(filters)),
                     "excluded": [], "errors": {}, "exhausted": False, "next_retry_at": 0}
            # Import old reports once; an explicit successful report wins over errors.
            good, bad = set(), {}
            roots = {self.root / "exports"}
            if output_root:
                roots.update({Path(output_root), Path(output_root) / "exports"})
            for base in roots:
                for report in base.glob("*/result.json"):
                    try:
                        from .models import SearchFilters
                        stored = json.loads((report.parent / "filters.json").read_text(encoding="utf-8"))
                        if search_history_key(SearchFilters.from_dict(stored)) != search_history_key(filters):
                            continue
                        for row in json.loads(report.read_text(encoding="utf-8")):
                            number = str(row.get("Номер закупки", ""))
                            if not number:
                                continue
                            if row.get("Ошибки"):
                                bad[number] = asdict(PurchaseEntry(number=number, title=row.get("Название", ""),
                                    law=row.get("Закон", ""), common_url=row.get("Ссылка на закупку", ""),
                                    errors=[str(row["Ошибки"])]))
                            else:
                                good.add(number)
                    except (OSError, ValueError, TypeError):
                        continue
            state["completed"] = sorted((set(state["completed"]) - set(bad)) | good)
            state["errors"] = {k: v for k, v in bad.items() if k not in good}
            from .parser import derive_supplier_url
            for raw in state["errors"].values():
                entry = restore_entry(raw)
                entry.docs_url = entry.common_url.replace("common-info.html", "documents.html")
                entry.supplier_url = derive_supplier_url(entry)
                raw.update(asdict(entry))
            return state

    def save(self, filters, state):
        with LOCK:
            atomic_json(self.path(filters), state)
