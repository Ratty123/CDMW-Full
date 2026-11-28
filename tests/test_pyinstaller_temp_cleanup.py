from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cdmw_app
from cdmw.app import pyinstaller_runtime, startup_maintenance


def _make_cdmw_mei(root: Path, name: str, *, marker_pid: int | None = None) -> Path:
    runtime_dir = root / name
    (runtime_dir / "assets").mkdir(parents=True)
    (runtime_dir / "assets" / "cdmw.ico").write_bytes(b"icon")
    if marker_pid is not None:
        (runtime_dir / pyinstaller_runtime.PYINSTALLER_RUNTIME_MARKER).write_text(
            json.dumps(
                {
                    "app": "CrimsonDesertModWorkbench",
                    "pid": marker_pid,
                }
            ),
            encoding="utf-8",
        )
    return runtime_dir


class PyInstallerTempCleanupTests(unittest.TestCase):
    def test_legacy_qtquick3d_isolated_renderer_host_fails_cleanly(self) -> None:
        with self.assertRaises(SystemExit) as raised, mock.patch("sys.stderr") as stderr:
            cdmw_app.main(["--isolated-renderer-host"])

        self.assertEqual(raised.exception.code, 2)
        error_text = "".join(str(call.args[0]) for call in stderr.write.call_args_list if call.args)
        self.assertIn("Legacy isolated renderer hosts were removed", error_text)
        self.assertIn("resident Preview renderer", error_text)

    def test_legacy_qtquick3d_module_is_not_imported(self) -> None:
        source = Path("cdmw/app/bootstrap.py").read_text(encoding="utf-8")

        self.assertNotIn("qtquick3d_isolated_host", source)
        self.assertIn("Legacy isolated renderer hosts were removed", source)
        self.assertIn("Preview renderer", source)

    def test_startup_maintenance_scheduler_runs_cleanup_asynchronously(self) -> None:
        with (
            mock.patch.object(startup_maintenance, "prepare_pyinstaller_runtime_temp_cleanup") as runtime_cleanup,
            mock.patch.object(startup_maintenance, "cleanup_stale_startup_splash_artifacts") as splash_cleanup,
            mock.patch.object(startup_maintenance, "prepare_app_temp_cache_cleanup") as cache_cleanup,
        ):
            startup_maintenance._startup_maintenance_thread = None
            startup_maintenance.schedule_startup_maintenance(delay_seconds=0)
            thread = startup_maintenance._startup_maintenance_thread
            self.assertIsNotNone(thread)
            thread.join(timeout=5)

        runtime_cleanup.assert_called_once()
        splash_cleanup.assert_called_once()
        cache_cleanup.assert_called_once()

    def test_dead_marked_runtime_dir_is_removed_without_touching_current_dir(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            temp_root = Path(temp_text)
            current_dir = _make_cdmw_mei(temp_root, "_MEIcurrent", marker_pid=os.getpid())
            stale_dir = _make_cdmw_mei(temp_root, "_MEIstale", marker_pid=999999)

            with mock.patch.object(pyinstaller_runtime, "pid_is_alive", return_value=False):
                removed, failed = pyinstaller_runtime.cleanup_stale_pyinstaller_runtime_dirs(
                    temp_root=temp_root,
                    current_meipass=current_dir,
                )

            self.assertEqual((removed, failed), (1, 0))
            self.assertTrue(current_dir.exists())
            self.assertFalse(stale_dir.exists())

    def test_live_marked_runtime_dir_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            temp_root = Path(temp_text)
            current_dir = _make_cdmw_mei(temp_root, "_MEIcurrent", marker_pid=os.getpid())
            live_dir = _make_cdmw_mei(temp_root, "_MEIlive", marker_pid=12345)

            with mock.patch.object(pyinstaller_runtime, "pid_is_alive", return_value=True):
                removed, failed = pyinstaller_runtime.cleanup_stale_pyinstaller_runtime_dirs(
                    temp_root=temp_root,
                    current_meipass=current_dir,
                )

            self.assertEqual((removed, failed), (0, 0))
            self.assertTrue(live_dir.exists())

    def test_unmarked_runtime_dirs_require_age_and_own_app_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            temp_root = Path(temp_text)
            current_dir = _make_cdmw_mei(temp_root, "_MEIcurrent", marker_pid=os.getpid())
            recent_dir = _make_cdmw_mei(temp_root, "_MEIrecent")
            old_dir = _make_cdmw_mei(temp_root, "_MEIold")
            foreign_dir = temp_root / "_MEIforeign"
            (foreign_dir / "assets").mkdir(parents=True)
            (foreign_dir / "assets" / "other.ico").write_bytes(b"foreign")

            now = 1_000_000.0
            os.utime(recent_dir, (now - 10, now - 10))
            os.utime(old_dir, (now - 7200, now - 7200))
            os.utime(foreign_dir, (now - 7200, now - 7200))
            removed, failed = pyinstaller_runtime.cleanup_stale_pyinstaller_runtime_dirs(
                temp_root=temp_root,
                current_meipass=current_dir,
                now=now,
                unmarked_min_age_seconds=1800,
            )

            self.assertEqual((removed, failed), (1, 0))
            self.assertTrue(recent_dir.exists())
            self.assertFalse(old_dir.exists())
            self.assertTrue(foreign_dir.exists())

    def test_prepare_cleanup_sweeps_extra_workspace_temp_roots_when_unfrozen(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            workspace_temp = Path(temp_text) / "workspace" / "temp"
            dead_dir = _make_cdmw_mei(workspace_temp, "_MEIdead", marker_pid=999999)
            live_dir = _make_cdmw_mei(workspace_temp, "_MEIlive", marker_pid=12345)
            foreign_dir = workspace_temp / "_MEIforeign"
            (foreign_dir / "assets").mkdir(parents=True)
            (foreign_dir / "assets" / "other.ico").write_bytes(b"foreign")

            with (
                mock.patch.object(pyinstaller_runtime, "current_pyinstaller_meipass", return_value=None),
                mock.patch.object(pyinstaller_runtime, "pid_is_alive", side_effect=lambda pid: pid == 12345),
            ):
                removed, failed = pyinstaller_runtime.prepare_pyinstaller_runtime_temp_cleanup(
                    extra_temp_roots=(workspace_temp,),
                )

            self.assertEqual((removed, failed), (1, 0))
            self.assertFalse(dead_dir.exists())
            self.assertTrue(live_dir.exists())
            self.assertTrue(foreign_dir.exists())

    def test_prepare_cleanup_sweeps_both_system_meipass_parent_and_workspace_temp(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            base = Path(temp_text)
            system_temp = base / "sys_temp"
            workspace_temp = base / "workspace" / "temp"
            current_dir = _make_cdmw_mei(system_temp, "_MEIcurrent", marker_pid=os.getpid())
            dead_sys = _make_cdmw_mei(system_temp, "_MEIdead_sys", marker_pid=888888)
            dead_ws = _make_cdmw_mei(workspace_temp, "_MEIdead_ws", marker_pid=999999)

            with (
                mock.patch.object(pyinstaller_runtime, "current_pyinstaller_meipass", return_value=current_dir),
                mock.patch.object(pyinstaller_runtime, "pid_is_alive", side_effect=lambda pid: pid == os.getpid()),
            ):
                removed, failed = pyinstaller_runtime.prepare_pyinstaller_runtime_temp_cleanup(
                    extra_temp_roots=(workspace_temp,),
                )

            self.assertEqual((removed, failed), (2, 0))
            self.assertTrue(current_dir.exists())
            self.assertFalse(dead_sys.exists())
            self.assertFalse(dead_ws.exists())

    def test_bootstrap_main_marks_runtime_dir_early_for_child_helper_modes(self) -> None:
        from cdmw.app import bootstrap

        with tempfile.TemporaryDirectory() as temp_text:
            splash_file = Path(temp_text) / "splash.json"
            with (
                mock.patch.object(bootstrap, "write_current_pyinstaller_runtime_marker") as mark_mock,
                mock.patch("cdmw.ui.startup_splash_host.run_startup_splash_host", return_value=0) as splash_mock,
            ):
                rc = bootstrap.main(["--startup-splash-host", str(splash_file)])

        self.assertEqual(rc, 0)
        mark_mock.assert_called_once_with()
        splash_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
