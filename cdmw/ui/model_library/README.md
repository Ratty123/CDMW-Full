# Model Library

Owns the Model Library tab, audit-result presentation, external model discovery
UI, and model-library preview coordination. Keep slow discovery or preview work
off the UI thread through the tab task worker. Inline preview preparation lives
in `cdmw/services/model_library_preview.py` and is imported inside that task,
not while the tab is constructed. Model Library creates the shared
Rust host only when a prepared package is ready, then promotes it after the
host reports `ready`; the unopened tab retains a lightweight placeholder.
Browse Archives preview remains an explicit manual action.

## Catalogue caches

Catalogue shard caches are keyed by their full source URL, so changing mirrors
cannot reuse another mirror's records. New catalogue IDs skip full-text deletion
scans; updates replace their previous searchable text. Nested ZIP extraction
caches live outside the verified outer tree and are reused only while both
archive contents and extracted files remain valid.

## Localization and preview controls

Runtime localization defers child-added processing until after construction.
Creating a task thread must not expose its incomplete PySide wrapper to the
localizer; the queued parent pass covers new widgets and actions together.

The shared preview host keeps its camera-control hint beneath the native viewport,
using the configured orbit and pan bindings. A package reset discards the previous
camera from state replay once the helper advertises semantic framing, including
the first startup handshake; later explicit camera commands remain authoritative.
Imported models initially face their broad plane, with the grid aligned behind
that plane. The framing axis participates in the package cache identity so an
earlier package cannot silently restore a different opening view.

## Imported material preservation

Imported glTF materials retain OPAQUE, MASK and BLEND independently from their
opacity factor. Blended triangles draw after opaque geometry in camera-depth
order, including during placement changes. Metallic/roughness factors multiply
their authored maps, and missing maps use glTF defaults; a constant base colour
does not inherit the missing-texture placeholder. Transmission/refraction remains
unsupported and is reported by the import diagnostics.

### Texture orientation and appearance

Scene imports (glTF/GLB/OBJ/DAE) normalize texture V, so the preparation step stamps
that orientation onto the preview meshes before the canonical package is written; the
Flip V control inverts the same value and rebuilds. Prepared packages are cached by an
identity covering source and referenced-resource content/revisions, selected ZIP member,
render settings, orientation, cache/compiler profile and app version. A valid hit is
accepted before scene import and returns its stored geometry/texture summary with the
package, so re-selecting a model or toggling Flip V back skips parsing and packaging.

An unsupported or incomplete dependency shape bypasses durable reuse rather than risking
stale rendering. OBJ identities include every declared texture map, including emissive,
normal, roughness, metallic and opacity maps. Uncached Rust packages are retired after
replacement or close; cancellation and stale delivery also release private packages.
Cleanup waits for live renderer leases and preserves durable entries. OBJ cache
discovery uses the importer's material-library and texture-path rules, including
same-stem MTL fallback, tab-separated or multiple libraries, and texture filenames with
spaces or map options.

### Geometry and texture package tiers

Pre-decoded external geometry is labelled `preview` inside the Rust document;
the manifest separately retains its true glTF, GLB, OBJ, DAE, or converted-FBX
source format. External images are deduplicated by source and texture role, then
encoded through one native DDS batch per package while preserving the existing
format, mip, memory-budget, cancellation, and atomic-publication contracts.
Non-PNG images (including JPEG, TGA, and WebP) are normalized to temporary RGBA
PNGs for the PNG-only native encoder; those intermediates are removed after
success, failure, or cancellation.
Their temporary preview copies are aspect-preservingly bounded to 2048 pixels;
the downloaded source images remain unchanged.

Inline packages use the shared Rust direct-texture tier: authored DDS resources
remain visible, while full PAC/PAC_XML material synthesis stays reserved for
surfaces that promote to the complete tier. Direct packages have their own
durable cache identity and cannot be mistaken for a full-material package.

## Import workers and ownership

ZIP discovery/extraction and generic Preview/Import path resolution run through
the Model Library task worker. Results are discarded when the selected row
changes. The shell imports scene geometry and scans texture/sidecar companions
in its cancellable utility worker before opening import setup; an archive
selection change invalidates the prepared result.

### Pure catalogue and scan rules

Immutable catalogue records, extension/status fields, URL normalization, and
download-candidate policy live in `cdmw/domain/library/models.py`. Scan,
catalogue, download, and extraction I/O is coordinated by `ModelLibraryService`.

Local scan normalization, bounded metadata reads, file/status probes, mirror
download-state filtering, column filtering, and sorting produce one immutable
prepared-row result in that same tracked task lane. The UI only rejects stale
request IDs and adds already-prepared rows in batches.
Checked models are restored by logical identity when sorting or refreshing rows.
Only models still visible in the rebuilt results remain checked for batch actions.
A scan or search requested while a task runs is queued behind it; a running
row-preparation, scan or search task is cancelled in its favour. Refreshes that are
not a submit (Reload, Clear filters, rescans) keep the last submitted query rather
than the typed draft. Selecting another row while an inline preview prepares
cancels that preview and previews the new row.
Leaving the tab pauses row application and automatic preview requests. Returning
resumes pending rows with their checked models and selection intact; explicit
downloads, imports and other started tasks continue in their existing workers.

## Layout and task state

`panels.py` builds one layout for both shells: a command strip (Local/Online,
Folders, Set Up..., search, Filters, Reload), a collapsible filter strip, then the
Folders lane, the results table and the selection pane, with a task row
(progress, latest status, result counts, Cancel) at the bottom.

- The library opens on Local, the user's own folders. The Folders lane is bounded to
  256-300 px, never scrolls horizontally, and shows only in Local.
- The online catalogue (called a mirror in the code) is set up in its own window,
  `online_catalogue.py`; an empty Online view offers it too.
- Actions, details and footers that need a selected model stay hidden until there is one.
- Column filters are positioned over their header sections and follow resizing
  and horizontal scrolling. Filters shows the active filter count while hidden.
- Folders and Filters visibility persist in `model_library/sources_visible` and
  `model_library/filters_visible`.
- Button groups in the narrow panes use `WrappingLayout`, so large fonts and long
  translations wrap instead of clipping.
- The empty-results message uses the catalogue status the tab already computed;
  the controller performs no filesystem checks.

## Deletion and preview icon workers

Confirmed local deletion also uses the tracked task lane. The worker revalidates
the approved root, the target's identity (path and file ID, so a replaced folder is
refused) and the downloaded-folder ownership marker, whose uid must match the
folder's `-<uid>` suffix. It plans recursively with cooperative cancellation before
mutation, removes links and junctions without entering them, then removes the
confirmed targets. Shutdown cancels and drains the owning task thread.

Generated preview icons capture only a detached framebuffer image on the UI
thread. Scaling, PNG encoding, collision-safe naming, and atomic publication run
in the same cancellable task lane; stale selections and shutdown suppress output
delivery and remove both unpublished temporary files and an icon published just
before the selection changed.
