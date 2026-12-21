param(
    [ValidateSet("smoke", "stability", "responsiveness", "archive", "texture", "mesh", "mesh-contract", "mesh-native", "mesh-unit", "rust-mesh-lab-unit", "rust-mesh-lab-gpu", "rust-mesh-lab-stress", "journeys", "full")]
    [string]$Area = "smoke",
    [string]$GameRoot = "",
    [string]$PytestBaseTemp = "",
    [string]$JUnitDirectory = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Python = if (Test-Path -LiteralPath $VenvPython) { $VenvPython } else { "python" }

$TestsByArea = @{
    # End-to-end journeys, the P1 parity cases and the P0 budgets through the
    # automation bridge. They read the installed game and take tens of minutes,
    # so they run only when asked, like smoke. CDMW_JOURNEY_BASE_PROFILE names
    # the profile whose settings file points at the game.
    journeys = @(
        "tests/journeys/test_journeys.py",
        "tests/journeys/test_parity.py",
        "tests/journeys/test_budgets.py"
    )
    smoke = @(
        "tests/test_qt_test_cleanup.py",
        "tests/test_runtime_dependency_smoke.py",
        "tests/test_restructure_runtime_regression_smoke.py",
        "tests/test_new_item_read_failure.py",
        "tests/test_archive_patch_preflight.py",
        "tests/test_archive_mutation_service.py",
        "tests/test_archive_output_path_safety.py",
        "tests/test_build_metadata.py",
        "tests/test_process_lifecycle.py"
    )
    stability = @(
        "tests/test_runtime_dependency_smoke.py",
        "tests/test_utility_task_refusal_logging.py",
        "tests/test_hang_watchdog_keeps_reporting.py",
        "tests/test_pyinstaller_temp_cleanup.py",
        "tests/test_startup_archive_path_async.py",
        "tests/test_settings_tab_flush_persistence.py",
        "tests/test_profile_controller.py",
        "tests/test_asset_authoring_service.py",
        "tests/test_packaged_bundled_helper_reporting.py",
        "tests/test_shell_app_startup.py",
        "tests/test_shell_startup_controller.py"
    )
    responsiveness = @(
        "tests/test_attachment_async_io.py",
        "tests/test_character_context.py",
        "tests/test_translation_studio.py",
        "tests/test_mesh_dotnet_stroke_protocol_flow.py",
        "tests/test_lazy_texture_workflow_panels.py",
        "tests/test_asset_authoring_workers.py",
        "tests/test_localization_async_io.py",
        "tests/test_localization_catalog_contracts.py",
        "tests/test_compact_shell.py"
    )
    archive = @(
        "tests/test_archive_browser_virtual_model.py",
        "tests/test_archive_browser_filters.py",
        "tests/test_archive_caches.py",
        "tests/test_archive_game_update_evidence.py",
        "tests/test_progressive_archive_preview.py",
        "tests/test_release_inspired_improvements.py",
        "tests/test_scene_import_policy.py",
        "tests/test_archive_preview_request_coalescing.py",
        "tests/test_archive_remote_window_bridge.py",
        "tests/test_archive_remote_preview_dependencies.py",
        "tests/test_archive_remote_finder_dialog.py",
        "tests/test_archive_d3d11_process_lifecycle.py",
        "tests/test_archive_output_path_safety.py",
        "tests/test_archive_patch_preflight.py",
        "tests/test_archive_mutation_service.py",
        "tests/test_archive_overlay_install.py",
        "tests/test_archive_entry_addition.py",
        "tests/test_pappt_format.py",
        "tests/test_paloc_format.py",
        "tests/test_paloc_container.py",
        "tests/test_stringinfo_table.py",
        "tests/test_iteminfo_row.py",
        "tests/test_storeinfo_table.py",
        "tests/test_item_model_family.py",
        "tests/test_item_icon_addition.py",
        "tests/test_new_item_spec.py",
        "tests/test_itemgroupinfo_table.py",
        "tests/test_new_item_service.py",
        "tests/test_new_item_golden.py",
        "tests/test_multichangeinfo_table.py",
        "tests/test_pathc_format.py",
        "tests/test_prefab_component_graft.py",
        "tests/test_item_icon_registry.py",
        "tests/test_pac_xml_standard_material.py",
        "tests/test_new_item_materials.py",
        "tests/test_effect_binary.py",
        "tests/test_effect_catalogue.py",
        "tests/test_new_item_effect_targets.py",
        "tests/test_effect_placement_preview.py",
        "tests/test_effect_edit.py",
        "tests/test_placement_studio_move_dialog.py",
        "tests/test_placement_studio_move_apply.py"
    )
    texture = @(
        "tests/test_texture_native_backend.py",
        "tests/test_texture_workflow_guardrails.py",
        "tests/test_lazy_texture_workflow_panels.py",
        "tests/test_asset_authoring_workers.py",
        "tests/test_static_texture_replacement.py"
    )
    "mesh-contract" = @(
        "tests/test_mesh_rust_archive_texture_launch.py",
        "tests/test_mesh_rust_embedding.py",
        "tests/test_rust_mesh_editor_control_contract.py",
        "tests/test_dotnet_preview_shared_host.py",
        "tests/test_rust_preview_production_cutover.py"
    )
    "mesh-native" = @(
        "tests/test_native_mesh_interaction_abi.py",
        "tests/test_mesh_native_operation_coverage.py",
        "tests/test_mesh_native_session_recovery.py",
        "tests/test_native_mesh_editor_session.py",
        "tests/test_mesh_service_editing.py"
    )
    "mesh-unit" = @(
        "tests/test_mesh_editor_replacement.py",
        "tests/test_mesh_editor_replacement_materials.py",
        "tests/test_mesh_editor_replacement_formats.py",
        "tests/test_mesh_editor_replacement_regressions.py",
        "tests/test_mesh_editor_replacement_sequences.py",
        "tests/test_mesh_replacement_neutral.py",
        "tests/test_mesh_rust_replacement.py",
        "tests/test_mesh_builder_runtime_wiring.py",
        "tests/test_mesh_builder_construction_lifecycle.py",
        "tests/test_mesh_builder_construction_invariants.py",
        "tests/test_mesh_rust_authoring.py",
        "tests/test_mesh_rust_authoring_exact_output.py",
        "tests/test_mesh_rust_archive_texture_launch.py",
        "tests/test_mesh_rust_embedding.py",
        "tests/test_mesh_rust_editor_selection.py",
        "tests/test_mesh_rust_morph_safety.py",
        "tests/test_rust_mesh_editor_control_contract.py",
        "tests/test_dotnet_preview_shared_host.py",
        "tests/test_rust_preview_production_cutover.py",
        "tests/test_mesh_service_editing.py",
        "tests/test_mesh_native_operation_coverage.py",
        "tests/test_mesh_native_session_recovery.py",
        "tests/test_native_mesh_editor_session.py",
        "tests/test_mesh_topology_provenance.py",
        "tests/test_native_mesh_topology_provenance.py",
        "tests/test_mesh_topology_rebuild_integration.py",
        "tests/test_mesh_geometry_layers.py",
        "tests/test_mesh_morph_service.py",
        "tests/test_mesh_refit_live_exclusions.py",
        "tests/test_static_skin_weight_export.py",
        "tests/test_mesh_output_policy.py",
        "tests/test_mesh_editor_controller.py",
        "tests/test_mesh_editor_action_bar.py",
        "tests/test_mesh_editor_direct_mode.py",
        "tests/test_mesh_rust_finish_lifecycle.py",
        "tests/test_mesh_editor_nonblocking_close.py",
        "tests/test_mesh_editor_ui_state.py",
        "tests/test_mesh_editor_ui_state_bridge.py",
        "tests/test_pbd_cloth_preview.py",
        "tests/test_archive_preview_texture_binding.py",
        "tests/test_archive_preview_request_coalescing.py",
        "tests/test_model_library_preview.py",
        "tests/test_new_item_item_preview.py",
        "tests/test_effect_placement_preview.py",
        "tests/test_effect_placement_dialog.py",
        "tests/test_material_sidecar_editor.py",
        "tests/test_static_replacement_selection_commits.py",
        "tests/test_attachment_async_io.py"
    )
}

Set-Location -LiteralPath $RepoRoot

$RealMeshScenario = "real-archive-rust-preview-smoke"
$PytestTempArgs = @()
if ($PytestBaseTemp) {
    $PytestTempArgs = @("-p", "no:cacheprovider", "--basetemp=$PytestBaseTemp")
}

if ($JUnitDirectory -and $Area -in @("mesh", "journeys", "rust-mesh-lab-unit", "rust-mesh-lab-gpu", "rust-mesh-lab-stress")) {
    throw "JUnit reporting is only supported for offline pytest areas."
}

if ($Area -eq "full") {
    Write-Host "Collecting the complete non-visual pytest suite with $Python"
    $CollectionOutput = @(& $Python -X faulthandler -m pytest @PytestTempArgs --collect-only -q)
    $CollectionExitCode = $LASTEXITCODE
    if ($CollectionExitCode -ne 0) {
        $CollectionOutput | Select-Object -Last 60 | Write-Output
        exit $CollectionExitCode
    }
    $ConfiguredTests = @($CollectionOutput | ForEach-Object {
        if ($_ -match '^(tests[/\\].+?\.py)::') {
            $Matches[1].Replace([char]92, [char]47)
        }
    } | Sort-Object -Unique)
}

if ($Area -eq "mesh") {
    $ResolvedGameRoot = $GameRoot
    if (-not $ResolvedGameRoot) {
        $ResolvedGameRoot = $env:CDMW_GAME_ROOT
    }
    if (-not $ResolvedGameRoot) {
        $ResolvedGameRoot = "C:\games\Steam\steamapps\common\Crimson Desert"
    }
    $PamtPath = Join-Path $ResolvedGameRoot "0009\0.pamt"
    if (-not (Test-Path -LiteralPath $PamtPath)) {
        Write-Error "Mesh proof requires the real game archive index at '$PamtPath'. Pass -GameRoot or set CDMW_GAME_ROOT."
        exit 1
    }
    $ProofRunId = [Guid]::NewGuid().ToString("N")
    $OutputDir = Join-Path ([System.IO.Path]::GetTempPath()) "cdmw-real-archive-rust-preview-$ProofRunId"
    Write-Host "Running no-window real PAC Rust Archive Preview proof from $PamtPath"
    & $Python tools\mesh_editor_dev_harness.py --scenario $RealMeshScenario --game-root $ResolvedGameRoot --output $OutputDir
    exit $LASTEXITCODE
}

if ($Area -eq "rust-mesh-lab-unit") {
    & (Join-Path $PSScriptRoot "test_rust_mesh_lab.ps1")
    exit $LASTEXITCODE
}

if ($Area -eq "rust-mesh-lab-gpu") {
    $RustRoot = Join-Path $RepoRoot "tools\rust_mesh_lab"
    Push-Location $RustRoot
    try {
        & cargo test -p cdmw_mesh_lab --all-features headless_tests::offscreen_d3d12_renders_every_mode_without_a_window -- --ignored --exact
        $RustGpuExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
    exit $RustGpuExitCode
}

if ($Area -eq "rust-mesh-lab-stress") {
    $RustRoot = Join-Path $RepoRoot "tools\rust_mesh_lab"
    Push-Location $RustRoot
    try {
        & cargo test -p cdmw_mesh_lab --all-features headless_stress_tests:: -- --ignored --test-threads=1 --nocapture
        $RustStressExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
    exit $RustStressExitCode
}

if ($Area -ne "full") {
    $ConfiguredTests = @($TestsByArea[$Area])
}
if ($ConfiguredTests.Count -eq 0) {
    throw "No tests are configured for area '$Area'."
}
$MissingTests = @($ConfiguredTests | Where-Object {
    -not (Test-Path -LiteralPath (Join-Path $RepoRoot $_))
})
if ($MissingTests.Count -gt 0) {
    throw "Configured tests are missing for area '$Area': $($MissingTests -join ', ')"
}

Write-Host "Running $Area checks with $Python"
$NeedsMeshCore = $Area -in @("mesh-native", "mesh-unit")
if ($NeedsMeshCore) {
    $MeshCoreSource = Join-Path $RepoRoot "native\cdmw_mesh_core"
    $MeshCoreBuild = Join-Path $MeshCoreSource "build"
    Write-Host "Building the resident native Mesh Editor ABI used by the production helper"
    & cmake -S $MeshCoreSource -B $MeshCoreBuild -G "Visual Studio 17 2022" -A x64
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    & cmake --build $MeshCoreBuild --config Release --target cdmw-mesh-core-abi
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}
# The wall-clock responsiveness tests are excluded by default, because a shared
# runner can deschedule the process for seconds and fail them for the machine
# being busy rather than for the code blocking the UI. This area is where they
# are meant to run, on a machine whose scheduler the caller controls, so it opts
# them back in.
$AreaMarkerArgs = @()
if ($Area -eq "responsiveness") {
    $AreaMarkerArgs = @("-m", "not visual and not real_game")
}
if ($Area -eq "journeys") {
    $AreaMarkerArgs = @("-m", "real_game", "-rs")
}
$Isolated = $Area -in @("smoke", "mesh-unit", "full")
$JUnitArgs = @()
if ($JUnitDirectory) {
    # Never consume files from a previous or concurrent invocation.
    New-Item -ItemType Directory -Path $JUnitDirectory -ErrorAction Stop | Out-Null
    $ExpectedReports = if ($Isolated) { $ConfiguredTests.Count } else { 1 }
    Set-Content -LiteralPath (Join-Path $JUnitDirectory "expected.txt") -Encoding ASCII -Value $ExpectedReports
    $JUnitArgs = @("--junitxml=$(Join-Path $JUnitDirectory '1.xml')")
}

if ($Isolated) {
    $ModuleNumber = 0
    # PySide6 on Python 3.14 can terminate a very long-lived pytest interpreter
    # in pyside6.abi3.dll or qoffscreen.dll after hundreds of Qt forms, including
    # after pytest has already printed an all-passing test summary.
    # Isolate modules so one module cannot leave a stale Qt wrapper for the next;
    # the real helper open/close soak below remains the product lifetime gate.
    foreach ($TestPath in $ConfiguredTests) {
        Write-Host "Running $Area module $TestPath"
        if ($JUnitDirectory) {
            $ModuleNumber++
            $JUnitArgs = @("--junitxml=$(Join-Path $JUnitDirectory "$ModuleNumber.xml")")
        }
        & $Python -X faulthandler -m pytest --capture=sys @PytestTempArgs @AreaMarkerArgs @JUnitArgs $TestPath
        $PytestExitCode = $LASTEXITCODE
        if ($PytestExitCode -ne 0) {
            # Shell construction redirects faulthandler into this app log.
            # Preserve its evidence when a native failure prevents pytest from
            # printing a traceback; never replace the failing process status.
            $NativeFaultLog = Get-Item -LiteralPath (Join-Path $RepoRoot "workspace/logs/native_fault_current.log") -ErrorAction SilentlyContinue
            if ($NativeFaultLog -and $NativeFaultLog.Length -gt 0) {
                Write-Host "Native fault log: $($NativeFaultLog.FullName) ($($NativeFaultLog.Length) bytes; updated $($NativeFaultLog.LastWriteTimeUtc.ToString('o')))"
                Get-Content -LiteralPath $NativeFaultLog.FullName -TotalCount 8 -ErrorAction Continue
                Get-Content -LiteralPath $NativeFaultLog.FullName -Tail 120 -ErrorAction Continue
            }
            exit $PytestExitCode
        }
    }
} else {
    & $Python -m pytest @PytestTempArgs @AreaMarkerArgs @JUnitArgs @ConfiguredTests
    $PytestExitCode = $LASTEXITCODE
    if ($PytestExitCode -ne 0) {
        exit $PytestExitCode
    }
}

if ($Area -in @("mesh-contract", "mesh-unit")) {
    & (Join-Path $PSScriptRoot "test_rust_mesh_lab.ps1")
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

exit 0
