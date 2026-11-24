# CDMW Bridge (Blender add-on)

The Blender side of CDMW's Blender Bridge. Blender loads it as an extension
(`cdmw_blender_bridge/blender_manifest.toml`: id `cdmw_blender_bridge`, name
"CDMW Bridge", minimum Blender 4.5.0). CDMW's service is
`cdmw/services/blender_bridge/`; its README holds the link contract.

## Layout

```
cdmw_blender_bridge/
  __init__.py             register / unregister (bpy imported lazily)
  blender_manifest.toml   extension manifest
  tested_versions.json    Blender versions with a passing proof on disk
  launch.py               entry point CDMW passes to Blender (--python)
  ui.py                   N-panel "CDMW Bridge" (tab "CDMW") and operators
  session.py              one linked session: hello, pump, send, dirty tracking
  blender_io.py           glTF import/export with pinned options; tags; collections
  autofix.py              ten undoable Auto-Fixers
  poses.py                Test Pose preview; Send always exports at Rest
  textures.py             role PNG send and in-place texture update
  i18n.py                 tr(): interface strings
  strings/<catalog>.json  translated interface strings, one file per catalog
  core/                   pure Python 3.11, no bpy and no cdmw; CDMW imports it too
    protocol.py mailbox.py registry.py checks.py features.py glb_verify.py textures.py
```

Rules: `core/` never imports `bpy` or `cdmw`; the rest of the add-on never imports
`cdmw` (a test parses the whole add-on as Python 3.11). Every geometry-changing
operator is registered with `UNDO`. Nothing here saves Blender preferences.

## Testing against Blender

Only versions listed in `tested_versions.json` are "tested"; any other version
shows an "untested version" note and must pass the feature check on its glTF
options. Run `scripts/test_blender_bridge.ps1 -Blender <blender.exe> [-WithWindow]`
to prove a version. Today: 5.1.1.

## Interface text and translation catalogs

All translatable interface text goes through `i18n.tr(text, **values)`, which looks
the English source up in `strings/<catalog>.json` and falls back to the source.
Placeholders such as `{count}` are kept exactly; a translation must keep every
placeholder name.

Catalogs use the CDMW app's names (`cdmw/resources/localization/`):
`de`, `es-419`, `es-ES`, `fr`, `it`, `ja`, `ko`, `pl`, `pt-BR`, `tr`, `zh-Hans`, `zh-Hant`. English needs no
file. Blender's own list has one Spanish (`es`), which loads `es-ES`; `es-419` loads when the effective
locale of an Automatic language names a Latin American region (for example `es_MX`).

Blender's language preference maps to a catalog by an explicit table, not by the
part before `_`:

| Blender `view.language` | Catalog |
|---|---|
| `de_DE` | `de` |
| `es` (Blender has no regional Spanish) | `es-ES` |
| `fr_FR`, `it_IT`, `ja_JP`, `ko_KR`, `pl_PL`, `tr_TR` | `fr`, `it`, `ja`, `ko`, `pl`, `tr` |
| `pt_BR`, `pt_PT` | `pt-BR` |
| `zh_HANS`, `zh_HANT` | `zh-Hans`, `zh-Hant` |
| `DEFAULT` (Automatic) | the effective locale from `bpy.app.translations.locale`, then the table above |
| anything else, or the Interface translation switch off | English |

`i18n.catalog_for` implements this table and `tests/test_blender_bridge_i18n.py` checks it and every
catalog (all source strings, placeholders, no English fallback) without Blender. The mapping has not
been tried in a running Blender, and `bpy.app.translations.locale` for Automatic is unconfirmed.

Not yet wrapped in `tr()`: operator labels and descriptions, the "Include modified
textures" property, the Send-check messages in `core/checks.py` (translate by check
code, not by the finished sentence), and the raw state, sync, route and outcome words
inside translated templates. These stay English until they are wrapped; the catalogs hold the
`tr()` strings only (38 at present, found by walking the add-on's syntax tree).

`strings/` is copied with the rest of the add-on by `launcher.stage_addon` and
included by `blender extension build` (the manifest excludes only `__pycache__/`,
`*.pyc` and dotfiles). Frozen CDMW builds need a data entry in the PyInstaller spec
for the whole add-on folder; confirm it before shipping catalogs.
