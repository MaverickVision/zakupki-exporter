from __future__ import annotations

import socket
import unittest
from pathlib import Path

from app.main import find_available_port
from app.zakupki.scraper import resolve_output_base


PROJECT_DIR = Path(__file__).resolve().parents[1]


class PortableStartupTests(unittest.TestCase):
    def test_resolve_output_base_defaults_to_project_dir(self) -> None:
        project_dir = Path(r"C:\Portable Zakupki")

        self.assertEqual(resolve_output_base(project_dir, ""), project_dir / "exports")

    def test_resolve_output_base_keeps_absolute_path(self) -> None:
        project_dir = Path(r"C:\Portable Zakupki")
        output_dir = Path(r"D:\Zakupki Results")

        self.assertEqual(resolve_output_base(project_dir, str(output_dir)), output_dir)

    def test_resolve_output_base_places_relative_path_inside_project_dir(self) -> None:
        project_dir = Path(r"C:\Portable Zakupki")

        self.assertEqual(resolve_output_base(project_dir, "results"), project_dir / "results")

    def test_find_available_port_skips_busy_port(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy_socket:
            busy_socket.bind(("127.0.0.1", 0))
            busy_socket.listen()
            busy_port = busy_socket.getsockname()[1]
            if busy_port >= 65535:
                self.skipTest("OS selected the last TCP port")

            available_port = find_available_port("127.0.0.1", busy_port)

        self.assertNotEqual(available_port, busy_port)
        self.assertGreater(available_port, busy_port)

    def test_portable_launch_files_do_not_use_local_codex_python_path(self) -> None:
        run_script = (PROJECT_DIR / "run.ps1").read_text(encoding="utf-8")

        self.assertNotIn(r"C:\Users\MWell", run_script)
        self.assertIn(r"runtime\python\python.exe", run_script)

    def test_root_launcher_can_use_built_portable_runtime(self) -> None:
        run_script = (PROJECT_DIR / "run.ps1").read_text(encoding="utf-8")

        self.assertIn(r"dist\zakupki-exporter-portable\runtime\python\python.exe", run_script)

    def test_start_bat_and_portable_builder_exist(self) -> None:
        self.assertTrue((PROJECT_DIR / "start.bat").is_file())
        self.assertTrue((PROJECT_DIR / "tools" / "make-portable.ps1").is_file())

    def test_ui_placeholder_is_not_machine_specific(self) -> None:
        html = (PROJECT_DIR / "web" / "index.html").read_text(encoding="utf-8")

        self.assertNotIn(r"D:\Projects GIT", html)


if __name__ == "__main__":
    unittest.main()
