"""Morph & Refit Batch Multi-Outfit Refit Queue: one recipe, many outfits, one body.

Each outfit runs the same pipeline the editor does, headless and in its own
folder: open the outfit, Load body (with the recipe's cross-body port), bind
every outfit Part, Fit to body, measure the fit, Bake, Finish, and Build Mod
with the recipe's jiggle transfer and body hiding. An outfit that fails is
reported and the queue carries on with the next; a cancelled queue stops
before the next stage. Outfits that pass (with or without warnings) can be
bundled as one DMM pack folder: ``dmm_pack.json`` plus one mod folder per
outfit, so DMM shows one card whose tick enables every outfit while each stays
switchable. Nothing is written to the game or to DMM's library.

Run :func:`run_refit_batch` off the UI thread (``cdmw.workers.mesh_refit_batch_worker``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
from types import SimpleNamespace

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.refit_batch import (
    CANCELLED, FAILED, MAX_BATCH_OUTFITS, PASS, WARN, RefitBatchItemResult, RefitBatchRecipe, body_clearance,
    classify, requested_clearance, summarise,
)
from cdmw.models import RunCancelled


@dataclass(frozen=True)
class RefitBatchOutfit:
    """One outfit PAC: its archive entry, bytes and the archive set its skeleton comes from."""

    entry: object
    data: bytes
    dependencies: object | None = None


@dataclass(frozen=True)
class RefitBatchRequest:
    request_id: int
    recipe: RefitBatchRecipe
    body_entry: object
    body_data: bytes
    outfits: tuple[RefitBatchOutfit, ...]
    work_root: Path
    body_dependencies: object | None = None
    bundle_root: Path | None = None
    bundle_title: str = "Refit outfits"

    def __post_init__(self):
        if not self.outfits or len(self.outfits) > MAX_BATCH_OUTFITS:
            raise ValueError(f"A batch holds 1 to {MAX_BATCH_OUTFITS} outfits.")
        paths = [str(o.entry.path).casefold() for o in self.outfits]
        if len(set(paths)) != len(paths):
            raise ValueError("The batch lists an outfit twice.")
        if str(self.body_entry.path).casefold() in paths:
            raise ValueError("The target body cannot also be an outfit.")


@dataclass
class RefitBatchReport:
    request_id: int
    results: list[RefitBatchItemResult] = field(default_factory=list)
    bundle_path: str = ""
    bundle_note: str = ""
    cancelled: bool = False

    @property
    def counts(self) -> dict[str, int]:
        return summarise(self.results)

    def flagged(self) -> list[RefitBatchItemResult]:
        return [result for result in self.results if result.flagged]

    def to_dict(self) -> dict[str, object]:
        return {"request_id": self.request_id, "counts": self.counts, "cancelled": self.cancelled,
                "bundle_path": self.bundle_path, "bundle_note": self.bundle_note,
                "outfits": [result.to_dict() for result in self.results]}


def _snapshot(service_type, data: bytes, path: str):
    service = service_type()
    mesh = service.load_mesh_bytes(data, path, run_roundtrip=True)
    session_id = service.open_edit_session(mesh, mode="edit").session_id
    try:
        return service.capture_export_snapshot(session_id)
    finally:
        service.close_edit_session(session_id, force_without_saving=True)


class _MergedDependencies:
    """Resolve candidate entries across primary outfit and fallback body dependency sets."""

    def __init__(self, primary, secondary):
        self._sources = tuple(src for src in (primary, secondary) if src is not None)
        merged_paths: dict[str, list[object]] = {}
        seen_paths: dict[str, set[tuple[str, str, int]]] = {}
        merged_bases: dict[str, list[object]] = {}
        seen_bases: dict[str, set[tuple[str, str, int]]] = {}
        for source in self._sources:
            for attr, dst_map, seen_map in (
                ("entries_by_normalized_path", merged_paths, seen_paths),
                ("entries_by_basename", merged_bases, seen_bases),
            ):
                mapping = getattr(source, attr, None)
                if not isinstance(mapping, Mapping):
                    continue
                for key, bucket in mapping.items():
                    target = dst_map.setdefault(key, [])
                    seen = seen_map.setdefault(key, set())
                    for entry in bucket or ():
                        dedup = (
                            str(getattr(entry, "path", "") or ""),
                            str(getattr(entry, "paz_file", "") or ""),
                            int(getattr(entry, "offset", 0) or 0),
                        )
                        if dedup not in seen:
                            seen.add(dedup)
                            target.append(entry)
        self.entries_by_normalized_path = merged_paths
        self.entries_by_basename = merged_bases

    def entry_for_path(self, rel_path: str):
        for source in self._sources:
            finder = getattr(source, "entry_for_path", None)
            if callable(finder):
                found = finder(rel_path)
                if found is not None:
                    return found
        key = str(rel_path or "").replace("\\", "/").strip("/").lower()
        return next(iter(self.entries_by_normalized_path.get(key, ())), None)

    def resolve(self, rel_path: str):
        seen: set[int] = set()
        merged: list = []
        for source in self._sources:
            resolver = getattr(source, "resolve", None)
            items = resolver(rel_path) if callable(resolver) else ()
            for entry in items or ():
                marker = id(entry)
                if marker not in seen:
                    seen.add(marker)
                    merged.append(entry)
        return tuple(merged)

    def __getattr__(self, name: str):
        for source in self._sources:
            if hasattr(source, name):
                return getattr(source, name)
        raise AttributeError(name)


def _merge_batch_dependencies(outfit_deps, body_deps):
    if outfit_deps is not None and body_deps is not None and outfit_deps is not body_deps:
        return _MergedDependencies(outfit_deps, body_deps)
    return outfit_deps if outfit_deps is not None else body_deps


class _Run:
    """One outfit's headless editing session; always closed."""

    def __init__(self, outfit: RefitBatchOutfit, root: Path):
        from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
        from cdmw.services.mesh_service import MeshService

        self.service = MeshService()
        mesh = self.service.load_mesh_bytes(outfit.data, str(outfit.entry.path), run_roundtrip=True)
        self.view = self.service.open_edit_session(mesh, mode="edit")
        try:
            if self.view.output_policy != "exact_game_asset":
                raise ValueError("The outfit cannot be written back exactly (not an exact game asset).")
            self.parts = tuple(range(len(mesh.submeshes)))
            self.editor = RustMeshAuthoringSession.create(
                SimpleNamespace(mesh_service=self.service, active_session_id=self.view.session_id), root,
                process_generation=1)
            self._request_id = 0
        except Exception:
            self.close()
            raise

    def request(self, event: str) -> dict:
        from cdmw.services.mesh_rust_authoring import RUST_MESH_EDITOR_PROTOCOL

        self._request_id += 1
        return {"event": event, "protocol": RUST_MESH_EDITOR_PROTOCOL, "session_id": self.editor.session_id,
                "request_id": self._request_id,
                "base_revision": self.editor.shadow_service.session_view(self.editor.shadow_session_id).revision,
                "process_generation": self.editor.process_generation}

    def command(self, name: str, arguments: dict, *, stop_event=None) -> dict:
        import inspect

        request = self.request("command_request")
        request.update(command=name, arguments=arguments)
        sig = inspect.signature(self.editor.run_command)
        accepts_stop = "stop_event" in sig.parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        result = self.editor.run_command(request, stop_event=stop_event) if accepts_stop else self.editor.run_command(request)
        if not isinstance(result, dict):
            raise ValueError(f"{name} returned no state.")
        status = str(result.get("status", "ok") or "ok")
        if status not in {"ok", "accepted"} or result.get("error"):
            raise ValueError(f"{name}: {result.get('error') or status}")
        # Each native action reports its own status; a refused Fit must not be baked and built.
        actions = result.get("result")
        for action in actions if isinstance(actions, list) else ():
            if isinstance(action, dict) and str(action.get("status", "ok")) not in {"ok", "accepted", "unchanged"}:
                raise ValueError(f"{name}: {action.get('error') or action.get('status')}")
        return result

    def close(self) -> None:
        editor = getattr(self, "editor", None)
        if editor is not None:
            try:
                editor.cancel()
            except Exception:  # noqa: BLE001 - teardown must not hide the outfit's own result
                pass
        try:
            self.service.close_edit_session(self.view.session_id, force_without_saving=True)
        except Exception:  # noqa: BLE001
            pass


