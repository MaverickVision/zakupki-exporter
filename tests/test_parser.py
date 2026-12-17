from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.zakupki.exporter import write_metadata, write_xlsx
from app.zakupki.html_utils import sanitize_filename
from app.zakupki.models import DocumentLink, PurchaseEntry
from app.zakupki.parser import parse_document_links, parse_search_results, parse_supplier_details


class ParserTests(unittest.TestCase):
    def test_parse_search_results_extracts_basic_fields_and_urls(self) -> None:
        html = """
        <div class="search-registry-entry-block box-shadow-search-input">
          <div class="registry-entry__header-top__title">44-ФЗ</div>
          <div class="registry-entry__header-mid__number"><a href="/epz/order/notice/zk20/view/common-info.html?regNumber=0327200011126000034">№ 0327200011126000034</a></div>
          <div class="registry-entry__body-title">Объект закупки</div>
          <div class="registry-entry__body-value">Поставка мебели</div>
          <div class="registry-entry__body-title">Заказчик</div>
          <div class="registry-entry__body-href"><a>ГБУ ОЗЕРНЫЙ</a></div>
          <div class="price-block__title">Начальная цена</div><div class="price-block__value">120 000,00 ₽</div>
          <div class="data-block__title">Окончание подачи заявок</div><div class="data-block__value">30.06.2026 10:00</div>
          <a href="/epz/order/notice/zkp20/view/documents.html?regNumber=0327200011126000034">Документы</a>
        </div>
        <div class="search-registry-entry-block box-shadow-search-input">
          <div class="registry-entry__header-top__title">223-ФЗ</div>
          <div class="registry-entry__header-mid__number"><a>№ 32616089686</a></div>
          <div class="registry-entry__body-title">Объект закупки</div>
          <div class="registry-entry__body-value">Проект договора</div>
          <div class="registry-entry__body-title">Заказчик</div>
          <a>АО Морпорт</a>
          <a href="/epz/order/notice/notice223/documents.html?purchaseNoticeNumber=32616089686&noticeGuid=abc">Документы</a>
        </div>
        """
        entries = parse_search_results(html)

        self.assertEqual([entry.number for entry in entries], ["0327200011126000034", "32616089686"])
        self.assertEqual(entries[0].law, "44-ФЗ")
        self.assertEqual(entries[0].title, "Поставка мебели")
        self.assertIn("documents.html", entries[0].docs_url)
        self.assertIn("supplier-results.html", entries[0].supplier_url)
        self.assertEqual(entries[1].law, "223-ФЗ")
        self.assertIn("notice223/common-info.html", entries[1].common_url)

    def test_parse_document_links_extracts_filenames_from_title_and_tooltip(self) -> None:
        html = """
        <a href="https://zakupki.gov.ru/44fz/filestore/public/1.0/download/priz/file.html?uid=ABC" title="Проект.docx">Проект.docx</a>
        <a href="/223/filestore/public/1.0/download/fz223/file.html?uid=DEF" data-tooltip="<span class='custom-tooltiptext'>Извещение.xlsx</span>"></a>
        """
        links = parse_document_links(html, source_page="https://zakupki.gov.ru/test")

        self.assertEqual(len(links), 2)
        self.assertEqual(links[0].name, "Проект.docx")
        self.assertEqual(links[1].name, "Извещение.xlsx")
        self.assertTrue(links[1].url.startswith("https://zakupki.gov.ru/223/filestore"))

    def test_parse_search_result_prefers_44_documents_url_from_common_url(self) -> None:
        html = """
        <div class="search-registry-entry-block box-shadow-search-input">
          <div class="registry-entry__header-top__title">44-ФЗ</div>
          <a href="/epz/order/notice/zk20/view/common-info.html?regNumber=0845600009626000157">№ 0845600009626000157</a>
          <div class="registry-entry__body-title">Объект закупки</div>
          <div class="registry-entry__body-value">Поставка <span class='highlightColor'>мебел</span>и</div>
          <a href="/epz/order/notice/zkp20/view/documents.html?regNumber=0845600009626000157">Документы</a>
        </div>
        """
        entry = parse_search_results(html)[0]

        self.assertEqual(entry.title, "Поставка мебели")
        self.assertIn("/zk20/view/documents.html", entry.docs_url)

    def test_parse_search_result_preserves_223_notice_guid_query_param(self) -> None:
        html = """
        <div class="search-registry-entry-block box-shadow-search-input">
          <div class="registry-entry__header-top__title">223-ФЗ</div>
          <a>№ 32616089686</a>
          <a href="/epz/order/notice/notice223/documents.html?purchaseNoticeNumber=32616089686&noticeGuid=888f2e4a-924c-4c96-9e1f-c9951f11fdcd">Документы</a>
        </div>
        """
        entry = parse_search_results(html)[0]

        self.assertIn("&noticeGuid=888f2e4a-924c-4c96-9e1f-c9951f11fdcd", entry.docs_url)

    def test_sanitize_filename_removes_windows_forbidden_characters(self) -> None:
        self.assertEqual(sanitize_filename('123: договор / проект?.docx'), "123_ договор _ проект_.docx")

    def test_write_xlsx_creates_openxml_workbook(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "result.xlsx"
            write_xlsx(path, [{"Номер закупки": "123", "Название": "Тест"}])
            self.assertTrue(path.exists())
            self.assertGreater(path.stat().st_size, 1000)

    def test_write_metadata_supports_slotted_document_links(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            entry = PurchaseEntry(number="123", title="Тест")
            entry.document_links.append(DocumentLink(url="https://example.test/file", name="file.docx"))
            write_metadata(Path(temp_dir), entry)

            self.assertIn("file.docx", (Path(temp_dir) / "metadata.json").read_text(encoding="utf-8"))

    def test_parse_search_block_detects_44fz_even_if_body_mentions_223fz(self) -> None:
        html = """
        <div class="search-registry-entry-block">
          <div class="registry-entry__header-mid__number">
            <a href="/epz/order/notice/ea20/view/common-info.html?regNumber=0140300040822000207">№ 0140300040822000207</a>
          </div>
          <div class="registry-entry__body-title">Объект закупки</div>
          <div class="registry-entry__body-value">Работы (упоминание 223-ФЗ в тексте)</div>
        </div>
        """
        entry = parse_search_results(html)[0]
        self.assertEqual(entry.law, "44-ФЗ")

    def test_parse_supplier_details_filters_noise_and_extracts_real_money(self) -> None:
        noisy_html = """
        <div>Победитель</div>
        <div>Объект закупки</div>
        <div>Предложения участников</div>
        <div>122333209</div>
        <div>1</div>
        """
        parsed_noisy = parse_supplier_details(noisy_html)
        self.assertEqual(parsed_noisy["supplier"], "")
        self.assertEqual(parsed_noisy["final_price"], "")

        real_html = """
        <div>Победитель</div>
        <div>ООО «СветофорСтрой»</div>
        <div>Предложения участников</div>
        <div>121991106</div>
        <div>15 421 235,89 ₽</div>
        """
        parsed_real = parse_supplier_details(real_html)
        self.assertEqual(parsed_real["supplier"], "ООО «СветофорСтрой»")
        self.assertEqual(parsed_real["final_price"], "15 421 235,89")


if __name__ == "__main__":
    unittest.main()
