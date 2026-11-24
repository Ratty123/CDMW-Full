# Domain

Owns pure rules and policies that should be testable without PySide widgets,
worker threads, or archive writes. Current domains cover archives, libraries,
live link, mesh, new-item authoring, packages, projects (`.cdmwproj`), conflicts, research,
and textures.

Keep side effects, UI presentation, long-running work, and external tool calls
outside this package. Services, core modules, workers, and UI features should
call domain rules instead of duplicating policy decisions.

`new_item/` owns the draft specification, collision-free identity allocation,
equipment-fit classification, effect values, placement transforms, and stable
validation findings. It knows no archive paths beyond immutable facts supplied
by the service snapshot and never performs a read or write itself.

`projects/` owns the `cdmwproj.json` document (`cdmw_project_v1`), its component kinds,
stages and presets, and the staged composition rules of the unified build. `conflicts/` owns
the DMM Conflict Inspector's winner, sibling and semantic rules, the five Patch Health tiers
and the path-anonymising report text. Both are pure: they read no file, DMM, or game.

`live_link/` owns the `live_link_v1` wire rules (`protocol.py`: strict JSON, closed keys, fences, deadlines, the ten operations and the 150-character staged path rule) and the `cdmw_live_link_promotion_v1` record (`promotion.py`). It performs no I/O. `schemas/live_link_v1.json` and `tests/fixtures/live_link_v1/cases.json` are its published contract; Crimson Live Edit's C++ reader runs the same cases.

Related tests: domain-specific tests plus architecture boundary guards under `tests/`.
