[CmdletBinding()]
param(
    [string]$ReleaseRoot = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $ReleaseRoot) {
    $ReleaseRoot = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) ".."
}
$root = [System.IO.Path]::GetFullPath($ReleaseRoot).TrimEnd("\", "/")
if (-not (Test-Path -LiteralPath $root -PathType Container)) {
    throw "release_root_missing"
}

. (Join-Path $PSScriptRoot "public_release_policy.ps1")

$errors = [System.Collections.Generic.List[string]]::new()
$requiredFiles = @(
    "LICENSE",
    "NOTICE",
    "README.md",
    "README_EN.md",
    "ASSETS_LICENSE.md",
    "THIRD_PARTY_NOTICES.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CHANGELOG.md",
    "docs/productization_release_gate_v1.md",
    ".env.example",
    "requirements.txt",
    "requirements-packages.txt",
    "requirements-runtime.txt",
    "start_akane.bat",
    "启动_Akane.bat",
    "scripts/bootstrap_akane_windows.ps1",
    "scripts/build_extracted_package_wheelhouse.py",
    "scripts/check_packaged_dependencies.py",
    "scripts/verify_extracted_package_independence.py"
)
foreach ($relativePath in $requiredFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $root $relativePath) -PathType Leaf)) {
        $errors.Add("missing_required_file:$relativePath")
    }
}

function Read-ReleaseText {
    param([Parameter(Mandatory = $true)][string]$RelativePath)

    $path = Join-Path $root $RelativePath
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        return ""
    }
    return [System.IO.File]::ReadAllText($path)
}

$legacyTauriSettingsFiles = @(
    "desktop_pet_next/src/settings.js",
    "desktop_pet_next/src/settings.css"
)
foreach ($relativePath in $legacyTauriSettingsFiles) {
    if (Test-Path -LiteralPath (Join-Path $root $relativePath) -PathType Leaf) {
        $errors.Add("legacy_tauri_settings_file:$relativePath")
    }
}

