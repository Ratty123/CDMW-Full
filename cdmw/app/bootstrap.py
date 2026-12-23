from __future__ import annotations

from pathlib import Path
import os
import sys
import traceback
from typing import Optional, Sequence

from cdmw.app.app_folder import AppFolderNotWritable, report_unwritable_folder, show_startup_message
from cdmw.app.activation import request_existing_instance_activation
from cdmw.app.args import build_argument_parser
from cdmw.app.bootstrap_reports import write_bootstrap_report
from cdmw.app.cli import run_cli_workflow
from cdmw.app.gui import run_gui_workflow
from cdmw.app.pyinstaller_runtime import write_current_pyinstaller_runtime_marker
from cdmw.app.single_instance import acquire_single_instance_guard, release_single_instance_guard
from cdmw.app.startup_smoke import gui_startup_smoke_requested, write_gui_startup_smoke_result
from cdmw.app.startup_maintenance import run_startup_maintenance, schedule_startup_maintenance
from cdmw.app.startup_splash import (
    close_external_startup_splash,
    start_external_startup_splash,
    update_pyinstaller_boot_splash,
    update_startup_splash_progress,
)
from cdmw.services.orphan_helper_reaper import reap_orphaned_helper_processes
from cdmw.services.application_shutdown_service import begin_application_shutdown
from cdmw.services.process_job_service import app_lifetime_job_failure, bind_process_tree_to_app_lifetime


def _reap_stranded_helpers() -> None:
    """Clean up helpers an earlier session leaked, without blocking startup on it."""

    try:
        reaped = reap_orphaned_helper_processes()
    except Exception:
        # Startup must survive anything the process snapshot throws: a failed
        # sweep costs a stale helper, a raised one costs the whole launch.
        return
    if reaped:
        write_bootstrap_report(
            "orphaned_helpers_reaped",
            f"Terminated {len(reaped)} helper process(es) stranded by an earlier session",
            "\n".join(f"pid {pid}: {image_path}" for pid, image_path in reaped),
        )