def refit_one_outfit(request: RefitBatchRequest, outfit: RefitBatchOutfit, root: Path, *, stop_event=None,
                     progress: Callable[[str], None] | None = None) -> RefitBatchItemResult:
    """Fit, check and build one outfit; never raises for the outfit's own failure."""
    from cdmw.services.mesh_service import MeshService
    from cdmw.workers.mesh_archive_refit_worker import ArchiveRefitPreviewLease
    from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker

    result = RefitBatchItemResult(str(outfit.entry.path))
    say = progress or (lambda _message: None)
    run = None
    try:
        raise_if_cancelled(stop_event, "Batch cancelled.")
        say("Opening the outfit...")
        run = _Run(outfit, root / "session")
        body = _snapshot(MeshService, request.body_data, str(request.body_entry.path))
        raise_if_cancelled(stop_event, "Batch cancelled.")
        say("Loading the body...")
        merged_deps = _merge_batch_dependencies(outfit.dependencies, request.body_dependencies)
        # The lease carries the archive set the Fit's reference lookup reads; no preview cache.
        lease = (ArchiveRefitPreviewLease(SimpleNamespace(material_package_lease=None), merged_deps)
                 if merged_deps is not None else None)
        arguments = {"role": "body", "_primary_entry": outfit.entry, "_archive_entry": request.body_entry,
                     "_archive_snapshot": body, "_archive_preview_lease": lease}
        if request.recipe.cross_body is not None:
            arguments["_cross_body"] = request.recipe.cross_body.to_dict()
        run.command("refit_choose_archive", arguments, stop_event=stop_event)
        run.command("refit_bind", {"submesh_indices": list(run.parts)}, stop_event=stop_event)
        raise_if_cancelled(stop_event, "Batch cancelled.")
        say("Fitting to the body...")
        fitted = run.command("refit_fit_to_body", {"reference_body": request.recipe.reference_body,
                                                   "body_weights": request.recipe.body_weights},
                             stop_event=stop_event)
        result.fit_notes = [str(line) for line in _diagnostic_lines(fitted)]
        diagnostics = run.editor.shadow_service.refit_diagnostics(run.editor.shadow_session_id, run.parts)
        clearance = body_clearance(diagnostics)
        if clearance is not None:
            result.minimum_distance = float(clearance["minimum_distance"])
            offset = clearance.get("minimum_normal_offset")
            result.minimum_offset = float(offset) if isinstance(offset, (int, float)) else None
            result.samples = int(clearance.get("evaluated_sample_count", 0) or 0)
        else:
            result.fit_notes.append("The fit check was not available for this outfit.")
        result.clearance = requested_clearance(diagnostics)
        run.command("morph_bake", {}, stop_event=stop_event)
        run.editor.finish(run.request("finish_request"), stop_event=stop_event)
        raise_if_cancelled(stop_event, "Batch cancelled.")
        say("Building the mod...")
        errors, completed = [], []
        worker = MeshDirectOutputWorker(
            request.request_id, run.service, run.editor.authoritative_session_id, outfit.entry, kind="loose_mod",
            output_path=root / "mod", manager_profile="dmm",
            jiggle_transfer=request.recipe.jiggle, body_hiding=request.recipe.body_hiding)
        if stop_event is not None:
            worker.stop_event = stop_event
        worker.error.connect(lambda _id, message: errors.append(str(message)))
        worker.cancelled.connect(lambda _id, message: errors.append("cancelled"))
        worker.completed.connect(lambda _id, built: completed.append(built))
        worker.run()
        if "cancelled" in errors:
            raise RunCancelled("Batch cancelled.")
        if errors or not completed:
            raise ValueError(errors[0] if errors else "Build Mod returned nothing.")
        built = completed[0]
        result.warnings.extend(note for note in tuple(getattr(built, "notes", ()) or ())
                               if _is_warning(note))
        result.output_files = sorted(str(path.relative_to(root / "mod")).replace("\\", "/")
                                     for path in (root / "mod").rglob("*") if path.is_file())
        result.status = classify(result.minimum_distance, result.minimum_offset, result.clearance, result.warnings)
    except RunCancelled:
        result.status, result.reason = CANCELLED, "The queue was cancelled before this outfit finished."
    except Exception as exc:  # noqa: BLE001 - one outfit's failure never stops its siblings
        result.status, result.reason = FAILED, _failure_text(exc)
    finally:
        if run is not None:
            run.close()
    return result


