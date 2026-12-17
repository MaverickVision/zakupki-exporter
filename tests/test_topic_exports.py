import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from dataclasses import asdict
from unittest.mock import patch
from app.zakupki.models import PurchaseEntry, SearchFilters
from app.zakupki.exporter import create_export_dir, topic_directory, write_export, purchase_folder
from app.zakupki.state import atomic_json
from app.zakupki.client import ZakupkiClient


class TopicExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_topic_identity_ignores_limit_mode_case_and_whitespace(self):
        first = SearchFilters(keywords="  Мебель  для школ ", max_results=30)
        second = SearchFilters(keywords="мебель для школ", max_results=10, search_mode="retry_errors")
        self.assertEqual(topic_directory(self.base, first), topic_directory(self.base, second))
        self.assertNotEqual(topic_directory(self.base, first),
                            topic_directory(self.base, SearchFilters(keywords="оборудование")))
        folder = create_export_dir(self.base, first)
        atomic_json(folder / "filters.json", asdict(first))
        self.assertEqual(topic_directory(folder, second), folder)

    def test_reports_accumulate_and_empty_run_does_not_erase(self):
        folder = create_export_dir(self.base, SearchFilters(keywords="мебель"))
        write_export(folder, [PurchaseEntry(number="1", title="first")])
        write_export(folder, [PurchaseEntry(number="2", title="second")])
        write_export(folder, [])
        rows = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        self.assertEqual([row["Номер закупки"] for row in rows], ["1", "2"])
        with zipfile.ZipFile(folder / "result.xlsx") as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("first", sheet)
        self.assertIn("second", sheet)

    def test_retry_updates_row_and_failed_refresh_keeps_document_path(self):
        folder = create_export_dir(self.base)
        entry = PurchaseEntry(number="1", title="old", documents_folder="original", downloaded_documents=2)
        write_export(folder, [entry])
        write_export(folder, [PurchaseEntry(number="1", errors=["offline"])])
        rows = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(rows[0]["Папка с документами"], "original")
        self.assertEqual(rows[0]["Документов скачано"], 2)
        write_export(folder, [PurchaseEntry(number="1", title="updated")])
        rows = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Название"], "updated")
        self.assertEqual(rows[0]["Ошибки"], "")

    def test_existing_purchase_folder_is_reused_after_title_change(self):
        folder = create_export_dir(self.base)
        first = purchase_folder(folder, PurchaseEntry(number="12345678901", title="old"))
        second = purchase_folder(folder, PurchaseEntry(number="12345678901", title="new"))
        self.assertEqual(first, second)
        self.assertEqual(len(list(folder.iterdir())), 1)

    def test_legacy_reports_imported_without_moving_originals(self):
        filters = SearchFilters(keywords="мебель")
        old = self.base / "20261102-120000"
        atomic_json(old / "filters.json", asdict(filters))
        atomic_json(old / "result.json", [PurchaseEntry(number="1", documents_folder=str(old / "purchase")).to_row()])
        folder = create_export_dir(self.base, filters)
        write_export(folder, [PurchaseEntry(number="2")])
        self.assertTrue((old / "result.json").exists())
        rows = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["Папка с документами"], str(old / "purchase"))

    def test_corrupt_existing_report_not_overwritten(self):
        folder = create_export_dir(self.base)
        report = folder / "result.json"
        report.write_text("broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            write_export(folder, [])
        self.assertEqual(report.read_text(encoding="utf-8"), "broken")

    def test_repeated_document_replaces_same_file_only_after_success(self):
        client = ZakupkiClient()
        with patch.object(client, "fetch_bytes", return_value=(b"first", None)):
            first = client.download_file("https://example.test", self.base, "document.pdf")
        with patch.object(client, "fetch_bytes", return_value=(b"second", None)):
            second = client.download_file("https://example.test", self.base, "document.pdf")
        self.assertEqual(first, second)
        self.assertEqual(first.read_bytes(), b"second")
        with patch.object(client, "fetch_bytes", return_value=(b"<html>error</html>", None)):
            with self.assertRaises(RuntimeError):
                client.download_file("https://example.test", self.base, "document.pdf")
        self.assertEqual(first.read_bytes(), b"second")
        self.assertEqual(len(list(self.base.iterdir())), 1)
