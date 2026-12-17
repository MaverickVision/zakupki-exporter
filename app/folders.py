"""Filesystem-backed folder browser for the local web interface."""
import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]


def _directory(value):
    candidate = Path(value).expanduser() if value else PROJECT_DIR / "exports"
    if not candidate.is_absolute():
        candidate = PROJECT_DIR / candidate
    return candidate.resolve()


def select_folder(value=""):
    candidate = _directory(value)
    if not candidate.is_dir():
        raise ValueError("Папка не существует или недоступна")
    return str(candidate)


def list_folders(value=""):
    candidate = _directory(value)
    # Only the initial default falls back to the project folder.
    if not value and not candidate.is_dir():
        candidate = PROJECT_DIR
    if not candidate.is_dir():
        raise ValueError("Папка не существует или недоступна")
    folders = []
    try:
        with os.scandir(candidate) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        folders.append({"name": entry.name, "path": entry.path})
                except OSError:
                    continue
    except OSError as exc:
        raise ValueError("Нет доступа к содержимому папки") from exc
    drives = []
    if os.name == "nt":
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        drives = [chr(65 + i) + ":\\" for i in range(26) if mask & (1 << i)]
    return {"path": str(candidate), "parent": str(candidate.parent),
            "folders": sorted(folders, key=lambda item: item["name"].casefold()),
            "drives": drives}