$internalSessionDocs = @(
    Get-ChildItem -LiteralPath (Join-Path $root "docs") -File -Filter "productization_work_session_*.md" -ErrorAction SilentlyContinue
)
foreach ($file in $internalSessionDocs) {
    $relative = $file.FullName.Substring($root.Length).TrimStart("\", "/").Replace("\", "/")
    $errors.Add("internal_productization_session_doc:$relative")
}

foreach ($retiredEntry in @(
    "desktop_pet_next/control-center-lab.html",
    "desktop_pet_next/control-center-v2.html",
    "desktop_pet_next/settings.html"
)) {
    if (Test-Path -LiteralPath (Join-Path $root $retiredEntry)) {
        $errors.Add("retired_control_center_entry_present:$retiredEntry")
    }
}

$tauriMain = Read-ReleaseText -RelativePath "desktop_pet_next/src-tauri/src/main.rs"
if ($tauriMain -match "AKANE_LEGACY_SETTINGS|LegacySettings") {
    $errors.Add("legacy_settings_runtime_gate:desktop_pet_next/src-tauri/src/main.rs")
}

$rootLauncher = Read-ReleaseText -RelativePath "start_akane_next.ps1"
$directLauncher = Read-ReleaseText -RelativePath "desktop_pet_next/scripts/start-next.ps1"
foreach ($entry in @(
    [pscustomobject]@{ Name = "start_akane_next.ps1"; Content = $rootLauncher },
    [pscustomobject]@{ Name = "desktop_pet_next/scripts/start-next.ps1"; Content = $directLauncher }
)) {
    if (-not $entry.Content) {
        $errors.Add("missing_launcher:$($entry.Name)")
        continue
    }
    if ($entry.Content -match "AKANE_LEGACY_SETTINGS|LegacySettings") {
        $errors.Add("launcher_uses_legacy_settings:$($entry.Name)")
    }
    if (
        $entry.Content -notmatch "Get-NewestInputWriteTime" -or
        $entry.Content -notmatch "releaseIsStale" -or
        $entry.Content -notmatch "Release exe is older than source files"
    ) {
        $errors.Add("launcher_missing_stale_release_guard:$($entry.Name)")
    }
}
if ($rootLauncher -and ($rootLauncher -notmatch "AKANE_DATA_ROOT" -or $rootLauncher -notmatch "akane_data_root\.ps1")) {
    $errors.Add("root_launcher_missing_user_data_root:start_akane_next.ps1")
}
if ($directLauncher -and ($directLauncher -notmatch '\[switch\]\$NoBuild' -or $directLauncher -notmatch '\[switch\]\$Rebuild')) {
    $errors.Add("direct_launcher_missing_build_control_flags:desktop_pet_next/scripts/start-next.ps1")
}

$assetLicense = Read-ReleaseText -RelativePath "ASSETS_LICENSE.md"
if ($assetLicense -and $assetLicense -notmatch "does \*\*not\*\*\s+automatically grant rights") {
    $errors.Add("asset_license_missing_code_asset_boundary")
}

# Audit the pristine handoff, before builds or dependency installation. A new
# local file under node_modules, dist or another ignored path is still a leak.
function Test-IsIgnoredRuntimePath {
    param([string]$FullName)
    $relative = $FullName.Substring($root.Length).TrimStart("\", "/").Replace("\", "/")
    return $relative.StartsWith(".git/", [StringComparison]::OrdinalIgnoreCase)
}

$files = @(
    Get-ChildItem -LiteralPath $root -File -Recurse -Force |
        Where-Object { -not (Test-IsIgnoredRuntimePath -FullName $_.FullName) }
)
foreach ($file in $files) {
    $relative = $file.FullName.Substring($root.Length).TrimStart("\", "/").Replace("\", "/")
    $extension = $file.Extension.ToLowerInvariant()

    $isPublicMeshNotice = $relative -in @('desktop_pet_next/mesh-trial.html','desktop_pet_next/src/mesh-trial/main.js')
    if ((Test-PublicFileExcluded $relative) -and -not (Test-PublicPlaceholder $relative) -and -not $isPublicMeshNotice) {
        $errors.Add("file_outside_public_policy:$relative")
    }
    if ($file.Length -gt 5MB) {
        $errors.Add("oversized_file:$relative")
    }
}

$pngFiles = @($files | Where-Object { $_.Extension.ToLowerInvariant() -eq ".png" })
$placeholderPngFiles = @(
    $pngFiles | Where-Object {
        $rel = $_.FullName.Substring($root.Length).TrimStart("\", "/").Replace("\", "/")
        -not (Test-PublicRealArt $rel)
    }
)
$pngHashes = @(
    $placeholderPngFiles |
        ForEach-Object { (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash } |
        Sort-Object -Unique
)
if ($placeholderPngFiles.Count -eq 0) {
    $errors.Add("placeholder_pngs_missing")
} elseif ($pngHashes.Count -ne 1) {
    $errors.Add("non_placeholder_png_detected")
}

$forbiddenTextPatterns = [ordered]@{
    "private_username" = ("L" + "enovo")
    "private_repo_path_windows" = ("(?i)F:[/\\]+" + "Akane(?:[/\\]|\b)")
    "private_repo_path_markdown" = ("/f:/" + "Akane")
    "private_key" = "BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY"
    "openai_style_key" = "(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{20,}"
    "github_token" = "gh[pousr]_[A-Za-z0-9]{20,}"
    "aws_access_key" = "AKIA[0-9A-Z]{16}"
    "google_api_key" = "AIza[0-9A-Za-z_-]{30,}"
    "configured_master_qq" = "(?m)^MASTER_QQ=[0-9]+"
    "configured_bot_qq" = "(?m)^QQ_BOT_QQ=[0-9]+"
}

foreach ($file in $files) {
    $extension = $file.Extension.ToLowerInvariant()
    if ($extension -in @(".png", ".ico")) { continue }
    $content = [System.IO.File]::ReadAllText($file.FullName)
    $relative = $file.FullName.Substring($root.Length).TrimStart("\", "/").Replace("\", "/")
    foreach ($entry in $forbiddenTextPatterns.GetEnumerator()) {
        if ($content -match $entry.Value) {
            $errors.Add("$($entry.Key):$relative")
        }
    }
}

$gitDirectory = Join-Path $root ".git"
if (Test-Path -LiteralPath $gitDirectory -PathType Container) {
    $commitCountText = git -C $root rev-list --all --count
    if ($LASTEXITCODE -ne 0) {
        $errors.Add("git_history_check_failed")
    } elseif ([int]($commitCountText | Select-Object -First 1) -gt 0) {
        $errors.Add("git_history_is_not_empty")
    }
}

if ($errors.Count -gt 0) {
    $details = ($errors | Sort-Object -Unique) -join [Environment]::NewLine
    throw "public_release_audit_failed:$([Environment]::NewLine)$details"
}

$totalBytes = ($files | Measure-Object -Property Length -Sum).Sum
[pscustomobject]@{
    Status    = "ok"
    Root      = $root
    Files     = $files.Count
    SizeMB    = [math]::Round(($totalBytes / 1MB), 2)
    GitCommits = 0
} | Format-List