def _failure_text(exc: Exception) -> str:
    """The reason for the list. A queue fits every part, so the editor's own advice needs the editor."""
    text = str(exc)
    if "need more than 75 seconds" in text:
        return ("This outfit needs more than 75 seconds to fit. Open it in the Mesh Editor and set "
                "Clearance or Tightness for fewer parts at a time.")
    return text if text and isinstance(exc, (RuntimeError, ValueError)) else f"{type(exc).__name__}: {exc}"


def _diagnostic_lines(result) -> list[str]:
    state = result.get("state", {}) if isinstance(result, dict) else {}
    refit = state.get("morph_refit", {}) if isinstance(state, dict) else {}
    lines = refit.get("diagnostics", ()) if isinstance(refit, dict) else ()
    return [line for line in lines if isinstance(line, str)][:12]


def _is_warning(note: str) -> bool:
    text = str(note).casefold()
    return any(word in text for word in ("lacks", "were cut", "unproven", "not added", "keeps unused", "changed nothing"))


_FOLDER = re.compile(r"[^A-Za-z0-9._ -]+")


def bundle_outfits(report: RefitBatchReport, work_root: Path, bundle_root: Path, title: str) -> Path:
    """One DMM pack folder: ``dmm_pack.json`` and a mod folder per passing outfit, published atomically."""
    ready = [(index, result) for index, result in enumerate(report.results) if result.status in {PASS, WARN}]
    if not ready:
        raise ValueError("No outfit passed, so there is nothing to bundle.")
    bundle_root = Path(bundle_root)
    if bundle_root.exists():
        raise FileExistsError(f"The bundle folder already exists: {bundle_root}")
    bundle_root.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{bundle_root.name}.staging-", dir=bundle_root.parent))
    try:
        names = set()
        for index, result in ready:
            stem = _FOLDER.sub("_", PurePosixPath(result.outfit).stem)[:60] or f"outfit_{index}"
            name = stem
            suffix = index
            while name.casefold() in names:
                name = f"{stem}_{suffix}"
                suffix += 1
            names.add(name.casefold())
            shutil.copytree(work_root / f"{index:03d}" / "mod", staging / name)
        pack = {"title": title, "name": title, "version": "1.0", "author": "",
                "description": f"{len(ready)} outfits refitted by CDMW Morph & Refit (experimental)."}
        (staging / "dmm_pack.json").write_text(json.dumps(pack, indent=2) + "\n", encoding="utf-8")
        os.replace(staging, bundle_root)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return bundle_root


