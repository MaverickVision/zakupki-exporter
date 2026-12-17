import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch, MagicMock
from urllib.parse import parse_qs, urlparse
from app.zakupki.consolidate import consolidate
from app.zakupki.models import SearchFilters, PurchaseEntry, keyword_queries
from app.zakupki.state import atomic_json, StateStore
from app.zakupki.exporter import topic_directory
from app.zakupki.scraper import ZakupkiScraper
from app.zakupki.parser import parse_search_results, search_page_kind

class ConsolidationTests(unittest.TestCase):
    def test_merge_copies_deduplicates_archives_and_is_repeatable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base = root / "exports"
            filters = SearchFilters(keywords="мебель")
            for name in ("old1", "old2"):
                old = base / name
                docs = old / "1 - мебель" / "documents"
                docs.mkdir(parents=True)
                (docs / "one.pdf").write_bytes(b"identical")
                (docs / "changed.pdf").write_bytes(name.encode())
                entry = PurchaseEntry(number="1", title="мебель", documents_folder=str(docs.parent))
                atomic_json(old / "filters.json", asdict(filters))
                atomic_json(old / "result.json", [entry.to_row()])
                atomic_json(docs.parent / "metadata.json", {"purchase": entry.to_row(), "document_links": []})
            result = consolidate(base, root)
            folder = Path(result[0]["folder"])
            rows = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(len(rows), 1)
            docs = Path(rows[0]["Папка с документами"]) / "documents"
            self.assertEqual(len(list(docs.iterdir())), 3)
            self.assertTrue((folder / "result.xlsx").exists())
            self.assertTrue(Path(result[0]["archive"]).is_dir())
            self.assertFalse((base / "old1").exists())
            consolidate(base, root)
            rows = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(list(docs.iterdir())), 3)

    def test_queries_and_block_detection(self):
        self.assertEqual(keyword_queries("режимы работы; пассажиропоток, МЕБЕЛЬ\nмебель"),
                         ["режимы работы", "пассажиропоток", "МЕБЕЛЬ"])
        self.assertEqual(search_page_kind("<title>Проверяем, что вы не робот</title>"), "blocked")
        html = "<div id='x' class='box search-registry-entry-block'><a>№ 1234567890123</a></div>"
        self.assertEqual(parse_search_results(html)[0].number, "1234567890123")

    def test_multiple_queries_continue_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as temp:
            filters = SearchFilters(keywords="first; second", max_results=2)
            client = MagicMock()
            client.fetch_text.side_effect = lambda url: url
            scraper = ZakupkiScraper(Path(temp), client)
            def parse(url):
                params = parse_qs(urlparse(url).query)
                if params["pageNumber"] == ["2"]:
                    return []
                return [PurchaseEntry(number="1")] if params["searchString"] == ["first"] else [PurchaseEntry(number="1"), PurchaseEntry(number="2")]
            with patch("app.zakupki.scraper.parse_search_results", side_effect=parse), patch("app.zakupki.scraper.search_page_kind", return_value="empty"), patch.object(scraper, "_enrich_entry"), patch.object(scraper, "_download_documents"):
                result = scraper.run(filters, lambda text: None)
            self.assertEqual([e.number for e in result.entries], ["1", "2"])
            self.assertEqual(StateStore(Path(temp)).load(filters)["query_index"], 1)

    def test_retry_empty_is_not_successful_export(self):
        with tempfile.TemporaryDirectory() as temp:
            scraper = ZakupkiScraper(Path(temp), MagicMock())
            scraper.run(SearchFilters(search_mode="retry_errors"), lambda text: None)
            self.assertEqual(scraper.status, "no_work")

    def test_beyond_last_page_is_recognized_as_empty_and_sets_exhausted_notice(self):
        beyond_last_page_html = """
        <html><body>
          <div><span>Результаты поиска</span></div>
          <div class="search-results__total">3 записей</div>
          <div class="search-registry-entrys-block"></div>
          <div class="paginator-block"></div>
        </body></html>
        """
        self.assertEqual(search_page_kind(beyond_last_page_html), "empty")

        with tempfile.TemporaryDirectory() as temp:
            filters = SearchFilters(keywords="первый запрос\nвторой запрос", max_results=50)
            client = MagicMock()
            client.fetch_text.return_value = beyond_last_page_html
            scraper = ZakupkiScraper(Path(temp), client)
            logs = []
            scraper.run(filters, logs.append)
            self.assertEqual(scraper.status, "done")
            self.assertEqual(scraper.error, "")
            self.assertIn("закончились", scraper.notice.casefold())
            self.assertTrue(StateStore(Path(temp)).load(filters)["exhausted"])
            self.assertEqual(client.fetch_text.call_count, 2)
