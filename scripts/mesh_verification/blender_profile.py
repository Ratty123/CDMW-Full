"""Verify the profile that Blender actually resolved before running an offline check."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

from cdmw.services.blender_bridge.launcher import child_environment


_PATHS = ("CONFIG", "EXTENSIONS", "SCRIPTS", "DATAFILES")
_PROBE = """
import bpy, json
print("CDMW_PROFILE=" + json.dumps({key: bpy.utils.user_resource(key)
      for key in ("CONFIG", "EXTENSIONS", "SCRIPTS", "DATAFILES")}))
"""


def isolated_environment(blender: str | Path, profile: Path) -> dict[str, str]:
    """Create fresh resources and reject missing, inherited or redirected user paths."""
    root = profile.resolve()
    root.mkdir(parents=True, exist_ok=False)
    env = {k: v for k, v in child_environment().items() if not k.upper().startswith("BLENDER_USER_")}
    env["BLENDER_USER_RESOURCES"] = str(root)
    for key in _PATHS:
        path = root / key.lower()
        path.mkdir()
        env["BLENDER_USER_" + key] = str(path)
    probe = subprocess.run(
        [str(blender), "--background", "--factory-startup", "--python-exit-code", "31",
         "--python-expr", _PROBE], env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60, check=True,
    )
    line = next((s for s in probe.stdout.splitlines() if s.startswith("CDMW_PROFILE=")), None)
    paths = json.loads(line.partition("=")[2]) if line else {}
    for key in _PATHS:
        if not paths.get(key) or Path(paths[key]).resolve() != root / key.lower():
            raise RuntimeError(f"Blender did not isolate {key.lower()} in the test profile. Check cancelled.")
    return env
