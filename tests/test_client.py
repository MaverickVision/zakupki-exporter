from __future__ import annotations

import unittest
from urllib.parse import parse_qs, urlparse

from app.zakupki.client import build_search_url
from app.zakupki.models import SearchFilters


class ClientTests(unittest.TestCase):
    def test_build_search_url_includes_laws_stages_and_query(self) -> None:
        url = build_search_url(
            SearchFilters(keywords="мебель", include_fz44=True, include_fz223=True, stages=["af", "pc"]),
            page=2,
        )
        query = parse_qs(urlparse(url).query)

        self.assertEqual(query["searchString"], ["мебель"])
        self.assertEqual(query["fz44"], ["on"])
        self.assertEqual(query["fz223"], ["on"])
        self.assertEqual(query["af"], ["on"])
        self.assertEqual(query["pc"], ["on"])
        self.assertEqual(query["pageNumber"], ["2"])


if __name__ == "__main__":
    unittest.main()

