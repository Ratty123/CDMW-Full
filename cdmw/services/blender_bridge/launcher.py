"""Stage the add-on, launch the user's Blender, and install the extension on request.

Rules this module keeps (`I7`):
- CDMW launches only the executable saved in `new_item/blender_executable`.
- Edit in Blender launches it detached, without `--factory-startup`, with a
  sanitized environment; CDMW never waits on it and never terminates it.
- The user's Blender profile changes only when the user clicks
  Install / Update Bridge in Blender (`extension build` + `install-file`).
- The add-on is copied into the workspace, never run from PyInstaller's
  temporary unpack folder, so Blender keeps working after CDMW exits.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence

from cdmw.blender_addon import cdmw_blender_bridge

ADDON_ID = "cdmw_blender_bridge"


def _default_addon_source() -> Path:
    source = Path(cdmw_blender_bridge.__file__).resolve().parent
    if (source / "blender_manifest.toml").is_file():
        return source
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "cdmw" / "blender_addon" / ADDON_ID
        if (bundled / "blender_manifest.toml").is_file():
            return bundled
    return source


ADDON_SOURCE = _default_addon_source()
#: Environment names a frozen or Qt parent sets that would break Blender's own Python or Qt.
_DROPPED_PREFIXES = ("PYTHON", "QT_", "QML", "_MEI", "_PYI_", "PYI_", "CDMW_", "TCL_", "TK_", "PYSIDE")
_DROPPED_NAMES = frozenset({"SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "VIRTUAL_ENV", "CONDA_PREFIX"})
BUILD_TIMEOUT_SECONDS = 120.0


class BlenderBridgeLaunchError(RuntimeError):
    pass


def addon_files(source: Path = ADDON_SOURCE) -> list[Path]:
    resolved = Path(source)
    if not resolved.exists() and resolved == ADDON_SOURCE:
        resolved = _default_addon_source()
    return sorted(p for p in resolved.rglob("*") if p.is_file() and "__pycache__" not in p.parts
                  and p.suffix not in {".pyc", ".pyo"})


def addon_version() -> str:
    """Return the bundled CDMW Bridge add-on version."""

    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

    return str(protocol.ADDON_VERSION)


def addon_version_note(connected: str) -> str:
    """What to do when the add-on in a connected Blender is not the one this CDMW brings; empty when it is."""

    ours = addon_version()
    theirs = str(connected or "").strip()
    # Add-ons before 3.1 did not say which version they are.
    have, need = (tuple(int(part) for part in re.findall(r"\d+", text)) for text in (theirs, ours))
    if have < need:
        return (f"The CDMW Bridge add-on in Blender is outdated ({theirs or '3.0.0'}, this CDMW brings {ours}). "
                "Click Install / Update Bridge in Blender, then restart Blender.")
    if have > need:
        return (f"The CDMW Bridge add-on in Blender ({theirs}) is newer than this CDMW ({ours}). "
                "Update CDMW, or click Install / Update Bridge in Blender to get the matching add-on.")
    return ""


def installed_addon_version(work_dir: Path | str) -> str:
    """Return the version recorded by the last Install / Update run, or empty if unknown."""

    import json

    meta = Path(work_dir) / "installed_meta.json"
    if not meta.is_file():
        return ""
    try:
        payload = json.loads(meta.read_text(encoding="utf-8"))
        return str(payload.get("addon_version", "") or "")
    except (OSError, ValueError):
        return ""


def cdmw_launch_info() -> dict[str, object]:
    """Return the detached command and working directory Blender uses to launch CDMW."""

    executable = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        return {"command": [str(executable)], "cwd": str(executable.parent)}
    app_py = Path(__file__).resolve().parents[3] / "cdmw_app.py"
    if app_py.is_file():
        return {"command": [str(executable), str(app_py)], "cwd": str(app_py.parent)}
    return {"command": [str(executable), "-m", "cdmw"], "cwd": str(Path.cwd())}


def daemon_launch_info() -> dict[str, object]:
    """Return the detached command for the silent headless CDMW bridge daemon."""

    info = cdmw_launch_info()
    return {
        "command": [*list(info["command"]), "--bridge-daemon"],
        "cwd": str(info["cwd"]),
    }


def stage_addon(target_parent: Path, *, source: Path = ADDON_SOURCE, bridge_root: Path | None = None) -> Path:
    """Copy the add-on to `<target_parent>/cdmw_blender_bridge` atomically; return that folder.

    `bridge_root` and CDMW's launch command are written into the copy as `cdmw_home.json`,
    so an installed extension finds this CDMW's open links or launches CDMW when closed.
    """

    target_parent = Path(target_parent)
    target_parent.mkdir(parents=True, exist_ok=True)
    final = target_parent / ADDON_ID
    staging = target_parent / f".{ADDON_ID}.staging"
    if staging.exists():
        shutil.rmtree(staging)
    files = addon_files(source)
    if not files:
        raise BlenderBridgeLaunchError(f"Bundled CDMW Bridge add-on files were not found under {source}.")
    staging.mkdir(parents=True, exist_ok=True)
    source_root = files[0].parent if len(files) == 1 else Path(os.path.commonpath([str(p.parent) for p in files]))
    if Path(source).exists():
        source_root = Path(source)
    elif (source_root / "blender_manifest.toml").is_file():
        pass
    for path in files:
        destination = staging / path.relative_to(source_root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    if bridge_root is not None:
        import json

        launch_info = cdmw_launch_info()
        daemon_info = daemon_launch_info()
        (staging / "cdmw_home.json").write_text(
            json.dumps({
                "addon_version": addon_version(),
                "bridge_root": str(Path(bridge_root)),
                "cdmw_command": launch_info["command"],
                "cdmw_cwd": launch_info["cwd"],
                "daemon_command": daemon_info["command"],
                "daemon_cwd": daemon_info["cwd"],
            }),
            encoding="utf-8",
        )
    if final.exists():
        retired = target_parent / f".{ADDON_ID}.old"
        if retired.exists():
            shutil.rmtree(retired, ignore_errors=True)
        try:
            final.replace(retired)
        except OSError:
            shutil.rmtree(staging, ignore_errors=True)
            return final
        try:
            staging.replace(final)
        except OSError:
            if not final.exists() and retired.exists():
                try:
                    retired.replace(final)
                except OSError:
                    pass
            shutil.rmtree(staging, ignore_errors=True)
            raise
        shutil.rmtree(retired, ignore_errors=True)
    else:
        try:
            staging.replace(final)
        except OSError:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    return final


def child_environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The parent environment minus anything that would leak CDMW's Python or Qt into Blender."""

    source = dict(os.environ if base is None else base)
    system_temp = str(source.get("CDMW_SYSTEM_TEMP", "") or "").strip()
    frozen_root = str(getattr(sys, "_MEIPASS", "") or "")
    env = {}
    for name, value in source.items():
        upper = name.upper()
        if upper in _DROPPED_NAMES or upper.startswith(_DROPPED_PREFIXES):
            continue
        if upper == "PATH" and frozen_root:
            value = os.pathsep.join(part for part in value.split(os.pathsep)
                                    if part and not part.lower().startswith(frozen_root.lower()))
        env[name] = value
    # CDMW redirects its own TMP/TEMP/TMPDIR into workspace\temp; give Blender back
    # the system temp folder so Blender quit/autosave files stay out of CDMW's workspace.
    if system_temp:
        restored = False
        for key in list(env):
            if key.upper() in {"TEMP", "TMP", "TMPDIR"}:
                env[key] = system_temp
                restored = True
        if not restored:
            env["TEMP"] = system_temp
            env["TMP"] = system_temp
    return env


