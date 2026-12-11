"""Read DMM's selection, file mapping and runtime requests without changing any of them."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
import shutil
import time

from cdmw.core.protected_roots import check_writable
from cdmw.services.dmm_runtime_mount import (
    MANIFEST_RELATIVE_PATH, installed_build, normalized_game_path, read_runtime_mount,
)

from .packages import sha


def backup(game: Path, dmm: Path | None, run: Path) -> dict:
    destination = run / "before"
    check_writable(destination)
    destination.mkdir()
    runtime = game / MANIFEST_RELATIVE_PATH.parent
    files = [runtime / n for n in ("manifest.tsv", "DmmRuntime.log", "mod_items.json", "mod_item_folders.json")]
    if dmm:
        files += [dmm / n for n in ("config.json", "config.json.bak", "mount_history.json", "mount_log.txt")]
    digests = {}
    for source in files:
        if source.is_file():
            data = source.read_bytes()
            (destination / source.name).write_bytes(data)
            digests[source.name] = sha(data)
    return digests


def selection(config: Path) -> dict:
    if not config.is_file():
        return {}
    values = json.loads(config.read_text(encoding="utf-8-sig"))
    return {k: values.get(k, []) for k in ("activeMods", "activeAsiMods", "activeTextures", "activeBrowserMods")}


def requests(log: str) -> Counter:
    # A mount log saying "files to serve" is not a request from the game.
    return Counter(normalized_game_path(path) for path in
                   re.findall(r"^\[[^\]\n]+\]\s+serve ([^\r\n]+)", log, flags=re.MULTILINE))


def fresh_log(log: Path, manifest: Path, previous_digest: str | None) -> bytes | None:
    if not log.is_file() or log.stat().st_mtime_ns <= manifest.stat().st_mtime_ns:
        return None
    data = log.read_bytes()
    if sha(data) == previous_digest or b"DmmRuntime " not in data or b"serving:" not in data:
        return None
    return data


def select_run(runs: list[Path], game: Path) -> Path:
    """Choose one run for the mounted package, even when testing several revisions."""
    roots = list(dict.fromkeys(run.resolve() for run in runs))
    if len(roots) == 1:
        return roots[0]
    mount = read_runtime_mount(game)
    if not mount or mount.problem:
        raise ValueError(mount.problem if mount else "No DMM runtime manifest found.")
    reports = [(root, json.loads((root / "report.json").read_text(encoding="utf-8"))) for root in roots]
    matches = [root for root, data in reports for package in data["packages"] if package["title"] in mount.mods]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        digest = sha((game / MANIFEST_RELATIVE_PATH).read_bytes())
        for root, data in reports:
            if digest == data["before"].get("manifest.tsv"):
                return root
    raise ValueError("Expected exactly one mounted package across the selected verification runs.")


def collect(run: Path, game: Path, dmm: Path | None, note: str = "", capture: Path | None = None) -> dict:
    """Save evidence only when the exact expected package wins in DMM."""
    report = json.loads((run / "report.json").read_text(encoding="utf-8"))
    before = report["before"]
    if tuple(report["build"]) != installed_build(game):
        raise ValueError("The game build has changed since this run. Rebuild the test packages.")
    mount = read_runtime_mount(game)
    manifest = game / MANIFEST_RELATIVE_PATH
    if not mount or mount.problem:
        raise ValueError(mount.problem if mount else "No DMM runtime manifest found.")
    mounted = manifest.read_bytes()
    if sha(mounted) == before.get("manifest.tsv"):
        same = None
        if dmm and "config.json" in before:
            same = selection(dmm / "config.json") == selection(run / "before" / "config.json")
        return {"baseline_manifest": True, "baseline_selection": same, "trial": None}
    matches = [p for p in report["packages"] if p["title"] in mount.mods]
    if len(matches) != 1:
        raise ValueError("Expected exactly one mounted package from this verification run.")
    package = matches[0]
    for key, row in package["files"].items():
        served = mount.files.get(key)
        if not served or served.mod != package["title"] or key in mount.duplicates:
            raise ValueError(f"Missing, shared or overridden test file: {key}")
        if sha(served.source.read_bytes()) != row["sha256"]:
            raise ValueError(f"DMM is serving different bytes for {key}")
    log = manifest.parent / "DmmRuntime.log"
    raw = fresh_log(log, manifest, before.get(log.name))
    counts = requests(raw.decode("utf-8", "replace")) if raw else Counter()
    seen = {key: counts[key] for key in package["files"]}
    if manifest.read_bytes() != mounted:
        raise ValueError("DMM changed mounts while collecting evidence. Check again.")
    result = {"trial": package["title"], "mount_hashes_verified": True,
              "fresh_runtime_log": raw is not None, "file_requests": seen,
              "unobserved": [key for key, count in seen.items() if not count],
              "visual_observation": note or None}
    if capture:
        if capture.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp") or not capture.is_file():
            raise ValueError("Provide a screenshot file in PNG, JPEG or WebP format.")
        if capture.stat().st_mtime_ns <= manifest.stat().st_mtime_ns:
            raise ValueError("That screenshot predates this mount.")
    target = run / "observations" / str(time.time_ns())
    check_writable(target)
    target.mkdir(parents=True)
    (target / manifest.name).write_bytes(mounted)
    if raw:
        (target / log.name).write_bytes(raw)
    if capture:
        image = target / ("game" + capture.suffix.lower())
        shutil.copyfile(capture, image)
        result["screenshot"] = image.name
    (target / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result
