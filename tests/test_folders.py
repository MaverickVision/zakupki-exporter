import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app import folders


class FolderPickerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)

    def test_lists_only_subfolders_with_unicode_and_spaces(self):
        child = self.root / "Закупки с пробелами"
        child.mkdir()
        (self.root / "file.txt").write_text("test")
        result = folders.list_folders(str(self.root))
        self.assertEqual(result["folders"], [{"name": child.name, "path": str(child)}])
        self.assertEqual(result["path"], str(self.root.resolve()))
        self.assertEqual(folders.select_folder(str(child)), str(child.resolve()))

    def test_relative_path_and_default(self):
        with patch.object(folders, "PROJECT_DIR", self.root):
            self.assertEqual(folders.list_folders()["path"], str(self.root))
            child = self.root / "exports"
            child.mkdir()
            self.assertEqual(folders.select_folder("exports"), str(child))
            self.assertEqual(folders.list_folders()["path"], str(child))

    def test_missing_folder_and_file_rejected(self):
        file = self.root / "file.txt"
        file.write_text("test")
        for value in (file, self.root / "missing"):
            with self.assertRaises(ValueError):
                folders.select_folder(str(value))
            with self.assertRaises(ValueError):
                folders.list_folders(str(value))

    def test_unreadable_directory_has_clear_error(self):
        with patch("app.folders.os.scandir", side_effect=PermissionError()):
            with self.assertRaisesRegex(ValueError, "Нет доступа"):
                folders.list_folders(str(self.root))
