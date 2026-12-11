# Verify the Mesh Editor on installed assets

This developer tool checks CDMW's editors and file writers using Kliff's outfit **0054**. The default packages leave hair and hair textures unchanged. An optional trial trims the existing **0022** hairstyle.

The tool reads the local archives and writes files to a separate run folder. It runs Blender in the background for the belt edit. It never launches the game, modifies installed archives, changes the DMM selection or mounts a mod.

## Build and stage

From a source checkout, use the CDMW development environment with the C++ mesh core and texture helper. The default run also needs Blender. Use a new run directory each time.

```powershell
python -m scripts.mesh_verification build --output build/verify-01 --blender "C:\Program Files\Blender Foundation\Blender 5.1\blender.exe" --stage
```

- Omit `--stage` for local output only. DMM's configuration supplies the game and mods paths. Use `--game` and `--dmm` for other installations. An explicit `--game` can be used without DMM for local output.
- Add `--checks` to run the Python regression suites and focused native controls before staging. This option needs an offline-ready Rust toolchain for `tools/rust_mesh_lab`. Fixture tests use the repository's normal exclusions for windowed, timing and installed-game checks. The verification cases always read the installed assets.
- Use `--belts-only` for two independent outfit options with stock hair and trousers. Brown Belt contains the edited upper mesh. Pink Belts includes the fitted tunic mesh and the belt material settings.
- Use `--case existing` for a small tip lift on the installed 0022 hairstyle. It edits the existing card positions directly, checks the original guides and bindings, verifies triangle orientation, and compares every other byte. This exercises the PAC writer independently of the grooming UI. It does not create a new hairstyle.
- For isolated comparisons, repeat `--case` with any of `refit`, `blender`, `shader`, `cloth`, `jiggle` or `existing`. For example, `--case shader --case cloth` produces two independent packages. Only the Blender case needs Blender.
- Every run has its own ID. Existing mod folders are preserved. A failed case, unchanged output, overlapping file paths, failed readback or failed regression suite blocks staging. Temporary export history belongs to the runner's private profile.

## Mount and compare

Keep a control view of the same save and outfit. In DMM, refresh the library, enable **one** Verify package, mount and launch. Close the game before switching. Each default package edits the same upper-body mesh in a different way.

| Package | What to check |
|---|---|
| A Fit and Materials | Fitted chest and bright pink belts. Watch the shoulders and waist while turning and at different distances. |
| B Belt and Cloth | A slimmer upper belt and new trouser cloth guides. Check the fit from behind and below. Jog and stop with the knees visible. |
| C Tunic Motion | The test removes the tunic's jiggle contribution. Compare the hem under identical movement. |

The refit uses the stock body as reference and exports the garment. Crossing measurements describe proper triangle crossings in one pose. Check the reported residual overlaps in motion. The Blender edit narrows the waist band by 10% and brings it 1% closer around the waist at LOD0. Readback compares its surface distances and intersections to the original.

## Record what actually loaded

Before changing the mount, run the following command. The note and screenshot are optional. Supply only a screenshot from this mount.

```powershell
python -m scripts.mesh_verification collect --run build/verify-01 --note "A, daylight, belt clips on turn" --capture C:\Screens\trial.png
```

The collector checks the game build and exact served bytes against the test package. It reports fresh DMM file requests separately from user observations. Missing or stale runtime evidence never counts as a visual pass. Results, logs and any supplied screenshot go into a new `observations` directory under the run and appear in `REPORT.md`. When comparing revisions, repeat `--run` for each folder to select the matching mount automatically.

You can still use `collect` on older runs, including retired hairstyle trials. Keep their original `report.json` and package files. The collector uses the saved package names and hashes and requires the same installed game build.

To finish, disable the Verify packages and remount the original selection. Run `collect` again to compare the original manifest and active selections. The `before` folder contains the original local configuration and mount evidence. Keep it private, along with generated game assets. Inspect `REPORT.md` for test order, `report.json` for file hashes and `logs` for checks and measurements. The packages are local test artifacts for this game build.
