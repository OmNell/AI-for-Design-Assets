#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Windows', 'Docker')][string]$Target,
    [ValidateSet('Apply', 'Rollback')][string]$Action = 'Apply',
    [string]$Root = (Join-Path $env:ProgramData 'NASDesignWorkbench')
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
if ($env:OS -ne 'Windows_NT') { throw '请在安装工作台的 Windows 主机上运行。' }

$helper = Join-Path $PSScriptRoot 'update_manual.py'
$files = @('README.txt', 'SHA256SUMS', 'Update-Manual.ps1', 'update_manual.py', 'BASE-SHA256SUMS', 'help')
$contents = @(Get-ChildItem -LiteralPath $PSScriptRoot)
if (@(Compare-Object -ReferenceObject $files -DifferenceObject @($contents.Name) -CaseSensitive).Count) {
    throw '请将手册更新包完整解压到单独的空目录。'
}
$items = @((Get-Item -LiteralPath $PSScriptRoot -Force)) + @(Get-ChildItem -LiteralPath $PSScriptRoot -Force)
if (@($items | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }).Count) {
    throw '手册更新包的文件和目录不能是链接。'
}
$sums = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'SHA256SUMS') -Encoding UTF8
$entry = @($sums | Where-Object { $_ -cmatch '^[0-9a-f]{64}  update_manual\.py$' })
if ($entry.Count -ne 1 -or (Get-FileHash -Algorithm SHA256 -LiteralPath $helper).Hash -ne $entry[0].Substring(0,64)) {
    throw '更新程序校验失败，请重新核实更新包。'
}
$operation = if ($Action -eq 'Rollback') { 'Rollback' } else { 'Apply' }

function Invoke-LocalDocker {
    & docker.exe @args
    if ($LASTEXITCODE -ne 0) { throw "Docker 操作失败，退出码 $LASTEXITCODE。" }
}

$lockName = if ($Target -eq 'Docker') { 'Global\NASDesignWorkbenchDockerInstaller' } else { 'Global\NASDesignWorkbenchManual' }
$mutex = New-Object Threading.Mutex($false, $lockName)
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { throw '另一项部署操作正在执行，请稍后重试。' }
    if ($Target -eq 'Windows') {
        $Root = (Resolve-Path -LiteralPath $Root).Path
        $service = Get-CimInstance Win32_Service -Filter "Name='NASDesignWorkbench'"
        $state = Get-Content -LiteralPath (Join-Path $Root 'installation.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($Root -notmatch '^[A-Z]:\\.+' -or !$service -or $service.PathName.Trim('"') -ne (Join-Path $Root 'tools\nssm.exe') -or
            $state.service -ne 'NASDesignWorkbench' -or $state.release -notmatch '^v\d+\.\d+\.\d+(?:-rc\.\d+)?-[a-f0-9]{8}$') {
            throw '请使用本机工作台原生服务的安装根目录。'
        }
        $python = Join-Path $Root "releases\$($state.release)\.venv\Scripts\python.exe"
        $dest = Join-Path $Root 'help'
        if ((Get-Item -LiteralPath $Root -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw '原生服务安装根目录不能是链接。'
        }
        & $python -I -S $helper $dest $operation
        if ($LASTEXITCODE -ne 0) { throw '未完成手册更新，请核对原帮助资料和更新包。' }
    } else {
        if ($PSBoundParameters.ContainsKey('Root')) { throw 'Docker 部署不使用 -Root。' }
        $context = Invoke-LocalDocker context show
        $endpoint = Invoke-LocalDocker context inspect $context --format '{{.Endpoints.docker.Host}}'
        if ($env:DOCKER_HOST -and !$env:DOCKER_CONTEXT) { $endpoint = $env:DOCKER_HOST }
        if ($endpoint -notmatch '^npipe://' -or (Invoke-LocalDocker info --format '{{.OSType}}') -ne 'linux') {
            throw '请选择本机 Docker Desktop 的 Linux 容器。'
        }
        $volume = 'nas-design-workbench-help'
        $owner = 'windows-docker-v1'
        $ids = @(Invoke-LocalDocker ps -aq --filter 'label=com.docker.compose.project=nas-design-workbench' --filter 'label=com.docker.compose.service=web')
        if ($ids.Count -ne 1) { throw '请先在本机安装或升级工作台。' }
        $web = @(Invoke-LocalDocker inspect $ids[0] | Out-String | ConvertFrom-Json)[0]
        $mount = @($web.Mounts | Where-Object { $_.Destination -eq '/workbench-help' })
        if ($web.Config.Labels.'io.nas-workbench.distribution' -ne $owner -or $mount.Count -ne 1 -or
            $mount[0].Type -ne 'volume' -or $mount[0].Name -ne $volume -or $mount[0].RW -ne $false -or
            $web.Config.Env -notcontains 'NASWB_HELP_DIR=/workbench-help') {
            throw '未检测到受管工作台的只读帮助卷，请先升级工作台。'
        }
        $info = @(Invoke-LocalDocker volume inspect $volume | Out-String | ConvertFrom-Json)[0]
        $customOptions = $info.PSObject.Properties['Options'] -and $null -ne $info.Options -and @($info.Options.PSObject.Properties).Count
        if ($info.Driver -ne 'local' -or $customOptions -or $info.Labels.'io.nas-workbench.distribution' -ne $owner -or
            $info.Labels.'io.nas-workbench.purpose' -ne 'help') { throw '帮助卷归属校验失败。' }
        Invoke-LocalDocker run --rm --pull never --platform linux/amd64 --network none --read-only --user 0:0 `
            -v "${PSScriptRoot}:/patch:ro" --mount "type=volume,src=$volume,dst=/help,volume-nocopy" `
            --entrypoint python $web.Image -I -S /patch/update_manual.py /help $operation
    }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
if ($operation -eq 'Rollback') {
    Write-Host '手册已恢复至 v1.1.27。视频未更改。'
} else {
    Write-Host '手册已更新至 v1.1.29，视频沿用 v1.1.27。请刷新工作台的「帮助」页面。'
}
