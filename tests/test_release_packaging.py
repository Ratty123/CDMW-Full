from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from fnmatch import fnmatchcase
from importlib import metadata
from pathlib import Path

import pytest

from scripts.verify_release_dependencies import (
    SUPPORTED_PYTHON_RELEASES,
    read_exact_constraints,
    read_hashed_release_lock,
    release_dependency_mismatches,
    verify_release_environment,
)


ROOT = Path(__file__).resolve().parents[1]
CONSTRAINTS = ROOT / "constraints-release.txt"
RELEASE_LOCK = ROOT / "requirements-build.txt"
BUILDER = ROOT / "build_pyside6_app.ps1"
SPEC = ROOT / "CrimsonDesertModWorkbench.spec"
STARTUP_VERIFIER = ROOT / "scripts" / "verify_packaged_startup.ps1"
ARCHIVE_BACKEND_RELEASE_HELPER = ROOT / "scripts" / "full_archive_backend_release.ps1"
WORKFLOW = ROOT / ".github" / "workflows" / "windows-build.yml"
CODEQL_WORKFLOW = ROOT / ".github" / "workflows" / "codeql.yml"
POWERSHELL = shutil.which("powershell.exe")


@pytest.mark.skipif(POWERSHELL is None, reason="PowerShell is required")
def test_builder_stops_only_its_own_named_app_outputs():
    script = f"""
. '{str(BUILDER).replace("'", "''")}' -DescribeOnly | Out-Null
$script:stopped = [Collections.Generic.List[int]]::new()
function Get-Process {{
    @(
        [pscustomobject]@{{Id=1; ProcessName='CDMW'; Path='C:\\owned\\dist\\CDMW.exe'}},
        [pscustomobject]@{{Id=2; ProcessName='CDMW'; Path='C:\\other\\dist\\CDMW.exe'}},
        [pscustomobject]@{{Id=3; ProcessName='cdmw_mesh_lab'; Path='C:\\owned\\dist\\cdmw_mesh_lab.exe'}},
        [pscustomobject]@{{Id=4; ProcessName='CrimsonDesertModWorkbench-old'; Path='C:\\owned\\dist\\CrimsonDesertModWorkbench-old.exe'}}
    )
}}
function Stop-Process {{ param($Id, [switch]$Force, $ErrorAction) $script:stopped.Add($Id) }}
function Wait-Process {{ param($Id, $Timeout, $ErrorAction) }}
Stop-AppProcesses -NamePrefixes @('CrimsonDesertModWorkbench') -ExactNames @('CDMW') -OutputRoots @('C:\\owned\\dist') | Out-Null
ConvertTo-Json -InputObject @($script:stopped.ToArray()) -Compress
"""
    run = subprocess.run([POWERSHELL, "-NoProfile", "-Command", script], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads(run.stdout.strip().splitlines()[-1]) == [1, 4]


@pytest.mark.skipif(POWERSHELL is None, reason="PowerShell is required")
@pytest.mark.parametrize("exit_code", [0, 7])
def test_pyinstaller_dependency_search_excludes_ambient_tools_and_restores_path(tmp_path, exit_code):
    foreign = tmp_path / "unrelated-tools"
    foreign.mkdir()
    (foreign / "icuuc.dll").write_bytes(b"unrelated ICU runtime")
    observed = tmp_path / "packaging-environment.json"
    probe = tmp_path / "observe-packaging.py"
    probe.write_text(
        "import json, os, pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps({'path': os.environ['PATH'], "
        "'base': sys.base_prefix, 'system': os.environ['SystemRoot']}))\n"
        "sys.exit(int(sys.argv[2]))\n",
        encoding="utf-8",
    )
    quote = lambda value: "'" + str(value).replace("'", "''") + "'"
    script = f"""
. {quote(BUILDER)} -DescribeOnly | Out-Null
$env:PATH = {quote(foreign)} + ';' + $env:PATH
$expectedPath = $env:PATH
$failed = $false
try {{
    Invoke-PyInstallerBuild -PythonExe {quote(sys.executable)} -Arguments @({quote(probe)}, {quote(observed)}, '{exit_code}') -BuildMode onefile -Profile release
}} catch {{ $failed = $true }}
if ($env:PATH -cne $expectedPath) {{ throw 'Caller PATH was not restored' }}
ConvertTo-Json -Compress @{{ failed = $failed }}
"""
    run = subprocess.run([POWERSHELL, "-NoProfile", "-Command", script], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads(run.stdout.strip().splitlines()[-1])["failed"] == bool(exit_code)
    result = json.loads(observed.read_text(encoding="utf-8"))
    paths = {Path(path) for path in result["path"].split(";")}
    assert foreign not in paths
    assert paths == {
        Path(result["system"]) / "System32", Path(result["system"]),
        Path(sys.executable).parent, Path(result["base"]), Path(result["base"]) / "DLLs",
    }


@pytest.mark.skipif(POWERSHELL is None, reason="PowerShell is required")
@pytest.mark.parametrize("mode", ["onefile", "onedir"])
@pytest.mark.parametrize("profile", ["release", "fast", "debug"])
def test_builder_and_gui_agree_on_output_name(mode, profile):
    from build_gui import BuildSelection, expected_output_path

    script = f"""
. '{str(BUILDER).replace("'", "''")}' -Mode {mode} -BuildProfile {profile} -DescribeOnly | Out-Null
Write-Output $finalOutputPath
"""
    run = subprocess.run([POWERSHELL, "-NoProfile", "-Command", script], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert Path(run.stdout.strip().splitlines()[-1]) == expected_output_path(BuildSelection(mode, profile))


def test_release_constraints_are_exact_complete_and_installed() -> None:
    pins = read_exact_constraints(CONSTRAINTS)
    locked = read_hashed_release_lock(RELEASE_LOCK)
    locked_versions = {key: version for key, (_display_name, version, _hashes) in locked.items()}

    assert SUPPORTED_PYTHON_RELEASES == ((3, 11), (3, 14))
    assert {
        "lz4",
        "numpy",
        "pillow",
        "pyinstaller",
        "pyside6",
        "pyside6-addons",
        "pyside6-essentials",
        "shiboken6",
    }.issubset(pins)
    assert {key: version for key, (_display_name, version) in pins.items()} == locked_versions
    lock_source = RELEASE_LOCK.read_text(encoding="utf-8")
    assert "--require-hashes" in lock_source
    assert "--only-binary :all:" in lock_source
    assert verify_release_environment(CONSTRAINTS) == ()


def test_release_verifier_rejects_an_unhashed_or_incomplete_lock(tmp_path: Path) -> None:
    source = RELEASE_LOCK.read_text(encoding="utf-8")
    altgraph_line = next(line for line in source.splitlines() if line.startswith("altgraph=="))
    hashless = tmp_path / "hashless-lock.txt"
    hashless.write_text(source.replace(altgraph_line, "altgraph==0.17.5"), encoding="utf-8")
    with pytest.raises(ValueError, match="has no SHA-256 hash"):
        read_hashed_release_lock(hashless)

    incomplete = tmp_path / "incomplete-lock.txt"
    incomplete.write_text(source.replace(altgraph_line + "\n", ""), encoding="utf-8")
    errors = verify_release_environment(CONSTRAINTS, incomplete)
    assert "altgraph: release constraint has no hashed lock entry" in errors
    assert "pyinstaller: active dependency altgraph is not pinned in the release lock" in errors


@pytest.mark.parametrize(
    ("url_name", "filename"),
    (
        ("a%252Fb.whl", "a%2Fb.whl"),
        ("%252e%252e%252fb.whl", "%2e%2e%2fb.whl"),
        ("a%255Cb.whl", "a%5Cb.whl"),
        ("safe-1.0-py3-none-any.whl", "safe-1.0-py3-none-any.whl"),
        ("safe-1.0%2Blocal-py3-none-any.whl", "safe-1.0+local-py3-none-any.whl"),
    ),
)
def test_release_pip_decodes_package_urls_only_once(url_name: str, filename: str) -> None:
    from pip._internal.models.link import Link

    actual = Link(f"https://example.invalid/{url_name}").filename
    assert actual == filename
    assert Path(actual).name == actual


def test_release_dependency_verifier_reports_missing_and_wrong_versions() -> None:
    pins = {
        "available": ("available", "1.2.3"),
        "missing": ("missing", "9.9.9"),
    }

    def version_getter(name: str) -> str:
        if name == "available":
            return "1.2.4"
        raise metadata.PackageNotFoundError(name)

    assert release_dependency_mismatches(pins, version_getter=version_getter) == (
        "available: installed 1.2.4, expected 1.2.3",
        "missing: missing (expected 9.9.9)",
    )


def test_release_builder_keeps_portable_self_contained_defaults_and_smokes_before_publish() -> None:
    source = BUILDER.read_text(encoding="utf-8")
    spec_source = SPEC.read_text(encoding="utf-8")
    archive_backend_source = ARCHIVE_BACKEND_RELEASE_HELPER.read_text(encoding="utf-8")

    assert '[string]$Mode = "onefile"' in source
    assert '[string]$BuildProfile = "release"' in source
    assert '$appName = "CDMW"' in source
    assert '$oneFileOutputName = "$appName.exe"' in source
    assert spec_source.count('name="CDMW"') == 3
    assert 'path: dist/CDMW.exe' in (ROOT / '.github/workflows/windows-build.yml').read_text(encoding='utf-8')
    assert '-ExactNames @($appName, "$appName-fast", "$appName-debug")' in source
    assert "--self-contained true" in archive_backend_source
    assert "--self-contained false" not in archive_backend_source
    assert "-p:PublishSingleFile=false" in archive_backend_source
    assert "-p:PublishTrimmed=false" in archive_backend_source
    assert "scripts\\verify_release_dependencies.py" in source
    assert "generate_window_feature_provider_members" not in source
    assert "scripts\\generate_ui_localization_manifest.py" in source
    assert "scripts\\validate_ui_localization_catalogs.py" in source
    assert "constraints-release.txt" in source
    assert "scripts\\verify_packaged_startup.ps1" in source
    assert 'function Invoke-RustMeshEditorBuild' in source
    assert '$cargoArguments = @("build", "--locked", "-p", "cdmw_mesh_lab")' in source
    assert 'Assert-RustMeshEditorControlContract -RustContract $contract' in source
    assert 'Get-DotNetMeshEditorHelperContract' not in source
    assert not (ROOT / 'tools/dotnet_mesh_editor_experiment/Cdmw.MeshEditorExperiment.csproj').exists()
    assert "function Test-OnedirTextureBackend" in source
    assert "function Test-OnefileTextureBackend" in source
    assert 'Invoke-TextureBackendSelfTest -ExecutablePath $helperPath -Context "packaged onedir"' in source
    assert "CArchiveReader" in source
    assert '[str(helper_path), "self-test"]' in source
    assert 'cdmw_mesh_lab.manifest.json' in source
    assert 'cdmw_mesh_lab.control-contract.json' in source
    assert 'executable_sha256 = Get-Sha256Hex -LiteralPath $stagedExecutable' in source
    assert 'control_contract_sha256 = Get-Sha256Hex -LiteralPath $controlContractPath' in source
    assert 'preview_protocol = "cdmw_rust_preview_protocol_v1"' in source
    assert 'preview_package = "cdmw_rust_preview_package_v1"' in source
    assert 'preview_backend = "cdmw_rust_preview_0.1"' in source
    assert (
        'capabilities = @("embedded_child_window_v1", "rust_preview_runtime_v1", '
        '"hair_authoring_v2", "vertex_parameters_v1", "mesh_document_binary_v1", '
        '"empty_authoring_parts_v1")'
    ) in source
    assert "The Rust Preview control contract did not report success." in source
    assert "The Rust Preview control contract did not advertise any capabilities." in source
    assert "preview_capabilities = @(" in source
    assert "$contract.preview_contract.capabilities" in source
    assert 'Start-Process -FilePath $stagedExecutable' in source
    assert "dotnet_mesh_editor_experiment" not in source
    assert "cdmw-mesh-dotnet-editor" not in source
    assert "D3D11MaterialShaders.hlsl" not in source
    describe_only_return = 'if ($DescribeOnly) {\n    return\n}'
    localization_check = 'Stage "Verifying interface localization catalogs"'
    assert source.index(describe_only_return) < source.index(localization_check)
    assert source.index(localization_check) < source.index("Starting PyInstaller")
    assert "& $pythonExe $localizationManifestGenerator --check" in source
    assert "& $pythonExe $localizationCatalogValidator" in source
    texture_backend_stage = 'Stage "Verifying packaged native texture backend"'
    assert source.index(texture_backend_stage) < source.index('Stage "Verifying packaged startup"')
    assert source.index("Verifying packaged startup") < source.index("Publishing build output")
    assert 'NATIVE_CONFIGURATION = "Debug" if PROFILE == "debug" else "Release"' in spec_source
    assert 'rust_mesh_editor_stage = f"native/rust_mesh_editor/build/{NATIVE_CONFIGURATION}"' in spec_source
    assert 'f"{rust_mesh_editor_stage}/cdmw_mesh_lab.exe"' in spec_source
    assert '"cdmw_mesh_lab.manifest.json"' in spec_source
    assert '"cdmw_mesh_lab.control-contract.json"' in spec_source
    assert '"cdmw-mesh-dotnet-editor.exe"' in spec_source
    assert 'leaf.startswith("vortice.") and leaf.endswith(".dll")' in spec_source
    assert 'native/cdmw_full_archive_backend/build/{NATIVE_CONFIGURATION}' in spec_source
    assert '"archive_backend"' in spec_source
    assert "archive_backend_debug_payloads" in spec_source
    for diagnostic_payload in (
        "createdump.exe",
        "Microsoft.DiaSymReader.Native.amd64.dll",
        "mscordaccore.dll",
        "mscordaccore_amd64_amd64_10.0.25.52411.dll",
        "mscordbi.dll",
    ):
        assert f'"{diagnostic_payload}"' in spec_source
    assert "excluded_names=archive_backend_debug_payloads" in spec_source
    assert '"cdmw/resources/localization"' in spec_source
    assert 'suffixes={".json"}' in spec_source
    assert 'scripts\\full_archive_backend_release.ps1' in source
    assert "function Invoke-FullArchiveBackendBuild" in archive_backend_source
    assert "function Test-OnedirFullArchiveBackend" in archive_backend_source
    assert "function Test-OnefileFullArchiveBackend" in archive_backend_source
    archive_backend_stage = 'Stage "Verifying packaged full archive backend"'
    assert archive_backend_stage in source
    assert source.index(archive_backend_stage) < source.index('Stage "Verifying packaged startup"')
    default_startup_smoke = "& $packagedStartupVerifier -ExecutablePath $startupSmokeExecutable"
    builder_startup_smoke = (
        "& $packagedStartupVerifier -ExecutablePath $startupSmokeExecutable -Target mesh_builder"
    )
    assert default_startup_smoke in source
    assert builder_startup_smoke in source
    assert source.index(default_startup_smoke) < source.index(builder_startup_smoke)
    assert source.index(builder_startup_smoke) < source.index("Publishing build output")


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="PowerShell behavior test")
@pytest.mark.parametrize(
    ("outcome", "expected_success", "expected_error"),
    (
        ("passed", True, ""),
        ("nonzero", False, "exit code 7"),
        ("failed_report", False, "did not prove"),
        ("missing_report", False, "exit code 0"),
    ),
    ids=("stderr", "exit", "report", "missing-report"),
)
def test_full_archive_release_probe_checks_exit_and_report_despite_stderr(
    tmp_path: Path, outcome: str, expected_success: bool, expected_error: str,
) -> None:
    worker = tmp_path / "worker.exe"
    worker.touch()
    (tmp_path / "cdmw-full-archive-core.dll").touch()
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "report = Path(sys.argv[sys.argv.index('--report') + 1])\n"
        "Path(__file__).with_suffix('.receipt').write_text(str(report))\n"
        f"outcome = {outcome!r}\n"
        "payload = dict(status='failed' if outcome == 'failed_report' else 'passed', "
        "evidence='synthetic_headless_qprocess', cancelled=True, "
        "worker_stopped=True, entry_count=1, page_rows=1)\n"
        "if outcome != 'missing_report': report.write_text(json.dumps(payload))\n"
        "print('Synthetic probe diagnostic on stderr.', file=sys.stderr)\n"
        "sys.exit(7 if outcome == 'nonzero' else 0)\n",
        encoding="utf-8",
    )
    command = f"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. '{str(ARCHIVE_BACKEND_RELEASE_HELPER).replace("'", "''")}'
$fullArchiveBackendProbe = '{str(probe).replace("'", "''")}'
$probeSucceeded = $false
$probeError = ''
try {{
    Invoke-FullArchiveBackendProbe -PythonExe '{sys.executable.replace("'", "''")}' -WorkerPath '{str(worker).replace("'", "''")}' -Context 'test' | Out-Null
    $probeSucceeded = $true
}} catch {{
    $probeError = $_.Exception.Message
}}
[PSCustomObject]@{{ success = $probeSucceeded; detail = $probeError; preference = [string]$ErrorActionPreference }} | ConvertTo-Json -Compress
"""
    result = subprocess.run(
        [POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["success"] is expected_success, report
    assert expected_error in report["detail"], report
    assert report["preference"] == "Stop"
    report_path = Path(probe.with_suffix(".receipt").read_text())
    assert not report_path.exists()


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="PowerShell behavior test")
def test_release_builder_isolates_host_injected_codex_poppler_path() -> None:
    source = BUILDER.read_text(encoding="utf-8")

    isolation_start = (
        '$packagingPathBeforeIsolation = [string][Environment]::GetEnvironmentVariable("PATH", "Process")'
    )
    filtered_path = (
        '[Environment]::SetEnvironmentVariable("PATH", $packagingPathIsolation.FilteredPath, "Process")'
    )
    restored_path = (
        '[Environment]::SetEnvironmentVariable("PATH", $packagingPathBeforeIsolation, "Process")'
    )
    assert "function Test-HostInjectedCodexPopplerPathEntry" in source
    assert "function Get-PackagingPathIsolation" in source
    assert source.index(isolation_start) < source.index(filtered_path)
    assert source.index(filtered_path) < source.index('Stage "Starting PyInstaller"')
    assert source.index('Stage "Verifying packaged startup"') < source.rindex(restored_path)
    assert f"}} finally {{\n    {restored_path}" in source

    command = f"""
. '{str(BUILDER).replace("'", "''")}' -DescribeOnly | Out-Null
$separator = [string][IO.Path]::PathSeparator
$codexPoppler = 'C:\\Users\\builder\\.cache\\codex-runtimes\\codex-primary-runtime\\dependencies\\native\\poppler\\Library\\bin'
$ordinaryPoppler = 'C:\\Tools\\poppler\\Library\\bin'
$unrelatedCodexRuntime = 'C:\\Users\\builder\\.cache\\codex-runtimes\\codex-primary-runtime\\dependencies\\native\\git\\cmd'
$inputPath = @('C:\\Windows\\System32', $codexPoppler, $ordinaryPoppler, $unrelatedCodexRuntime) -join $separator
$isolation = Get-PackagingPathIsolation -PathValue $inputPath
$expectedPath = @('C:\\Windows\\System32', $ordinaryPoppler, $unrelatedCodexRuntime) -join $separator
if ($isolation.FilteredPath -cne $expectedPath) {{ exit 20 }}
if (@($isolation.RemovedEntries).Count -ne 1) {{ exit 21 }}
if ($isolation.RemovedEntries[0] -cne $codexPoppler) {{ exit 22 }}
exit 0
"""
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=20,
    )

    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def test_onedir_publish_removes_runtime_artifacts_created_by_startup_smoke() -> None:
    source = BUILDER.read_text(encoding="utf-8")

    assert 'foreach ($artifactName in @("workspace", "workspace_location.json", "CrimsonDesertModWorkbench.cfg"))' in source
    cleanup_call = "Remove-PackagedOnedirRuntimeArtifacts -OnedirPath $builtDir"
    publish_call = "Move-PathWithRetries -SourcePath $builtDir -DestinationPath $finalOutputPath"
    assert cleanup_call in source
    assert source.index(cleanup_call) < source.index(publish_call)


def test_release_spec_collects_all_app_submodules_for_lazy_facades() -> None:
    from PyInstaller.utils.hooks import collect_submodules
    from cdmw.ui.archive_browser.workspace import ArchiveBrowserWorkspace
    from cdmw.ui.shell.workbench import WorkbenchWindow
    from cdmw.ui.texture_workflow.workspace import TexturesWorkspace

    owners = (WorkbenchWindow, ArchiveBrowserWorkspace, TexturesWorkspace)
    collected = set(collect_submodules("cdmw"))
    assert "cdmw.core.ncnn_model_catalog" in collected
    assert {base.__module__ for owner in owners for base in owner.__mro__
            if base.__module__.startswith("cdmw.")} <= collected
    source = SPEC.read_text(encoding="utf-8")
    assert "from PyInstaller.utils.hooks import collect_all, collect_submodules" in source
    assert 'hiddenimports += collect_submodules("cdmw", filter=_should_collect_cdmw_submodule)' in source
    assert "Retired Vortice preview payload was collected" in source


def test_windows_workflow_gates_packaging_on_selected_qa() -> None:
    """Release artifacts require the selected checks and packaged startup proof."""

    source = WORKFLOW.read_text(encoding="utf-8")

    assert "fromJSON('[\"3.11\", \"3.14\"]')" in source
    assert (
        "if: ${{ !cancelled() && needs.qa.result == 'success' && "
        "github.event_name == 'workflow_dispatch' }}"
    ) in source
    assert "(github.event_name == 'workflow_dispatch' && inputs.exhaustive_tests)" in source
    assert "|| fromJSON('[\"3.14\"]')" in source
    assert "needs: qa" in source
    assert "constraints-release.txt" in source
    assert "scripts\\verify_release_dependencies.py" in source
    assert "codex_check.ps1 -Area full" in source
    assert "matrix.shard" not in source
    assert "-Shard" not in source
    assert 'PYTEST_ADDOPTS: \'-m "not visual and not real_game and not timing"\'' in source
    assert "Build and startup-smoke onedir package" in source
    assert "Build and startup-smoke onefile package" in source
    assert "-Area mesh " not in source
    assert "CDMW_GAME_ROOT" not in source
    assert "inputs.build_mode || 'onefile'" in source


def test_windows_workflow_runs_only_for_code_events_or_manual_dispatch() -> None:
    """Unchanged main must not rerun the full suite and notify every night."""

    source = WORKFLOW.read_text(encoding="utf-8")
    triggers = source.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]

    assert set(re.findall(r"^  ([a-z_]+):", triggers, flags=re.MULTILINE)) == {
        "push", "pull_request", "workflow_dispatch",
    }
    assert "    branches:\n      - main" in triggers
    assert "    tags:" not in triggers


def test_ci_path_filters_skip_docs_and_templates_but_keep_code() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    for event in ("push", "pull_request"):
        event_body = source.split(f"  {event}:\n", 1)[1]
        event_body = re.split(r"^  [a-z_]+:", event_body, maxsplit=1, flags=re.MULTILINE)[0]
        filters = event_body.split("    paths-ignore:\n", 1)[1]
        patterns = re.findall(r'^      - "([^"]+)"$', filters, flags=re.MULTILINE)
        assert patterns

        def ignored(path: str) -> bool:
            return any(
                fnmatchcase(path, pattern) or
                (pattern.startswith("**/") and fnmatchcase(path, pattern[3:]))
                for pattern in patterns
            )

        for path in ("README.md", "tests/README.md", "docs/example.rst",
                     ".github/ISSUE_TEMPLATE/bug_report.md", ".github/ISSUE_TEMPLATE/config.yml",
                     ".github/PULL_REQUEST_TEMPLATE/change.yml"):
            assert ignored(path), path
        for path in ("cdmw/ui/bug_report_dialog.py", "native/helper.cpp", "tools/editor.rs",
                     "tools/worker.cs", "requirements.txt", "native/CMakeLists.txt",
                     "build_pyside6_app.ps1", ".github/workflows/codeql.yml"):
            assert not ignored(path), path
            assert not all(map(ignored, ("README.md", path)))


def test_codeql_workflow_preserves_security_coverage_without_compilation() -> None:
    source = CODEQL_WORKFLOW.read_text(encoding="utf-8")
    triggers = source.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert set(re.findall(r"^  ([a-z_]+):", triggers, flags=re.MULTILINE)) == {
        "workflow_dispatch", "schedule",
    }
    assert "language: [actions, c-cpp, csharp, python, rust]" in source
    assert "build-mode: none" in source
    assert "security-events: write" in source
    assert "  workflow_dispatch:" in source
    assert "  schedule:" in source
    assert "pull_request_target" not in source


def test_codeql_uploads_security_results_without_optional_database_bundles() -> None:
    source = CODEQL_WORKFLOW.read_text(encoding="utf-8")
    analyze_step = source.split("      - name: Analyze code\n", 1)[1]
    assert re.search(r"^          upload-database: false$", analyze_step, re.MULTILINE)
    assert re.search(r"^          upload: always$", analyze_step, re.MULTILINE)
    assert "skip-queries:" not in source
    assert "continue-on-error:" not in source


def test_windows_workflow_stops_hung_focused_runs_early() -> None:
    """Everyday QA takes minutes; only the manual exhaustive suite gets two hours."""

    source = WORKFLOW.read_text(encoding="utf-8")
    qa_job = source.split("  qa:\n", 1)[1].split("  package:\n", 1)[0]
    assert (
        "timeout-minutes: ${{ (github.event_name == 'workflow_dispatch' && "
        "inputs.exhaustive_tests) && 120 || 20 }}"
    ) in qa_job


def test_codeql_workflow_skips_scheduled_runs_on_an_already_analyzed_commit() -> None:
    source = CODEQL_WORKFLOW.read_text(encoding="utf-8")
    gate = source.split("  changed:\n", 1)[1].split("  analyze:\n", 1)[0]
    analyze = source.split("  analyze:\n", 1)[1]
    assert 'if [ "$EVENT_NAME" != "schedule" ]; then' in gate
    assert "actions/workflows/codeql.yml/runs?status=success&per_page=1" in gate
    assert '[ "$last" = "$HEAD_SHA" ]' in gate
    assert "needs: changed" in analyze
    assert "if: needs.changed.outputs.analyze == 'true'" in analyze


def test_windows_workflow_defaults_to_focused_checks_and_opt_in_full() -> None:
    """Pushes, PRs and releases must not implicitly run the exhaustive matrix."""

    source = WORKFLOW.read_text(encoding="utf-8")
    fast_start = source.index("- name: Run focused validation")
    canonical_start = source.index("- name: Run optional exhaustive QA")
    package_start = source.index("  package:", canonical_start)
    fast_step = source[fast_start:canonical_start]
    canonical_step = source[canonical_start:package_start]

    assert "if: github.event_name != 'workflow_dispatch' || !inputs.exhaustive_tests" in fast_step
    assert "codex_check.ps1 -Area smoke" in fast_step
    assert 'tests/test_release_packaging.py -k "workflow or smoke_runs or full_discovers or focused_validation" --basetemp $ciContractTemp' in fast_step
    assert "tests/test_character_finder_dialog.py::test_archive_controls_wire_finder_in_classic_and_compact_layouts --basetemp $menuContractTemp" in fast_step
    assert fast_step.rstrip().endswith("if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }")
    assert "codex_check.ps1 -Area mesh-contract" not in fast_step
    assert "codex_check.ps1 -Area mesh-unit" not in fast_step
    assert "codex_check.ps1 -Area full" not in fast_step
    assert (
        "if: github.event_name == 'workflow_dispatch' && inputs.exhaustive_tests"
        in canonical_step
    )
    assert "codex_check.ps1 -Area full" in canonical_step
    assert "codex_check.ps1 -Area smoke" not in canonical_step
    assert "codex_check.ps1 -Area mesh-contract" not in canonical_step
    assert "$nativeAccessViolation" not in canonical_step
    assert "for ($attempt = 1; $attempt -le 3; $attempt++)" not in canonical_step
    assert "retrying the same full one-process suite" not in canonical_step
    native_job = source.split("  native:\n", 1)[1].split("  qa:\n", 1)[0]
    assert "if: github.event_name == 'workflow_dispatch' && inputs.exhaustive_tests" in native_job
    assert "needs.native.result == 'skipped'" in source
    inputs = source.split("      exhaustive_tests:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "        default: false" in inputs
    assert "dotnet_mesh_editor_experiment" not in source
    assert "cdmw-mesh-dotnet-editor" not in source
    assert "D3D11MaterialShaders.hlsl" not in source


def test_codex_check_keeps_smoke_build_free_and_splits_mesh_contracts() -> None:
    source = (ROOT / "scripts" / "codex_check.ps1").read_text(encoding="utf-8")
    smoke_start = source.index("    smoke = @(")
    smoke_end = source.index("    )", smoke_start)
    contract_start = source.index('    "mesh-contract" = @(')
    contract_end = source.index("    )", contract_start)
    native_start = source.index('    "mesh-native" = @(')
    native_end = source.index("    )", native_start)

    smoke = source[smoke_start:smoke_end]
    contract = source[contract_start:contract_end]
    native = source[native_start:native_end]
    assert "test_rust_preview_production_cutover.py" not in smoke
    assert "test_mesh_rust_archive_texture_launch.py" in contract
    assert "test_mesh_rust_embedding.py" in contract
    assert "test_rust_mesh_editor_control_contract.py" in contract
    assert "test_rust_preview_production_cutover.py" in contract
    assert "test_native_mesh_interaction_abi.py" in native
    assert "test_mesh_native_operation_coverage.py" in native
    assert "test_dotnet_resident_mutation_batch_contract.py" not in source
    assert "test_dotnet_mesh_editor_control_contract.py" not in source
    assert "test_dotnet_native_mesh_interaction_abi.py" not in source
    assert "$NeedsDotNetHelper" not in source
    assert '$NeedsMeshCore = $Area -in @("mesh-native", "mesh-unit")' in source
    assert 'cmake --build $MeshCoreBuild --config Release --target cdmw-mesh-core-abi' in source


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="PowerShell behavior test")
@pytest.mark.parametrize("failure_path", ("", "tests/test_runtime_dependency_smoke.py", "tests/test_archive_mutation_service.py"))
def test_smoke_runs_each_module_in_a_fresh_process_and_preserves_failure(tmp_path, failure_path):
    source = (ROOT / "scripts" / "codex_check.ps1").read_text(encoding="utf-8")
    smoke = source.split("    smoke = @(\n", 1)[1].split("    )", 1)[0]
    modules = re.findall(r'"(tests/[^"\n]+\.py)"', smoke)
    assert "tests/test_archive_mutation_service.py" in modules
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "codex_check.ps1").write_text(source, encoding="utf-8")
    for module in modules:
        target = tmp_path / module
        target.parent.mkdir(exist_ok=True)
        target.touch()
    runner = tmp_path / "run.ps1"
    runner.write_text(
        "$global:moduleCalls = Join-Path $PSScriptRoot 'calls.jsonl'\n"
        "function global:python {\n"
        "    $modules = @($args | Where-Object { $_ -like 'tests/*.py' })\n"
        "    ConvertTo-Json -InputObject $modules -Compress | Add-Content -LiteralPath $global:moduleCalls\n"
        f"    $global:LASTEXITCODE = if ($modules -contains '{failure_path}') {{ 47 }} else {{ 0 }}\n"
        "}\n"
        "& (Join-Path $PSScriptRoot 'scripts/codex_check.ps1') -Area smoke\n"
        "exit $LASTEXITCODE\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner)],
        cwd=tmp_path, text=True, capture_output=True, timeout=20,
    )
    calls = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text(encoding="utf-8-sig").splitlines()]
    expected_modules = modules[:modules.index(failure_path) + 1] if failure_path else modules
    assert calls == [[module] for module in expected_modules]
    assert result.returncode == (47 if failure_path else 0), result.stdout + result.stderr


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="PowerShell behavior test")
@pytest.mark.parametrize("failure", ("", "collection", "second"))
def test_full_discovers_selected_modules_and_preserves_failures(tmp_path, failure):
    source = (ROOT / "scripts" / "codex_check.ps1").read_text(encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "codex_check.ps1").write_text(source, encoding="utf-8")
    modules = ["tests/test_first.py", "tests/nested/test_second.py", "tests/test_third.py"]
    for module in modules:
        target = tmp_path / module
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    native_fault_log = tmp_path / "workspace/logs/native_fault_current.log"
    native_fault_log.parent.mkdir(parents=True)
    native_fault_log.write_text("native failure diagnostic\n", encoding="utf-8")
    runner = tmp_path / "run.ps1"
    runner.write_text(
        "$global:moduleCalls = Join-Path $PSScriptRoot 'calls.jsonl'\n"
        "function global:python {\n"
        "    if ($args -contains '--collect-only') {\n"
        "        'tests/test_first.py::test_one'\n"
        "        'tests/test_first.py::test_two'\n"
        "        'tests/nested/test_second.py::test_case'\n"
        "        'tests/test_third.py::test_case'\n"
        f"        $global:LASTEXITCODE = {43 if failure == 'collection' else 0}\n"
        "        return\n"
        "    }\n"
        "    if ($args -notcontains '--capture=sys') { $global:LASTEXITCODE = 99; return }\n"
        "    $modules = @($args | Where-Object { $_ -like 'tests/*.py' })\n"
        "    ConvertTo-Json -InputObject $modules -Compress | Add-Content -LiteralPath $global:moduleCalls\n"
        f"    $global:LASTEXITCODE = if ({'$true' if failure == 'second' else '$false'} -and "
        "$modules -contains 'tests/nested/test_second.py') { 47 } else { 0 }\n"
        "}\n"
        "& (Join-Path $PSScriptRoot 'scripts/codex_check.ps1') -Area full\n"
        "exit $LASTEXITCODE\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner)],
        cwd=tmp_path, text=True, capture_output=True, timeout=20,
    )
    calls_path = tmp_path / "calls.jsonl"
    calls = [json.loads(line) for line in calls_path.read_text(encoding="utf-8-sig").splitlines()] if calls_path.exists() else []
    expected = [] if failure == "collection" else sorted(modules)
    if failure == "second":
        expected = expected[:1]
    assert calls == [[module] for module in expected]
    assert result.returncode == {"": 0, "collection": 43, "second": 47}[failure], result.stdout + result.stderr
    assert ("native failure diagnostic" in result.stdout) == (failure == "second")


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="PowerShell behavior test")
@pytest.mark.parametrize(
    "smoke_exit", (0, 42),
)
def test_focused_validation_preserves_gate_failure(
    tmp_path, smoke_exit,
) -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    step = source.split("      - name: Run focused validation\n", 1)[1]
    step = step.split("      - name:", 1)[0]
    commands = step.split("        run: |\n", 1)[1]
    commands = "\n".join(line[10:] for line in commands.splitlines() if line.strip())
    commands = commands.replace("${{ matrix.python-version }}", "3.14")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "codex_check.ps1").write_text(
        "param([string]$Area, [string]$PytestBaseTemp)\n"
        "Add-Content -LiteralPath (Join-Path $PSScriptRoot 'calls.txt') -Value $Area\n"
        f"exit {smoke_exit}\n",
        encoding="utf-8",
    )
    runner = tmp_path / "run.ps1"
    runner.write_text("$env:RUNNER_TEMP = $PSScriptRoot\n" + commands, encoding="utf-8")
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner)],
        cwd=tmp_path, text=True, capture_output=True, timeout=20,
    )
    assert result.returncode == smoke_exit, result.stdout + result.stderr
    assert (scripts / "calls.txt").read_text(encoding="utf-8-sig").splitlines() == ["smoke"]


def test_windows_workflow_uses_only_approved_action_commit_shas() -> None:
    source = "\n".join(path.read_text(encoding="utf-8") for path in (WORKFLOW, CODEQL_WORKFLOW))
    approved = {
        "actions/cache": "0057852bfaa89a56745cba8c7296529d2fc39830",
        "actions/checkout": "fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
        "actions/download-artifact": "37930b1c2abaa49bbe596cd826c3c89aef350131",
        "actions/setup-dotnet": "26b0ec14cb23fa6904739307f278c14f94c95bf1",
        "actions/setup-python": "ece7cb06caefa5fff74198d8649806c4678c61a1",
        "actions/upload-artifact": "b7c566a772e6b6bfb58ed0dc250532a479d7789f",
        "github/codeql-action/init": "cdf488f595d80d6e07e03d4674febd5ab45fa938",
        "github/codeql-action/analyze": "cdf488f595d80d6e07e03d4674febd5ab45fa938",
        "signpath/github-action-submit-signing-request": "c92b958760219087e01f8d67a1669ed57afe2627",
    }
    references = re.findall(r"^\s*uses:\s+([^@\s]+)@([^#\s]+)", source, flags=re.MULTILINE)

    assert references
    for action, revision in references:
        assert action in approved
        assert revision == approved[action]


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="PowerShell behavior test")
def test_packaged_startup_result_readback_requires_post_construction(tmp_path: Path) -> None:
    valid = tmp_path / "valid.json"
    builder = tmp_path / "builder.json"
    invalid = tmp_path / "invalid.json"
    # A packaged run also reports how each helper shipping inside the package
    # resolved, and the verifier rejects a result without it. These fixtures
    # carry the same shape a real run writes so this test keeps proving the
    # stage/target/pid readback rather than tripping over that newer section.
    resolved_helpers = [
        {"key": "openimageio", "status": "available", "source": "bundled_lookup", "path": "oiio"},
        {"key": "cdmw_mesh_core", "status": "available", "source": "bundled_lookup", "path": "mesh"},
    ]
    rust_editor = {
        "schema": "cdmw_packaged_rust_mesh_editor_v1",
        "status": "available",
        "reason": "",
        "source": "frozen",
        "frozen": True,
        "path": "C:/Temp/payload/native/rust_mesh_editor/cdmw_mesh_lab.exe",
        "relative_path": "native/rust_mesh_editor/cdmw_mesh_lab.exe",
        "inside_bundle_root": True,
        "executable_sha256": "a" * 64,
        "provenance_path": "C:/Temp/payload/native/rust_mesh_editor/cdmw_mesh_lab.manifest.json",
        "provenance_relative_path": "native/rust_mesh_editor/cdmw_mesh_lab.manifest.json",
        "provenance_inside_bundle_root": True,
        "provenance_sha256": "b" * 64,
        "provenance": {
            "schema": "cdmw_rust_mesh_editor_build_provenance_v1",
            "renderer": "wgpu_d3d12_rust",
            "edit_backend": "cdmw_rust_mesh_0.1",
            "protocol": "cdmw_rust_mesh_editor_protocol_v1",
            "authoring_package": "cdmw_rust_mesh_authoring_package_v1",
            "preview_protocol": "cdmw_rust_preview_protocol_v1",
            "preview_package": "cdmw_rust_preview_package_v1",
            "preview_backend": "cdmw_rust_preview_0.1",
            "build_profile": "release",
            "locked_dependencies": True,
            "executable": "cdmw_mesh_lab.exe",
            "control_contract": "cdmw_mesh_lab.control-contract.json",
            "control_contract_schema": "cdmw_rust_mesh_editor_control_contract_v2",
            "capabilities": ["embedded_child_window_v1", "rust_preview_runtime_v1", "hair_authoring_v2"],
            "preview_capabilities": [
                "resident_preview_package_replace_v2",
                "static_replacement_mesh_input_v1",
            ],
            "source_revision": "c" * 40,
            "source_tree_sha256": "d" * 64,
            "cargo_lock_sha256": "e" * 64,
            "executable_sha256": "a" * 64,
            "control_contract_sha256": "f" * 64,
            "cargo_version": "cargo 1.88.0",
            "rustc_version": "rustc 1.88.0",
        },
    }
    valid.write_text(
        json.dumps(
            {
                "ok": True,
                "pid": 42,
                "stage": "post_construction",
                "target": "default",
                "bundled_helpers": resolved_helpers,
                "rust_mesh_editor": rust_editor,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    builder.write_text(
        json.dumps(
            {
                "ok": True,
                "pid": 43,
                "stage": "post_construction",
                "target": "mesh_builder",
                "bundled_helpers": resolved_helpers,
                "rust_mesh_editor": rust_editor,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    # Left without the section on purpose: the stage check runs first, so this
    # still has to fail for being pre-construction rather than for its helpers.
    invalid.write_text('{"ok":true,"pid":42,"stage":"pre_window","target":"default"}\n', encoding="utf-8")
    command = f"""
. '{str(STARTUP_VERIFIER).replace("'", "''")}' -ExecutablePath ignored
$payload = Assert-PackagedStartupResult -ResultPath '{str(valid).replace("'", "''")}'
if ($payload.stage -ne 'post_construction') {{ exit 10 }}
$builderPayload = Assert-PackagedStartupResult `
    -ResultPath '{str(builder).replace("'", "''")}' `
    -ExpectedTarget mesh_builder
if ($builderPayload.target -ne 'mesh_builder') {{ exit 13 }}
try {{
    Assert-PackagedStartupResult -ResultPath '{str(invalid).replace("'", "''")}' | Out-Null
    exit 11
}} catch {{
    if (-not $_.Exception.Message.Contains('post-construction')) {{ exit 12 }}
}}
exit 0
"""

    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=20,
    )

    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def test_the_package_holds_the_mesh_editor_commands_settings_reads() -> None:
    """Settings > Shortcuts lists the Mesh Editor's rows from this file while no editor
    runs; without it in the package those rows are missing (packaging review, 2026-11-13)."""

    from cdmw.ui.commands import keymap

    relative = keymap.RESOURCE.relative_to(ROOT).as_posix()
    destination = Path(relative).parent.as_posix()
    assert keymap.RESOURCE.is_file()
    assert (f'_add_data_if_exists(datas, "{relative}", "{destination}", required_release=True)'
            in SPEC.read_text(encoding="utf-8"))


def test_the_package_holds_the_mcp_coverage_file() -> None:
    """The MCP server reads cdmw://coverage from this file next to its module; a
    package without it raised FileNotFoundError on resources/read (2026-11-22)."""

    from cdmw.mcp import coverage

    relative = coverage.COVERAGE_FILE.relative_to(ROOT).as_posix()
    destination = Path(relative).parent.as_posix()
    assert coverage.COVERAGE_FILE.is_file()
    assert (f'_add_data_if_exists(datas, "{relative}", "{destination}", required_release=True)'
            in SPEC.read_text(encoding="utf-8"))
