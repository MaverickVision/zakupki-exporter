from __future__ import annotations

import tempfile
import unittest
import json
from dataclasses import asdict
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from app.zakupki.history import SearchHistory, search_history_key

class QueryBoundaryTests(unittest.TestCase):
    def test_query_boundaries_are_preserved(self):
        self.assertNotEqual(search_history_key(SearchFilters(keywords="первая фраза\nвторая фраза")), search_history_key(SearchFilters(keywords="первая фраза вторая фраза")))
from app.zakupki.models import PurchaseEntry, SearchFilters
from app.zakupki.scraper import ZakupkiScraper


class HistoryTests(unittest.TestCase):
    def test_search_key_ignores_output_dir_and_limit(self) -> None:
        first = SearchFilters(
            keywords="  ИТС  ",
            customer=" Заказчик ",
            include_fz44=True,
            include_fz223=False,
            stages=["pc", "af"],
            max_results=5,
            output_dir=r"D:\first",
        )
        second = SearchFilters(
            keywords="итс",
            customer="Заказчик",
            include_fz44=True,
            include_fz223=False,
            stages=["af", "pc"],
            max_results=100,
            output_dir=r"D:\second",
        )

        self.assertEqual(search_history_key(first), search_history_key(second))

    def test_mark_seen_persists_purchase_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            filters = SearchFilters(keywords="итс")
            history = SearchHistory(Path(temp_dir))

            self.assertEqual(history.mark_seen(filters, ["1", "2", "1", ""]), (2, 2))
            self.assertEqual(history.seen_numbers(filters), {"1", "2"})
            self.assertEqual(SearchHistory(Path(temp_dir)).mark_seen(filters, ["2", "3"]), (1, 3))
            self.assertEqual(history.seen_numbers(filters), {"1", "2", "3"})

    def test_import_from_exports_backfills_matching_old_results(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir)
            export_dir = base_dir / "exports" / "20260625-010101"
            export_dir.mkdir(parents=True)
            stored_filters = SearchFilters(keywords=" ИТС ", max_results=5, output_dir=r"D:\old")
            (export_dir / "filters.json").write_text(
                json.dumps(asdict(stored_filters), ensure_ascii=False),
                encoding="utf-8",
            )
            (export_dir / "result.json").write_text(
                json.dumps([{"Номер закупки": "1"}, {"Номер закупки": "2"}], ensure_ascii=False),
                encoding="utf-8",
            )

            filters = SearchFilters(keywords="итс", max_results=100, output_dir=r"D:\new")
            history = SearchHistory(base_dir)

            self.assertEqual(history.import_from_exports(filters, [base_dir]), (2, 2))
            self.assertEqual(history.seen_numbers(filters), {"1", "2"})

    def test_filters_parse_output_dir_and_skip_seen(self) -> None:
        filters = SearchFilters.from_dict({"output_dir": r"D:\results", "skip_seen": "false"})

        self.assertEqual(filters.output_dir, r"D:\results")
        self.assertFalse(filters.skip_seen)

    def test_scraper_skips_seen_numbers_and_keeps_paging(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project_dir = Path(temp_dir)
            filters = SearchFilters(keywords="итс", max_results=2)
            SearchHistory(project_dir).mark_seen(filters, ["1", "2"])
            scraper = ZakupkiScraper(project_dir, client=_FakeClient())
            pages = {
                1: [PurchaseEntry(number="1", title="old 1"), PurchaseEntry(number="2", title="old 2")],
                2: [PurchaseEntry(number="3", title="new 3"), PurchaseEntry(number="4", title="new 4")],
            }
            logs: list[str] = []

            def fake_parse_search_results(html: str) -> list[PurchaseEntry]:
                page = int(parse_qs(urlparse(html).query)["pageNumber"][0])
                return pages.get(page, [])

            with patch("app.zakupki.scraper.parse_search_results", fake_parse_search_results):
                with patch.object(ZakupkiScraper, "_enrich_entry", lambda self, entry, progress: None):
                    with patch.object(
                        ZakupkiScraper,
                        "_download_documents",
                        lambda self, entry, documents_dir, progress, cancel_event: None,
                    ):
                        result = scraper.run(filters, logs.append)

            self.assertEqual([entry.number for entry in result.entries], ["3", "4"])
            self.assertEqual(SearchHistory(project_dir).seen_numbers(filters), {"1", "2", "3", "4"})


class _FakeClient:
    def fetch_text(self, url: str) -> str:
        return url


if __name__ == "__main__":
    unittest.main()