def launch_command(blender: str, launch_script: Path, link_root: Path, link_id: str, *,
                   blend_file: Path | None = None) -> list[str]:
    command = [str(blender)]
    if blend_file is not None and Path(blend_file).is_file():
        command.append(str(blend_file))
    command += ["--python", str(launch_script), "--", "--cdmw-link", str(link_root), "--cdmw-link-id", link_id]
    return command


def launch_detached(command: Sequence[str], *, env: Mapping[str, str] | None = None) -> int:
    """Start Blender on its own; return its pid. CDMW never waits on or stops it."""

    if not command or not Path(command[0]).is_file():
        raise BlenderBridgeLaunchError("The saved Blender program does not exist. Choose it again.")
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                    "close_fds": True, "env": dict(env) if env is not None else child_environment(),
                    "cwd": str(Path(command[0]).parent)}
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            process = subprocess.Popen(list(command), creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                       **kwargs)
        except OSError:
            # A job without breakaway rights: still detached from CDMW's console and group.
            process = subprocess.Popen(list(command), creationflags=flags, **kwargs)
    else:
        process = subprocess.Popen(list(command), start_new_session=True, **kwargs)
    return int(process.pid)


def _run(command: Sequence[str], *, stop_event=None, timeout: float = BUILD_TIMEOUT_SECONDS,
         env: Mapping[str, str] | None = None) -> tuple[int, str]:
    from cdmw.core.common import run_process_with_cancellation

    overrides = None
    if env is not None:
        overrides = {name: None for name in os.environ if name not in env}
        overrides.update(dict(env))
    code, out, err = run_process_with_cancellation(list(command), stop_event=stop_event, env_overrides=overrides,
                                                   timeout_seconds=timeout)
    return int(code), (out or "") + (err or "")


