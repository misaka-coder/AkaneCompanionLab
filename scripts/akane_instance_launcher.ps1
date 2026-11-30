Set-StrictMode -Version Latest

function Test-AkaneSafeInstanceId {
    param([string]$InstanceId)

    return [bool]($InstanceId -match '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
}

function Get-AkaneSafeInstanceLogId {
    param([string]$InstanceId)

    if (-not (Test-AkaneSafeInstanceId -InstanceId $InstanceId)) {
        throw "invalid_instance_id"
    }
    return $InstanceId.ToLowerInvariant()
}

function Import-AkaneEnvFile {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    $resolved = [System.IO.Path]::GetFullPath($Path)
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
        throw "env_file_not_found"
    }
    foreach ($rawLine in [System.IO.File]::ReadAllLines($resolved)) {
        $line = ([string]$rawLine).Trim()
        if (-not $line -or $line.StartsWith("#")) {
            continue
        }
        if ($line.StartsWith("export ")) {
            $line = $line.Substring(7).Trim()
        }
        $separator = $line.IndexOf("=")
        if ($separator -le 0) {
            throw "invalid_env_file_line"
        }
        $name = $line.Substring(0, $separator).Trim()
        if ($name -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') {
            throw "invalid_env_file_key"
        }
        $value = $line.Substring($separator + 1).Trim()
        if (
            $value.Length -ge 2 -and
            (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))
        ) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        [System.Environment]::SetEnvironmentVariable($name, $value, "Process")
    }
    return $resolved
}

function Test-AkaneInstanceHealth {
    param(
        [object]$Health,
        [string]$ExpectedInstanceId
    )

    if ($null -eq $Health) {
        return $false
    }
    return [bool](
        [string]$Health.status -eq "ok" -and
        [string]$Health.root_binding -eq "valid" -and
        [string]$Health.instance_id -eq $ExpectedInstanceId
    )
}

function Get-AkaneBackendPortDecision {
    param(
        [bool]$PortInUse,
        [object]$Health,
        [string]$ExpectedInstanceId,
        [bool]$ReuseBackend,
        [bool]$ManagedProcess,
        [bool]$RestartBackend = $false
    )

    if (-not $PortInUse) {
        return "start"
    }
    if (-not (Test-AkaneInstanceHealth -Health $Health -ExpectedInstanceId $ExpectedInstanceId)) {
        return "reject"
    }
    if ($ManagedProcess) {
        # Start reloads code by default. Only an explicit developer request reuses it.
        if ($ReuseBackend -and -not $RestartBackend) { return "reuse" }
        return "stop"
    }
    return "reject"
}

function Wait-AkaneBackendRestartReady {
    param(
        [int]$Port,
        [int]$ProcessId,
        [switch]$Force
    )

    # The public BAT uses Windows PowerShell; maintenance also uses PowerShell 7.
    # This client supports both and never sends local credentials through a proxy.
    Add-Type -AssemblyName System.Net.Http
    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.UseProxy = $false
    $handler.AllowAutoRedirect = $false
    $client = [System.Net.Http.HttpClient]::new($handler)
    $client.Timeout = [TimeSpan]::FromSeconds(55)
    if (-not [string]::IsNullOrWhiteSpace([string]$env:AKANE_ADMIN_TOKEN)) {
        $client.DefaultRequestHeaders.Authorization = [System.Net.Http.Headers.AuthenticationHeaderValue]::new("Bearer", $env:AKANE_ADMIN_TOKEN)
    }
    $waitingStatus = ""
    try {
        while ($true) {
            $response = $client.PostAsync("http://127.0.0.1:$Port/control-center/backend-restart/prepare", $null).GetAwaiter().GetResult()
            try {
                $null = $response.EnsureSuccessStatusCode()
                $prepared = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
            } finally {
                $response.Dispose()
            }
            if ([int]$prepared.processId -ne $ProcessId) {
                throw "backend_restart_process_changed"
            }
            if ($prepared.ok -and [string]$prepared.status -eq "ready") {
                return
            }
            $drainPending = ([string]$prepared.status -eq "preparing" -and [string]$prepared.reason -eq "writer_shutdown_in_progress")
            if ([string]$prepared.status -notin @("busy", "preparing") -or ($Force -and $drainPending)) {
                $detail = @()
                if ($prepared.PSObject.Properties.Name -contains "detail") {
                    foreach ($item in @($prepared.detail)) {
                        if ($null -eq $item) { continue }
                        $failures = @(@($item.failures) | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) })
                        $line = ("{0}: {1}" -f [string]$item.botId, [string]$item.engine).Trim(" :")
                        if ($failures.Count -gt 0) { $line = "$line [$($failures -join ',')]" }
                        if (-not [string]::IsNullOrWhiteSpace($line)) { $detail += $line }
                    }
                }
                $detailText = if ($detail.Count -gt 0) { " (" + ($detail -join "; ") + ")" } else { "" }
                if ($Force) {
                    Write-Host "[WARN] Backend drain did not finish: $($prepared.reason)$detailText." -ForegroundColor Yellow
                    Write-Host "[WARN] Continuing because -ForceRestart was requested; unflushed writes may be lost." -ForegroundColor Yellow
                    return
                }
                throw ("Backend restart preparation failed: $($prepared.reason)$detailText. " +
                    "The old backend (PID $ProcessId) is still running with its writers closed and cannot keep serving. " +
                    "Close Akane, then rerun the launcher with -ForceRestart (or end that process manually).")
            }
            if ($waitingStatus -ne [string]$prepared.status) {
                if ([string]$prepared.status -eq "preparing") {
                    Write-Host "[INFO] Waiting for backend writers to finish shutting down. Keep this window open; Ctrl+C cancels the wait."
                } else {
                    Write-Host "[INFO] Waiting for current conversations to finish before restarting. Keep this window open; Ctrl+C cancels the wait."
                }
                $waitingStatus = [string]$prepared.status
            }
            Start-Sleep -Seconds 1
        }
    } finally {
        $client.Dispose()
    }
}