def _apply_workspace_change() -> bool:
    """Switch to the workspace folder chosen in Settings; False when CDMW must not start.

    Only here: this process owns the single-instance guard and has opened nothing yet.
    """

    from cdmw.services.workspace_location import WorkspaceChangeUnfinished, apply_pending_workspace_change

    try:
        problem = apply_pending_workspace_change(update_startup_splash_progress)
    except WorkspaceChangeUnfinished as unfinished:
        show_startup_message(
            "CDMW has moved only a part of its workspace.\n\n"
            f"The new folder is:\n\n{unfinished.folder}\n\n{unfinished.reason}\n\n"
            "Close programs that may use these files, connect the drive if it is not connected, and start CDMW "
            "again. It goes on from where it stopped. No files were deleted."
        )
        return False
    except AppFolderNotWritable as error:
        report_unwritable_folder(error)
        return False
    if problem:
        write_bootstrap_report("workspace_change_failed", "CDMW kept its earlier workspace folder", problem)
        show_startup_message(
            f"CDMW could not change its workspace folder and keeps using the earlier one.\n\n{problem}\n\n"
            "Your files are unchanged. Choose a folder again in Settings > Paths."
        )
    return True


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    # Decision 46: every process protects the game folders its parent protected before
    # it can write anything. Each helper mode and --cli passes through here.
    from cdmw.core.protected_roots import adopt_environment

    adopt_environment()
    # Mark every frozen helper/child _MEI* folder with its PID at once so an
    # unexpected exit never leaves an unmarked 400 MB runtime unpack behind.
    write_current_pyinstaller_runtime_marker()

    if args.mcp_bridge:
        # An AI client's MCP server: no window, no helpers, no single-instance
        # guard. It only relays to the app that is already open.
        from cdmw.mcp.bridge import run_bridge

        return run_bridge()

    if args.bridge_daemon:
        from cdmw.services.blender_bridge.daemon import run_bridge_daemon

        return run_bridge_daemon(
            workspace=args.bridge_workspace or None,
            game_root=args.bridge_game_root or None,
            idle_seconds=float(args.bridge_idle_seconds),
            parent_pid=int(args.bridge_parent_pid or args.parent_pid or 0),
        )

    if args.automation:
        os.environ["CDMW_AUTOMATION"] = "1"
    if os.environ.get("CDMW_AUTOMATION", "").strip() == "1":
        # Tests and harnesses only. Every rule is checked before a window or
        # helper exists, and a refusal says why.
        from cdmw.automation.policy import AutomationRefused, automation_settings

        try:
            automation_settings()
        except AutomationRefused as refused:
            print(f"Automation refused: {refused}", file=sys.stderr)
            return 4

    if args.startup_splash_host:
        from cdmw.ui.startup_splash_host import run_startup_splash_host

        return run_startup_splash_host(Path(args.startup_splash_host), parent_pid=int(args.parent_pid or 0))
    if args.model_library_preview_worker:
        from cdmw.services.model_library_preview import run_model_library_preview_worker

        return run_model_library_preview_worker(Path(args.input), Path(args.output))
    if args.effect_catalogue_worker:
        from cdmw.services.effect_catalogue_process import run_effect_catalogue_worker

        return run_effect_catalogue_worker(Path(args.input), Path(args.output))
    if args.motion_worker:
        from cdmw.services.motion_worker_process import run_motion_worker

        return run_motion_worker(Path(args.input), Path(args.output))
    if args.archive_verification_worker:
        from cdmw.services.archive_verification_process import run_archive_verification_worker

        return run_archive_verification_worker(Path(args.input), Path(args.output))
    if args.dmm_send_worker:
        from cdmw.services.dmm_send_process import run_dmm_send_worker

        return run_dmm_send_worker(Path(args.input), Path(args.output))

    # Before anything can spawn a helper. The helper modes above return early
    # on purpose: they are already children of a bound app process, and their
    # own job would only nest pointlessly.
    contained = bind_process_tree_to_app_lifetime()
    if os.name == "nt" and not contained:
        detail = (
            "CDMW could not enable automatic cleanup of its helper processes. "
            "Startup stopped before launching any helpers.\n"
            + (app_lifetime_job_failure() or "Windows did not accept the application job object.")
        )
        write_bootstrap_report("process_containment_failed", "CDMW startup stopped", detail)
        if gui_startup_smoke_requested():
            write_gui_startup_smoke_result(ok=False, stage="process_containment", detail=detail)
            update_pyinstaller_boot_splash("Could not enable helper process cleanup.")
            return 3
        raise RuntimeError(detail)
    # Synchronous, and before the archive cache is touched: a stranded worker
    # holds a mapped cache file this session would otherwise fail to replace.
    _reap_stranded_helpers()

    if args.cli and args.gui:
        parser.error("Choose only one of --cli or --gui.")
    if args.isolated_renderer_host and (args.cli or args.gui):
        parser.error("Choose isolated renderer host without --cli or --gui.")
    if args.isolated_renderer_host:
        parser.error(
            "Legacy isolated renderer hosts were removed; model previews use the resident "
            "Preview renderer."
        )

    run_gui_mode = not args.cli and not args.isolated_renderer_host
    if run_gui_mode:
        if not acquire_single_instance_guard():
            if gui_startup_smoke_requested():
                write_gui_startup_smoke_result(
                    ok=False,
                    stage="single_instance_guard",
                    detail="Another process owns the requested single-instance scope.",
                )
                update_pyinstaller_boot_splash("Startup smoke blocked by another instance.")
                return 3
            request_existing_instance_activation()
            update_pyinstaller_boot_splash("Already running.")
            return 0
        # An automated run places its own windows; this one is another process.
        if os.environ.get("CDMW_AUTOMATION", "").strip() != "1":
            start_external_startup_splash()
        if not _apply_workspace_change():
            close_external_startup_splash()
            release_single_instance_guard()
            return 3
        schedule_startup_maintenance()
        update_pyinstaller_boot_splash("Loading...")
    elif args.cli:
        run_startup_maintenance()

    try:
        if args.cli:
            runner = run_cli_workflow
        else:
            runner = run_gui_workflow
        return runner()
    except Exception:
        write_bootstrap_report(
            "bootstrap_failure",
            "Application failed before the normal crash reporter completed startup",
            traceback.format_exc(),
        )
        raise
    finally:
        # Also bound interpreter teardown when the event loop exits without a
        # window close event, or the workflow raises with Python workers alive.
        begin_application_shutdown()
        if run_gui_mode:
            close_external_startup_splash()
            release_single_instance_guard()