def run_refit_batch(request: RefitBatchRequest, *, stop_event=None,
                    on_item_started: Callable[[int, str], None] | None = None,
                    on_item_progress: Callable[[int, str], None] | None = None,
                    on_item_finished: Callable[[int, RefitBatchItemResult], None] | None = None) -> RefitBatchReport:
    """Every outfit in order; each in ``work_root/<index>``. Cancellation marks the rest cancelled."""
    report = RefitBatchReport(request.request_id)
    Path(request.work_root).mkdir(parents=True, exist_ok=True)
    for index, outfit in enumerate(request.outfits):
        if stop_event is not None and stop_event.is_set():
            report.cancelled = True
            report.results.append(RefitBatchItemResult(str(outfit.entry.path), CANCELLED,
                                                       reason="The queue was cancelled first."))
            continue
        if on_item_started:
            on_item_started(index, str(outfit.entry.path))
        root = Path(request.work_root) / f"{index:03d}"
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        result = refit_one_outfit(request, outfit, root, stop_event=stop_event,
                                  progress=(lambda message, i=index: on_item_progress(i, message))
                                  if on_item_progress else None)
        report.results.append(result)
        report.cancelled = report.cancelled or result.status == CANCELLED
        if on_item_finished:
            on_item_finished(index, result)
    if request.bundle_root is not None and not report.cancelled:
        try:
            report.bundle_path = str(bundle_outfits(report, Path(request.work_root), request.bundle_root,
                                                    request.bundle_title))
        except (OSError, ValueError) as exc:
            report.bundle_note = str(exc)
    elif request.bundle_root is not None:
        report.bundle_note = "The queue was cancelled, so no bundle was written."
    return report


__all__ = [
    "RefitBatchOutfit", "RefitBatchReport", "RefitBatchRequest", "bundle_outfits", "refit_one_outfit",
    "run_refit_batch",
]
