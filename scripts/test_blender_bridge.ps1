<#
.SYNOPSIS
  Prove the Blender Bridge against one installed Blender and record it in tested_versions.json.

.DESCRIPTION
  Runs the real-Blender bridge suites (T2 background, plus T3 windowed with -WithWindow) against
  the given blender.exe, with Blender's user folders redirected to a throwaway profile by the
  tests themselves. Any failure or skip fails the proof. Only a passing run writes
  tests/blender_bridge_proofs/blender-<version>.json and lists the version in
  cdmw/blender_addon/cdmw_blender_bridge/tested_versions.json.

.EXAMPLE
  .\scripts\test_blender_bridge.ps1 -Blender "C:\Program Files\Blender Foundation\Blender 5.1\blender.exe" -WithWindow
#>
param(
    [Parameter(Mandatory = $true)][string]$Blender,
    [switch]$WithWindow,
    [string]$BaseTemp = (Join-Path $env:TEMP "pytest-blender-bridge-proof")
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "D:\CLAUDETEST\CDMW Full\.venv\Scripts\python.exe" }
if (-not (Test-Path $Blender)) { throw "Blender not found: $Blender" }

$versionLine = (& $Blender --version 2>$null | Select-Object -First 1)
if ($versionLine -notmatch "Blender\s+(\d+\.\d+\.\d+)") { throw "Cannot read the Blender version from: $versionLine" }
$version = $Matches[1]

$suites = @(
    "tests/test_blender_bridge_blender.py",
    "tests/test_blender_bridge_sets_blender.py",
    "tests/test_blender_bridge_scene_blender.py",
    "tests/test_blender_bridge_recovery_blender.py",
    "tests/test_blender_bridge_e2e.py",
    "tests/test_blender_bridge_textures.py",
    "tests/test_blender_mesh_interchange.py::test_bridge_blender_io_no_edit_round_trip_is_byte_identical"
)
$marker = if ($WithWindow) { "visual or not visual" } else { "not visual" }
$env:CDMW_TEST_BLENDER_EXE = $Blender
$junit = Join-Path $BaseTemp "..\blender-bridge-proof-$version.xml"
& $python -m pytest @suites -m $marker -q -rs -p no:cacheprovider "--basetemp=$BaseTemp" "--junitxml=$junit"
$code = $LASTEXITCODE
[xml]$report = Get-Content $junit
$suite = $report.testsuites.testsuite
$tests, $failures, $errors, $skipped = [int]$suite.tests, [int]$suite.failures, [int]$suite.errors, [int]$suite.skipped
Remove-Item $junit -ErrorAction SilentlyContinue
if ($code -ne 0 -or $failures -or $errors -or $skipped -or -not $tests) {
    throw "Blender $version proof failed: $tests tests, $failures failed, $errors errors, $skipped skipped."
}

$proofDir = Join-Path $repo "tests\blender_bridge_proofs"
New-Item -ItemType Directory -Force -Path $proofDir | Out-Null
$proofName = "blender-$version.json"
$commit = (& git -C $repo rev-parse --short HEAD).Trim()
$proof = [ordered]@{
    blender = $version
    windowed = [bool]$WithWindow
    tests = $tests
    suites = $suites
    source_commit = $commit
    tested_on = (Get-Date -Format "yyyy-MM-dd")
}
$utf8 = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText((Join-Path $proofDir $proofName), ($proof | ConvertTo-Json -Depth 4), $utf8)

$listPath = Join-Path $repo "cdmw\blender_addon\cdmw_blender_bridge\tested_versions.json"
$list = [System.IO.File]::ReadAllText($listPath) | ConvertFrom-Json
$rows = @($list.versions | Where-Object { $_.version -ne $version })
$rows += [pscustomobject]@{ version = $version; proof = "tests/blender_bridge_proofs/$proofName"; windowed = [bool]$WithWindow }
$list.versions = @($rows | Sort-Object version)
[System.IO.File]::WriteAllText($listPath, ($list | ConvertTo-Json -Depth 4), $utf8)
Write-Output "Blender $version passed $tests bridge tests; recorded in tested_versions.json."