def build_extension(blender: str, source_dir: Path, output_dir: Path, *, stop_event=None) -> Path:
    """`blender --command extension build`; returns the zip. Touches no profile."""

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    for old in output_dir.glob(f"{ADDON_ID}-*.zip"):
        old.unlink()
    code, log = _run([blender, "--factory-startup", "--command", "extension", "build",
                      "--source-dir", str(source_dir), "--output-dir", str(output_dir)],
                     stop_event=stop_event, env=child_environment())
    zips = sorted(output_dir.glob(f"{ADDON_ID}-*.zip"))
    if code != 0 or not zips:
        raise BlenderBridgeLaunchError(f"Blender could not build the CDMW Bridge extension: {log.strip()[-600:]}")
    return zips[-1]


def validate_extension(blender: str, archive: Path, *, stop_event=None) -> str:
    code, log = _run([blender, "--factory-startup", "--command", "extension", "validate", str(archive)],
                     stop_event=stop_event, env=child_environment())
    if code != 0:
        raise BlenderBridgeLaunchError(f"Blender refused the CDMW Bridge extension: {log.strip()[-600:]}")
    return log


def install_extension(blender: str, archive: Path, *, stop_event=None, env: Mapping[str, str] | None = None) -> str:
    """Install into the user's own Blender profile. Only ever called from the user's explicit click."""

    code, log = _run([blender, "--command", "extension", "install-file", "--repo", "user_default", "--enable",
                      str(archive)], stop_event=stop_event, env=env if env is not None else child_environment())
    if code != 0:
        raise BlenderBridgeLaunchError(f"Blender could not install the CDMW Bridge extension: {log.strip()[-600:]}")
    return log


def install_or_update(blender: str, work_dir: Path, *, bridge_root: Path, stop_event=None,
                      env: Mapping[str, str] | None = None) -> dict:
    import json

    work_dir = Path(work_dir)
    staged = stage_addon(work_dir / "source", bridge_root=bridge_root)
    archive = build_extension(blender, staged, work_dir / "dist", stop_event=stop_event)
    validate_extension(blender, archive, stop_event=stop_event)
    log = install_extension(blender, archive, stop_event=stop_event, env=env)
    version = addon_version()
    (work_dir / "installed_meta.json").write_text(
        json.dumps({"addon_version": version, "archive": str(archive)}),
        encoding="utf-8",
    )
    return {"archive": str(archive), "version": version, "log": log.strip()[-2000:]}


__all__ = ["ADDON_ID", "ADDON_SOURCE", "BlenderBridgeLaunchError", "addon_files", "addon_version", "build_extension",
           "cdmw_launch_info", "child_environment", "daemon_launch_info", "install_extension", "install_or_update",
           "installed_addon_version", "launch_command", "launch_detached", "stage_addon", "validate_extension"]
