<#
.SYNOPSIS
Safely hot-replace the Akane desktop pet frontend executable (UI + headless device executor)
for a running instance without restarting the backend, syncing packages, or touching NapCat config.

.DESCRIPTION
Intended for desktop_pet_next frontend/UI iterations where backend code did not change.
1. Verifies the target backend is already running and matches -InstanceId (refuses to start/restart backend).
2. Optionally runs `npm run verify:workbench` (-VerifyWorkbench) and builds release EXE (`npm run tauri -- build --no-bundle`)
   while the existing desktop pet keeps running.
3. Backs up the running `<DataRoot>\bin\akane_desktop_pet_next.exe` into `<DataRoot>\backups\`.
4. Stops only this instance's desktop UI and device executor processes (matched by exact executable path).
5. Delegates atomic copy + relaunch + readiness checks to `start_akane_next.ps1 -Action Start ... -ReuseBackend -NoBuild`
   (never passes -SkipBackend, preserving backend_restart.rs contract).
6. Verifies deployed EXE SHA-256 hashes, UI ready / device online state markers, and that the backend PID did not change.

.EXAMPLE
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/replace_petdesk_frontend.ps1 -DryRun

.EXAMPLE
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/replace_petdesk_frontend.ps1

.EXAMPLE
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/replace_petdesk_frontend.ps1 -SkipBuild -ForceReplace
#>
param(
    [string]$InstanceId = "local-qq-test",
    [string]$DataRoot = "",
    [int]$BackendPort = 0,
    [string]$EnvFile = "",
    [string]$PrivateEnvFile = "",
    [switch]$SkipBuild,
    [switch]$VerifyWorkbench,
    [switch]$ForceReplace,
    [switch]$DryRun,
    [string]$BackupLabel = "",
    [int]$DeviceReadyTimeoutSeconds = 15
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($PSVersionTable.PSVersion.Major -lt 7) {
    throw "powershell_7_required: launch with pwsh"
}

$projectDir = Split-Path -Parent $PSScriptRoot
$desktopDir = Join-Path $projectDir "desktop_pet_next"
$releaseExe = Join-Path $desktopDir "src-tauri\target\release\akane_desktop_pet_next.exe"
$launcherScript = Join-Path $projectDir "start_akane_next.ps1"

. (Join-Path $projectDir "scripts\akane_data_root.ps1")
. (Join-Path $projectDir "scripts\akane_instance_launcher.ps1")

if (-not (Test-AkaneSafeInstanceId -InstanceId $InstanceId)) {
    throw "invalid_instance_id: $InstanceId"
}
if ($BackupLabel -and $BackupLabel -notmatch '^[A-Za-z0-9_.-]{1,48}$') {
    throw "invalid_backup_label: use 1-48 characters from [A-Za-z0-9_.-]"
}

function Get-AkaneListeningPid {
    param([int]$Port)

    $conns = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    $loopback = @($conns | Where-Object { $_.LocalAddress -in @("127.0.0.1", "::1") })
    $pick = if ($loopback.Count -gt 0) { $loopback[0] } elseif ($conns.Count -gt 0) { $conns[0] } else { $null }
    if ($null -eq $pick) { return 0 }
    return [int]$pick.OwningProcess
}

function Get-AkaneBackendHealth {
    param([int]$Port)

    try {
        return Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/health" -f $Port) -TimeoutSec 3
    } catch {
        return $null
    }
}

function Get-AkaneProcessByExactPath {
    param([string]$ExePath)

    if ([string]::IsNullOrWhiteSpace($ExePath)) { return @() }
    $target = [System.IO.Path]::GetFullPath($ExePath)
    $exeBaseName = [System.IO.Path]::GetFileNameWithoutExtension($target)
    $matched = @()
    foreach ($proc in @(Get-Process -Name $exeBaseName -ErrorAction SilentlyContinue)) {
        try {
            $procPath = [System.IO.Path]::GetFullPath([string]$proc.Path)
        } catch {
            continue
        }
        if ($procPath -ieq $target) {
            $matched += $proc
        }
    }
    return $matched
}

function Stop-AkaneProcessByExactPath {
    param([string]$ExePath)

    $procs = @(Get-AkaneProcessByExactPath -ExePath $ExePath)
    foreach ($proc in $procs) {
        Write-Host "[INFO] Stopping PID $($proc.Id): $(Split-Path -Leaf $ExePath)"
        try {
            Stop-Process -Id $proc.Id -Force -ErrorAction Stop
            Wait-Process -Id $proc.Id -Timeout 8 -ErrorAction SilentlyContinue
        } catch {
            Write-Host "[WARN] Could not stop PID $($proc.Id): $($_.Exception.Message)"
        }
    }
    return $procs.Count
}

function Read-AkaneJsonMarker {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try {
        return (Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Get-AkaneFileSha256 {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return "" }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}

function Get-AkaneDesktopNewestSourceTime {
    param([string]$DesktopRoot)

    $inputs = @(
        (Join-Path $DesktopRoot "src"),
        (Join-Path $DesktopRoot "src-tauri\src"),
        (Join-Path $DesktopRoot "src-tauri\capabilities"),
        (Join-Path $DesktopRoot "src-tauri\icons"),
        (Join-Path $DesktopRoot "src-tauri\build.rs"),
        (Join-Path $DesktopRoot "src-tauri\Cargo.toml"),
        (Join-Path $DesktopRoot "src-tauri\Cargo.lock"),
        (Join-Path $DesktopRoot "src-tauri\tauri.conf.json"),
        (Join-Path $DesktopRoot "package.json"),
        (Join-Path $DesktopRoot "package-lock.json"),
        (Join-Path $DesktopRoot "vite.config.js"),
        (Join-Path $DesktopRoot "index.html"),
        (Join-Path $DesktopRoot "panel.html"),
        (Join-Path $DesktopRoot "shop.html"),
        (Join-Path $DesktopRoot "workspace.html"),
        (Join-Path $DesktopRoot "workbench.html"),
        (Join-Path $DesktopRoot "workshop.html")
    )
    $newest = $null
    foreach ($itemPath in $inputs) {
        if (-not (Test-Path -LiteralPath $itemPath)) { continue }
        $item = Get-Item -LiteralPath $itemPath
        $files = if ($item.PSIsContainer) {
            Get-ChildItem -LiteralPath $itemPath -Recurse -File
        } else {
            @($item)
        }
        foreach ($f in $files) {
            if ($null -eq $newest -or $f.LastWriteTime -gt $newest) {
                $newest = $f.LastWriteTime
            }
        }
    }
    return $newest
}

function Resolve-AkanePathArg {
    param(
        [string]$Value,
        [string]$BaseDir
    )

    if ([string]::IsNullOrWhiteSpace($Value)) { return "" }
    if ([System.IO.Path]::IsPathRooted($Value)) {
        return [System.IO.Path]::GetFullPath($Value)
    }
    return [System.IO.Path]::GetFullPath((Join-Path $BaseDir $Value))
}

$localAppData = [Environment]::GetFolderPath("LocalApplicationData")
$resolvedDataRoot = if (-not [string]::IsNullOrWhiteSpace($DataRoot)) {
    [System.IO.Path]::GetFullPath($DataRoot.Trim())
} elseif ($InstanceId -eq "local-qq-test") {
    Join-Path $localAppData "Akane\local-qq-test-runtime"
} elseif ($InstanceId -eq "local-default") {
    Join-Path $localAppData "Akane"
} elseif (-not [string]::IsNullOrWhiteSpace([string]$env:AKANE_DATA_ROOT)) {
    [System.IO.Path]::GetFullPath(([string]$env:AKANE_DATA_ROOT).Trim())
} else {
    throw "named_instance_requires_data_root: pass -DataRoot explicitly for instance '$InstanceId'"
}

if (-not (Test-Path -LiteralPath $resolvedDataRoot -PathType Container)) {
    throw "instance_data_root_not_found: $resolvedDataRoot"
}

$resolvedEnvFile = if (-not [string]::IsNullOrWhiteSpace($EnvFile)) {
    Resolve-AkanePathArg -Value $EnvFile -BaseDir $projectDir
} else {
    Join-Path $projectDir ".env"
}

$resolvedPrivateEnvFile = if (-not [string]::IsNullOrWhiteSpace($PrivateEnvFile)) {
    Resolve-AkanePathArg -Value $PrivateEnvFile -BaseDir $projectDir
} elseif ($InstanceId -eq "local-qq-test") {
    Join-Path $localAppData "Akane\local-test-runtime\config\cloud-aligned.env"
} else {
    ""
}

# Silently import instance environment files (never print secret values).
$loadedEnvSources = @()
$candidateEnvFiles = @(
    $resolvedEnvFile,
    (Join-Path $resolvedDataRoot "config\canonical-launch.env"),
    $resolvedPrivateEnvFile,
    (Join-Path $resolvedDataRoot "config\local-qq-secrets.env")
)
foreach ($candidate in $candidateEnvFiles) {
    if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $null = Import-AkaneEnvFile -Path $candidate
        $loadedEnvSources += (Split-Path -Leaf $candidate)
    }
}

$resolvedPort = if ($BackendPort -gt 0) {
    $BackendPort
} elseif ($InstanceId -eq "local-qq-test") {
    12001
} elseif ($InstanceId -eq "local-default") {
    9999
} elseif (-not [string]::IsNullOrWhiteSpace([string]$env:COMPANION_PORT)) {
    $parsedPort = 0
    if (-not [int]::TryParse(([string]$env:COMPANION_PORT).Trim(), [ref]$parsedPort) -or $parsedPort -lt 1 -or $parsedPort -gt 65535) {
        throw "invalid_backend_port"
    }
    $parsedPort
} else {
    throw "backend_port_required: pass -BackendPort explicitly for instance '$InstanceId'"
}

if ($resolvedPort -lt 1 -or $resolvedPort -gt 65535) {
    throw "invalid_backend_port: $resolvedPort"
}

# Normalize process environment for the target instance without modifying any files on disk.
if (Test-Path -LiteralPath $resolvedEnvFile -PathType Leaf) {
    $env:AKANE_ENV_FILE = $resolvedEnvFile
}
$env:AKANE_INSTANCE_ID = $InstanceId
$env:AKANE_DATA_ROOT = $resolvedDataRoot
$env:COMPANION_PORT = [string]$resolvedPort
$env:COMPANION_HOST = "127.0.0.1"
$env:HOST = "127.0.0.1"
Remove-Item Env:\AKANE_BACKEND_URL -ErrorAction SilentlyContinue

# Pre-flight: backend MUST already be running and bound to the expected instance.
$healthBefore = Get-AkaneBackendHealth -Port $resolvedPort
$backendPidBefore = Get-AkaneListeningPid -Port $resolvedPort
if (-not (Test-AkaneInstanceHealth -Health $healthBefore -ExpectedInstanceId $InstanceId) -or $backendPidBefore -le 0) {
    throw "backend_not_running_or_instance_mismatch: expected healthy instance '$InstanceId' on 127.0.0.1:$resolvedPort (this script never starts or restarts the backend)"
}

$binDir = Join-Path $resolvedDataRoot "bin"
$instanceExe = Join-Path $binDir "akane_desktop_pet_next.exe"
$deviceExe = Join-Path $binDir "akane_desktop_pet_next_device.exe"
$backupDir = Join-Path $resolvedDataRoot "backups"
$uiStatePath = Join-Path $resolvedDataRoot "run\desktop-ui-state.json"
$deviceStatePath = Join-Path $resolvedDataRoot "run\desktop-device-state.json"

$runningUiBefore = @(Get-AkaneProcessByExactPath -ExePath $instanceExe)
$runningDeviceBefore = @(Get-AkaneProcessByExactPath -ExePath $deviceExe)
$externalDeviceExpected = -not [string]::IsNullOrWhiteSpace([string]$env:AKANE_DESKTOP_SATELLITE_TOKEN)

$releaseExists = Test-Path -LiteralPath $releaseExe -PathType Leaf
$releaseHashBefore = Get-AkaneFileSha256 -Path $releaseExe
$runningExeHashBefore = Get-AkaneFileSha256 -Path $instanceExe
$deviceExeHashBefore = Get-AkaneFileSha256 -Path $deviceExe
$newestSourceTime = Get-AkaneDesktopNewestSourceTime -DesktopRoot $desktopDir
$releaseWriteTime = if ($releaseExists) { (Get-Item -LiteralPath $releaseExe).LastWriteTime } else { $null }
$releaseIsStale = $releaseExists -and ($null -ne $newestSourceTime) -and ($releaseWriteTime -lt $newestSourceTime)

$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backupSuffix = if ($BackupLabel) { "$BackupLabel-$timestamp" } else { $timestamp }
$backupPath = Join-Path $backupDir "akane_desktop_pet_next.pre-replace-$backupSuffix.exe"

if ($DryRun) {
    $plan = [ordered]@{
        mode = "dry_run"
        instance_id = $InstanceId
        data_root = $resolvedDataRoot
        backend_port = $resolvedPort
        backend_pid = $backendPidBefore
        backend_healthy = $true
        env_files_loaded = $loadedEnvSources
        external_device_expected = $externalDeviceExpected
        will_verify_workbench = [bool]$VerifyWorkbench
        will_build_release = (-not [bool]$SkipBuild)
        release_exe_exists = $releaseExists
        release_exe_stale = [bool]$releaseIsStale
        release_exe_sha256 = $releaseHashBefore
        running_exe_sha256 = $runningExeHashBefore
        device_exe_sha256 = $deviceExeHashBefore
        running_ui_pids = @($runningUiBefore | ForEach-Object { [int]$_.Id })
        running_device_pids = @($runningDeviceBefore | ForEach-Object { [int]$_.Id })
        planned_backup_path = if (Test-Path -LiteralPath $instanceExe -PathType Leaf) { $backupPath } else { "" }
        launcher_contract = "start_akane_next.ps1 -Action Start -InstanceId $InstanceId -DataRoot <DataRoot> -BackendPort $resolvedPort -ReuseBackend -NoBuild"
        touches_backend = $false
        touches_napcat = $false
        touches_package_sync = $false
    }
    Write-Host "[DRY-RUN] Frontend hot-replace preflight passed; no processes stopped and no files changed."
    $plan | ConvertTo-Json -Depth 6
    exit 0
}

Write-Host "[INFO] Akane frontend-only hot replace"
Write-Host "[INFO] Instance: $InstanceId | Backend: http://127.0.0.1:$resolvedPort/ (PID $backendPidBefore, will NOT restart)"
Write-Host "[INFO] Data root: $resolvedDataRoot"
Write-Host "[INFO] Env sources loaded: $($loadedEnvSources -join ', ')"

# Step 1 (optional): verify workbench before building.
if ($VerifyWorkbench) {
    Write-Host "[INFO] Running npm run verify:workbench..."
    Push-Location -LiteralPath $desktopDir
    try {
        & npm run verify:workbench
        if ($LASTEXITCODE -ne 0) {
            throw "verify_workbench_failed: exit_code=$LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

# Step 2: build release EXE BEFORE stopping running desktop pet so a build failure leaves current UI untouched.
if (-not $SkipBuild) {
    Write-Host "[INFO] Building release desktop EXE (npm run tauri -- build --no-bundle) while current pet stays running..."
    Push-Location -LiteralPath $desktopDir
    try {
        & npm run tauri -- build --no-bundle
        if ($LASTEXITCODE -ne 0) {
            throw "tauri_build_failed: exit_code=$LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
} elseif (-not $releaseExists) {
    throw "release_exe_not_found: $releaseExe (rerun without -SkipBuild)"
} elseif ($releaseIsStale) {
    Write-Host "[WARN] -SkipBuild was set while release EXE is older than source files."
}

if (-not (Test-Path -LiteralPath $releaseExe -PathType Leaf)) {
    throw "release_exe_missing_after_build: $releaseExe"
}

$newReleaseHash = Get-AkaneFileSha256 -Path $releaseExe
$alreadyCurrent = (
    -not $ForceReplace -and
    $runningExeHashBefore -eq $newReleaseHash -and
    $runningUiBefore.Count -gt 0 -and
    (-not $externalDeviceExpected -or ($deviceExeHashBefore -eq $newReleaseHash -and $runningDeviceBefore.Count -gt 0))
)
if ($alreadyCurrent) {
    Write-Host "[INFO] Running desktop binaries already match target release SHA-256 ($newReleaseHash). Use -ForceReplace to relaunch anyway."
    exit 0
}

# Step 3: back up current running EXE before replacing.
$actualBackupPath = ""
if (Test-Path -LiteralPath $instanceExe -PathType Leaf) {
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    Copy-Item -LiteralPath $instanceExe -Destination $backupPath -Force
    $backupHash = Get-AkaneFileSha256 -Path $backupPath
    if ($backupHash -ne $runningExeHashBefore) {
        throw "backup_verification_failed: expected=$runningExeHashBefore actual=$backupHash"
    }
    $actualBackupPath = $backupPath
    Write-Host "[INFO] Backed up previous desktop EXE to: $actualBackupPath (SHA-256: $backupHash)"
}

# Step 4: stop only this instance's UI and device executor processes and clear stale markers.
$null = Stop-AkaneProcessByExactPath -ExePath $instanceExe
$null = Stop-AkaneProcessByExactPath -ExePath $deviceExe
foreach ($marker in @($uiStatePath, $deviceStatePath)) {
    if (Test-Path -LiteralPath $marker -PathType Leaf) {
        Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
    }
}

# Re-verify backend is still alive before delegating to start_akane_next.ps1 -ReuseBackend -NoBuild.
$healthMid = Get-AkaneBackendHealth -Port $resolvedPort
$backendPidMid = Get-AkaneListeningPid -Port $resolvedPort
if (-not (Test-AkaneInstanceHealth -Health $healthMid -ExpectedInstanceId $InstanceId) -or $backendPidMid -ne $backendPidBefore) {
    throw "backend_changed_unexpectedly_before_relaunch: before=$backendPidBefore current=$backendPidMid"
}

# Step 5: atomic copy + launch via canonical start_akane_next.ps1 contract (-ReuseBackend -NoBuild, never -SkipBackend).
Write-Host "[INFO] Delegating atomic binary replacement and launch to start_akane_next.ps1 (-ReuseBackend -NoBuild)..."
& $launcherScript `
    -Action Start `
    -InstanceId $InstanceId `
    -DataRoot $resolvedDataRoot `
    -BackendPort $resolvedPort `
    -ReuseBackend `
    -NoBuild
if ($LASTEXITCODE -ne 0) {
    throw "launcher_failed: exit_code=$LASTEXITCODE"
}

# Step 6: post-flight verification of deployed hashes, UI/device readiness, and unchanged backend PID.
$deployedUiHash = Get-AkaneFileSha256 -Path $instanceExe
if ($deployedUiHash -ne $newReleaseHash) {
    throw "deployed_ui_hash_mismatch: expected=$newReleaseHash actual=$deployedUiHash"
}

$deployedDeviceHash = ""
if ($externalDeviceExpected) {
    $deployedDeviceHash = Get-AkaneFileSha256 -Path $deviceExe
    if ($deployedDeviceHash -ne $newReleaseHash) {
        throw "deployed_device_hash_mismatch: expected=$newReleaseHash actual=$deployedDeviceHash"
    }
}

$uiState = Read-AkaneJsonMarker -Path $uiStatePath
$runningUiAfter = @(Get-AkaneProcessByExactPath -ExePath $instanceExe)
$uiReady = (
    $runningUiAfter.Count -gt 0 -and
    $null -ne $uiState -and
    [string]$uiState.status -eq "ready" -and
    [string]$uiState.instance_id -eq $InstanceId
)
if (-not $uiReady) {
    throw "desktop_ui_not_ready_after_replace"
}

$deviceState = $null
$runningDeviceAfter = @()
if ($externalDeviceExpected) {
    $deadline = [DateTime]::UtcNow.AddSeconds([Math]::Max(1, $DeviceReadyTimeoutSeconds))
    $deviceOnline = $false
    while ([DateTime]::UtcNow -lt $deadline) {
        $deviceState = Read-AkaneJsonMarker -Path $deviceStatePath
        $runningDeviceAfter = @(Get-AkaneProcessByExactPath -ExePath $deviceExe)
        if (
            $runningDeviceAfter.Count -gt 0 -and
            $null -ne $deviceState -and
            [string]$deviceState.status -eq "online" -and
            [string]$deviceState.instance_id -eq $InstanceId
        ) {
            $deviceOnline = $true
            break
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $deviceOnline) {
        throw "desktop_device_not_online_after_replace"
    }
}

$healthAfter = Get-AkaneBackendHealth -Port $resolvedPort
$backendPidAfter = Get-AkaneListeningPid -Port $resolvedPort
if (-not (Test-AkaneInstanceHealth -Health $healthAfter -ExpectedInstanceId $InstanceId) -or $backendPidAfter -ne $backendPidBefore) {
    throw "backend_invariant_violated: expected_pid=$backendPidBefore actual_pid=$backendPidAfter"
}

$summary = [ordered]@{
    status = "replaced"
    instance_id = $InstanceId
    backend_port = $resolvedPort
    backend_pid = $backendPidAfter
    backend_restarted = $false
    previous_sha256 = $runningExeHashBefore
    deployed_sha256 = $deployedUiHash
    backup_path = $actualBackupPath
    ui_pids = @($runningUiAfter | ForEach-Object { [int]$_.Id })
    ui_phase = [string]$uiState.phase
    device_pids = @($runningDeviceAfter | ForEach-Object { [int]$_.Id })
    device_phase = if ($deviceState) { [string]$deviceState.phase } else { "disabled" }
}
Write-Host "[INFO] Frontend hot-replace succeeded without restarting backend (PID $backendPidAfter unchanged)."
$summary | ConvertTo-Json -Depth 6
