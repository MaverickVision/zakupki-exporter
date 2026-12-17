import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from email.message import Message
from urllib.error import HTTPError
from dataclasses import asdict
from app.zakupki.scraper import ZakupkiScraper, resolve_output_base
from app.zakupki.models import SearchFilters, PurchaseEntry
from app.zakupki.state import StateStore, atomic_json
from app.zakupki.history import SearchHistory
from app.zakupki.client import ZakupkiClient, PausedError, CancelledError, retry_delay
from app.zakupki.exporter import create_export_dir
from app.main import JobStore
from app.folders import select_folder

class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.filters = SearchFilters(keywords="мебель", max_results=30)
        self.client = MagicMock()
        self.client.fetch_text.side_effect = lambda url: url
        self.scraper = ZakupkiScraper(self.root, self.client)
        self.enrich = patch.object(self.scraper, "_enrich_entry").start()
        self.download = patch.object(self.scraper, "_download_documents").start()
        self.addCleanup(patch.stopall)
        self.addCleanup(self.temp.cleanup)

    def run_pages(self, pages):
        from urllib.parse import parse_qs, urlparse
        def parse(url):
            page = int(parse_qs(urlparse(url).query)["pageNumber"][0])
            return [PurchaseEntry(number=str(n), title="Закупка") for n in pages[page]]
        with patch("app.zakupki.scraper.parse_search_results", side_effect=parse):
            return self.scraper.run(self.filters, lambda text: None)

    def test_thirty_then_remaining_ten_without_refetch(self):
        first = self.run_pages({1: range(1,21), 2: range(21,41)})
        self.assertEqual(len(first.entries), 30)
        state = StateStore(self.root).load(self.filters)
        self.assertEqual(len(state["pending"]), 10)
        self.filters.max_results = 10
        before = self.client.fetch_text.call_count
        second = self.run_pages({})
        self.assertEqual([e.number for e in second.entries], list(map(str, range(31,41))))
        self.assertEqual(self.client.fetch_text.call_count, before)
        self.assertEqual(first.export_dir, second.export_dir)
        import json
        rows = json.loads((second.export_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual([row["Номер закупки"] for row in rows], list(map(str, range(1,41))))

    def test_item_error_continues_and_retry_does_not_move_cursor(self):
        self.filters.max_results = 2
        self.enrich.side_effect = [RuntimeError("broken"), None]
        result = self.run_pages({1: [1,2,3]})
        state = StateStore(self.root).load(self.filters)
        self.assertEqual(state["completed"], ["2"])
        self.assertIn("1", state["errors"])
        self.assertEqual(len(result.entries), 2)
        self.enrich.side_effect = None
        self.filters.search_mode = "retry_errors"
        self.run_pages({})
        after = StateStore(self.root).load(self.filters)
        self.assertEqual(after["pending"], state["pending"])
        self.assertEqual(after["page"], state["page"])
        self.assertFalse(after["errors"])

    def test_page_failure_keeps_report_and_position(self):
        self.client.fetch_text.side_effect = ["first", RuntimeError("offline")]
        with patch("app.zakupki.scraper.parse_search_results", return_value=[PurchaseEntry(number="1")]):
            result = self.scraper.run(self.filters, lambda text: None)
        self.assertEqual(self.scraper.status, "paused")
        self.assertEqual(len(result.entries), 1)
        self.assertTrue(result.workbook_path.exists())
        self.assertEqual(StateStore(self.root).load(self.filters)["page"], 2)

    def test_unknown_html_is_not_end(self):
        self.client.fetch_text.side_effect = None
        self.client.fetch_text.return_value = "<html>captcha</html>"
        self.scraper.run(self.filters, lambda text: None)
        self.assertEqual(self.scraper.status, "paused")
        self.assertFalse(StateStore(self.root).load(self.filters)["exhausted"])

    def test_cancel_preserves_pending(self):
        event = threading.Event()
        self.enrich.side_effect = lambda *args: event.set()
        with patch("app.zakupki.scraper.parse_search_results", return_value=[PurchaseEntry(number="1")]):
            self.scraper.run(self.filters, lambda text: None, event)
        self.assertEqual(self.scraper.status, "cancelled")
        self.assertEqual(len(StateStore(self.root).load(self.filters)["pending"]), 1)

    def test_settings_and_output(self):
        store = StateStore(self.root)
        store.settings({"output_dir": "Папка с пробелами"})
        self.assertEqual(StateStore(self.root).settings()["output_dir"], "Папка с пробелами")
        folder = create_export_dir(self.root / "Папка с пробелами")
        self.assertEqual(folder.parent, self.root / "Папка с пробелами")
        self.assertEqual(resolve_output_base(self.root, ""), self.root / "exports")

    def test_migration_errors_and_success_priority(self):
        SearchHistory(self.root).mark_seen(self.filters, ["1", "2"])
        directory = self.root / "exports" / "old"
        atomic_json(directory / "filters.json", asdict(self.filters))
        atomic_json(directory / "result.json", [{"Номер закупки": "1", "Ошибки": "failed"},
                                               {"Номер закупки": "2", "Ошибки": "failed"},
                                               {"Номер закупки": "2", "Ошибки": ""}])
        state = StateStore(self.root).load(self.filters)
        self.assertEqual(state["completed"], ["2"])
        self.assertEqual(set(state["errors"]), {"1"})

    def test_duplicate_active_job_rejected(self):
        store = JobStore()
        with patch("app.main.threading.Thread"):
            store.start(self.filters)
            with self.assertRaisesRegex(ValueError, "уже выполняется"):
                store.start(self.filters)

    def test_retries_setting_clamped_and_preserves_topic_identity(self):
        from app.zakupki.history import search_history_key
        default_filters = SearchFilters.from_dict({"keywords": "светофор"})
        custom_filters = SearchFilters.from_dict({"keywords": "светофор", "retries": 7})
        low_filters = SearchFilters.from_dict({"keywords": "светофор", "retries": 0})
        high_filters = SearchFilters.from_dict({"keywords": "светофор", "retries": 99})
        self.assertEqual(default_filters.retries, 4)
        self.assertEqual(custom_filters.retries, 7)
        self.assertEqual(low_filters.retries, 1)
        self.assertEqual(high_filters.retries, 10)
        self.assertEqual(search_history_key(default_filters), search_history_key(custom_filters))

    def test_scraper_applies_configured_retries_to_client(self):
        self.filters.retries = 6
        self.filters.max_results = 1
        self.run_pages({1: [1]})
        self.assertEqual(self.client.retries, 6)

    def test_continuation_reports_previous_and_topic_totals(self):
        events = []
        self.scraper.notify = lambda **values: events.append(values)
        self.filters.max_results = 2
        self.run_pages({1: [1, 2, 3, 4]})
        first_totals = [e["topic_total"] for e in events if "topic_total" in e]
        self.assertEqual(first_totals[-1], 2)
        self.assertFalse(any(e.get("is_continuation") for e in events))

        events.clear()
        self.run_pages({})
        self.assertTrue(any(e.get("is_continuation") for e in events))
        self.assertEqual(next(e["previous_total"] for e in events if "previous_total" in e), 2)
        self.assertEqual([e["topic_total"] for e in events if "topic_total" in e][-1], 4)


class RetryTests(unittest.TestCase):
    def test_429_then_success_no_transport_fallback(self):
        client = ZakupkiClient()
        headers = Message()
        headers["Retry-After"] = "25"
        with patch("app.zakupki.client.GATE", cooldown=0), patch.object(client, "wait_delay") as wait:
            with patch.object(client, "_fetch_bytes_with_curl", side_effect=[
                HTTPError("https://example.test", 429, "", headers, None), (b"ok", headers)]):
                with patch.object(client.opener, "open") as urllib:
                    self.assertEqual(client.fetch_bytes("https://example.test")[0], b"ok")
                    urllib.assert_not_called()
                    wait.assert_called_once_with(25)

    def test_long_wait_pauses_and_cancellation_interrupts(self):
        client = ZakupkiClient()
        with self.assertRaises(PausedError):
            client.wait_delay(121)
        client.cancel_event.set()
        with self.assertRaises(CancelledError):
            client.wait_delay(1)

    def test_retry_after_date_and_invalid(self):
        from email.utils import formatdate
        import time
        self.assertAlmostEqual(retry_delay(formatdate(time.time()+30, usegmt=True), 15), 30, delta=2)
        self.assertEqual(retry_delay("invalid", 15), 15)

    def test_404_not_retried(self):
        client = ZakupkiClient()
        with patch("app.zakupki.client.GATE"):
            with patch.object(client, "_fetch_bytes_with_curl", side_effect=HTTPError("url",404,"",Message(),None)) as fetch:
                with self.assertRaisesRegex(RuntimeError, "404"):
                    client.fetch_bytes("url")
                self.assertEqual(fetch.call_count, 1)
