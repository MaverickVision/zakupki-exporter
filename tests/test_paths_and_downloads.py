from __future__ import annotations

import tempfile
import unittest
from subprocess import CalledProcessError
from pathlib import Path
from unittest.mock import patch

from app.zakupki.client import ZakupkiClient, choose_download_path, validate_download_bytes
from app.zakupki.exporter import purchase_folder
from app.zakupki.html_utils import MAX_SAFE_WINDOWS_PATH, safe_child_path, sanitize_filename
from app.zakupki.models import DocumentLink, PurchaseEntry
from app.zakupki.scraper import _unique_download_names


class PathAndDownloadTests(unittest.TestCase):
    def test_purchase_folder_leaves_room_for_document_names(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            export_dir = Path(temp_dir) / "exports" / "20260625-010101"
            export_dir.mkdir(parents=True)
            entry = PurchaseEntry(number="32616069127", title="x" * 400)

            folder = purchase_folder(export_dir, entry)
            sample_document = folder / "documents" / ("y" * 90 + ".docx")

            self.assertLessEqual(len(str(sample_document)), MAX_SAFE_WINDOWS_PATH)

    def test_safe_child_path_preserves_extension_and_limits_total_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir) / ("folder-" + "x" * 100) / "documents"
            child = safe_child_path(parent, "very-long-" + "y" * 200 + ".docx")

            self.assertLessEqual(len(str(child)), MAX_SAFE_WINDOWS_PATH)
            self.assertEqual(child.suffix, ".docx")

    def test_sanitize_filename_preserves_extension_when_truncated(self) -> None:
        name = sanitize_filename("x" * 200 + ".pdf", max_length=40)

        self.assertEqual(len(name), 40)
        self.assertTrue(name.endswith(".pdf"))

    def test_validate_download_rejects_empty_and_html_bodies(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "empty"):
            validate_download_bytes(b"", "https://example.test/file")
        with self.assertRaisesRegex(RuntimeError, "HTML"):
            validate_download_bytes(b"<!doctype html><html></html>", "https://example.test/file")

    def test_unique_download_names_suffixes_duplicates_before_parallel_download(self) -> None:
        links = [
            DocumentLink(url="https://example.test/1", name="protocol.pdf"),
            DocumentLink(url="https://example.test/2", name="protocol.pdf"),
        ]

        names = [name for _, name in _unique_download_names(links)]

        self.assertEqual(names, ["protocol.pdf", "protocol (2).pdf"])

    def test_choose_download_path_reuses_zero_byte_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target_dir = Path(temp_dir)
            existing = target_dir / "part.zip.006"
            existing.write_bytes(b"")

            chosen = choose_download_path(target_dir, "part.zip.006")

            self.assertEqual(chosen, existing)
            self.assertFalse(existing.exists())

    def test_curl_download_uses_temp_file_and_only_renames_after_success(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "document.zip.001"

            def fake_run(command, check, capture_output):
                out_path = Path(command[command.index("-o") + 1])
                self.assertNotEqual(out_path, target)
                out_path.write_bytes(b"PK\x03\x04valid")

            with patch("app.zakupki.client.subprocess.run", fake_run):
                ZakupkiClient(delay_seconds=0)._download_file_with_curl("https://example.test/file", target)

            self.assertEqual(target.read_bytes(), b"PK\x03\x04valid")
            self.assertEqual(list(Path(temp_dir).glob("*.part")), [])

    def test_curl_download_failure_does_not_leave_final_zero_byte_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "document.zip.006"

            def fake_run(command, check, capture_output):
                out_path = Path(command[command.index("-o") + 1])
                out_path.write_bytes(b"")
                raise CalledProcessError(28, command)

            with patch("app.zakupki.client.subprocess.run", fake_run):
                with self.assertRaises(RuntimeError):
                    ZakupkiClient(delay_seconds=0)._download_file_with_curl("https://example.test/file", target)

            self.assertFalse(target.exists())
            self.assertEqual(list(Path(temp_dir).glob("*.part")), [])


if __name__ == "__main__":
    unittest.main()
