$ErrorActionPreference = 'Stop'
$action = if ($args.Count) { $args[0] } else { 'Start' }
if ($action -notin 'Start','Workbench','Stop','Status','Prepare') { throw 'Unknown portable action.' }
$forward = @($args | Select-Object -Skip 1)
$runtime = Join-Path $PSScriptRoot 'python'
$python = Join-Path $runtime 'python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    if ($action -in 'Status','Stop') { Write-Output 'No portable runtime has been initialized here.'; exit 0 }
    if ($forward -notcontains '--accept-downloads') {
        Write-Host '首次使用需要从 Astral 官方 GitHub Release 下载 Python，再从 PyPI 官方文件服务下载第三方依赖。两者均校验固定 SHA-256。'
        if ((Read-Host '同意下载并安装到本目录吗？[y/N]') -ne 'y') { Write-Host '已取消，未下载。'; exit 1 }
        $forward += '--accept-downloads'
    }
    $tar = Join-Path $env:SystemRoot 'System32\tar.exe'
    if (!(Test-Path -LiteralPath $tar)) { throw 'Windows built-in tar.exe is required.' }
    $temp = Join-Path $PSScriptRoot ('.bootstrap-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $temp | Out-Null
    try {
        $archive = Join-Path $temp 'python.tar.gz'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -UseBasicParsing -Uri '@PYTHON_URL@' -OutFile $archive
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash -ne '@PYTHON_SHA256@') { throw 'Python archive checksum mismatch.' }
        & $tar -xf $archive -C $temp
        if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath (Join-Path $temp 'python\python.exe'))) { throw 'Python extraction failed.' }
        [IO.Directory]::Move((Join-Path $temp 'python'), $runtime)
    } finally { Remove-Item -Recurse -Force -LiteralPath $temp }
}
& $python -I (Join-Path $PSScriptRoot 'portable.py') $action @forward
exit $LASTEXITCODE
