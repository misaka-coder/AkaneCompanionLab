param(
    # Use the cache inherited by the desktop device, not an unrelated shell's cache.
    [string]$CacheDirectory = ''
)
$ErrorActionPreference = 'Stop'
# Explicit provisioning only: model requests still start the pinned adapter offline.
$nodeCommand = Get-Command node.exe -ErrorAction Stop
$nodeDirectory = Split-Path -Parent $nodeCommand.Source
$npxEntry = Join-Path $nodeDirectory 'node_modules/npm/bin/npx-cli.js'
$npmEntry = Join-Path $nodeDirectory 'node_modules/npm/bin/npm-cli.js'
if (-not (Test-Path -LiteralPath $npxEntry -PathType Leaf) -or
    -not (Test-Path -LiteralPath $npmEntry -PathType Leaf)) {
    throw 'Node.js npm/npx is required on this desktop.'
}
if ([string]::IsNullOrWhiteSpace($CacheDirectory)) {
    $cacheOutput = @(& $nodeCommand.Source $npmEntry config get cache)
    if ($LASTEXITCODE -ne 0 -or $cacheOutput.Count -ne 1 -or
        [string]::IsNullOrWhiteSpace([string]$cacheOutput[0])) {
        throw 'Could not resolve the desktop npm cache. Specify -CacheDirectory explicitly.'
    }
    $CacheDirectory = [string]$cacheOutput[0]
}
$resolvedCache = [IO.Path]::GetFullPath($CacheDirectory)
New-Item -ItemType Directory -Path $resolvedCache -Force | Out-Null
Write-Output "Preparing pinned personal Chrome adapter in npm cache: $resolvedCache"
& $nodeCommand.Source $npxEntry --cache $resolvedCache --yes chrome-devtools-mcp@1.9.0 --version
if ($LASTEXITCODE -ne 0) {
    throw "Chrome adapter installation failed (exit $LASTEXITCODE)."
}
# Match the runtime's package form and offline constraint; --help never attaches to Chrome.
& $nodeCommand.Source $npxEntry --cache $resolvedCache --offline --yes chrome-devtools-mcp@1.9.0 --help
if ($LASTEXITCODE -ne 0) {
    throw "Chrome adapter offline verification failed (exit $LASTEXITCODE)."
}
Write-Output 'Chrome adapter offline startup is ready in the selected cache. This does not connect to Chrome or grant permission. Use Connect / Check connection in the desktop control center, then accept Chrome connection permission.'
