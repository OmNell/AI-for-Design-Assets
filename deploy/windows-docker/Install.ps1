#requires -Version 5.1
[CmdletBinding()]
param([string]$ConfigPath = (Join-Path $PSScriptRoot 'config.yaml'))
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$tag = 'nas-design-workbench:1.1.31'
$project = 'nas-design-workbench'
$volume = 'nas-design-workbench-state-v131-clean'
$owner = 'windows-docker-v1'
$helpVolume = 'nas-design-workbench-help'
$previewVolume = 'nas-design-workbench-office-v1'
$composePath = Join-Path $PSScriptRoot 'compose.yaml'
$compose = @('compose', '--project-name', $project, '--project-directory', $PSScriptRoot, '-f', $composePath)

function Invoke-Docker {
    & docker.exe @args
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed (exit $LASTEXITCODE)." }
}

function Assert-HelpVolume([switch]$Create) {
    if ($Create -and @(Invoke-Docker volume ls --format '{{.Name}}') -notcontains $helpVolume) {
        $null = Invoke-Docker volume create --label "io.nas-workbench.distribution=$owner" --label 'io.nas-workbench.purpose=help' $helpVolume
    }
    $info = @(Invoke-Docker volume inspect $helpVolume | Out-String | ConvertFrom-Json)[0]
    $customOptions = $info.PSObject.Properties['Options'] -and $null -ne $info.Options -and @($info.Options.PSObject.Properties).Count
    if ($info.Driver -ne 'local' -or $customOptions -or $info.Labels.'io.nas-workbench.distribution' -ne $owner -or
        $info.Labels.'io.nas-workbench.purpose' -ne 'help') {
        throw 'Expected a local workbench help volume. Check its origin before continuing.'
    }
}

function Assert-PreviewVolume([switch]$Create) {
    if ($Create -and @(Invoke-Docker volume ls --format '{{.Name}}') -notcontains $previewVolume) {
        $null = Invoke-Docker volume create --label "io.nas-workbench.distribution=$owner" --label 'io.nas-workbench.purpose=office-socket' $previewVolume
    }
    $info = @(Invoke-Docker volume inspect $previewVolume | Out-String | ConvertFrom-Json)[0]
    $customOptions = $info.PSObject.Properties['Options'] -and $null -ne $info.Options -and @($info.Options.PSObject.Properties).Count
    if ($info.Driver -ne 'local' -or $customOptions -or $info.Labels.'io.nas-workbench.distribution' -ne $owner -or
        $info.Labels.'io.nas-workbench.purpose' -ne 'office-socket') {
        throw 'Expected a local workbench preview socket volume. Check its origin before continuing.'
    }
}

function Assert-PreviewMount($Web) {
    $mounts = @($Web.Mounts | Where-Object { $_.Destination -eq '/run/preview' })
    if ($mounts.Count -ne 1 -or $mounts[0].Type -ne 'volume' -or $mounts[0].Name -ne $previewVolume -or
        $mounts[0].RW -ne $false -or $Web.Config.Env -notcontains 'NASWB_OFFICE_SOCKET=/run/preview/office.sock') {
        throw 'Expected the preview socket volume to be mounted read-only at /run/preview.'
    }
}

function Assert-HelpMount($Web) {
    $helpMounts = @($Web.Mounts | Where-Object { $_.Destination -eq '/workbench-help' })
    if ($helpMounts.Count -ne 1 -or $helpMounts[0].Type -ne 'volume' -or $helpMounts[0].Name -ne $helpVolume -or
        $helpMounts[0].RW -ne $false -or $Web.Config.Env -notcontains 'NASWB_HELP_DIR=/workbench-help') {
        throw 'Expected the workbench help volume to be mounted read-only at /workbench-help.'
    }
}

function Assert-VolumeOwner {
    $info = @(Invoke-Docker volume inspect $volume | Out-String | ConvertFrom-Json)[0]
    if ($info.Labels.'io.nas-workbench.distribution' -ne $owner -or $info.Labels.'io.nas-workbench.fresh-version' -ne '1.1.31') {
        throw 'The target volume belongs to another installation.'
    }
}

function Confirm-Package {
    $sums = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'SHA256SUMS')
    foreach ($name in @('workbench-image.tar.gz', 'init-volume.py', 'compose.yaml')) {
        $entry = @($sums | Where-Object { $_ -match ('^[0-9a-f]{64}  ' + [regex]::Escape($name) + '$') })
        if ($entry.Count -ne 1 -or (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $PSScriptRoot $name)).Hash -ne $entry[0].Substring(0,64)) {
            throw "Package checksum failed: $name"
        }
    }
}

$mutex = New-Object Threading.Mutex($false, 'Global\NASDesignWorkbenchDockerInstaller')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { throw 'Another deployment operation is running.' }
    if ($env:OS -ne 'Windows_NT') { throw 'Use Windows PowerShell on the local Docker Desktop host.' }
    $context = Invoke-Docker context show
    $endpoint = Invoke-Docker context inspect $context --format '{{.Endpoints.docker.Host}}'
    if ($env:DOCKER_HOST -and !$env:DOCKER_CONTEXT) { $endpoint = $env:DOCKER_HOST }
    if ($endpoint -notmatch '^npipe://' -or (Invoke-Docker info --format '{{.OSType}}') -ne 'linux') { throw 'Select local Docker Desktop with Linux containers.' }
    Confirm-Package
    $ids = @(Invoke-Docker ps -aq --filter "label=com.docker.compose.project=$project")
    if ($ids.Count -gt 0) {
        if ($ids.Count -ne 1) { throw 'An existing workbench installation was found. Use Upgrade.ps1.' }
        $web = @(Invoke-Docker inspect $ids[0] | Out-String | ConvertFrom-Json)[0]
        $mounts = @($web.Mounts | Where-Object { $_.Destination -eq '/state' })
        $labels = $web.Config.Labels
        if ($web.Config.Image -ne $tag -or $labels.'com.docker.compose.service' -ne 'web' -or
            $labels.'io.nas-workbench.distribution' -ne $owner -or $labels.'com.docker.compose.project.config_files' -ne $composePath -or
            $mounts.Count -ne 1 -or $mounts[0].Type -ne 'volume' -or $mounts[0].Name -ne $volume) {
            throw 'An existing workbench installation was found. Use its original installation or Upgrade.ps1.'
        }
        Assert-VolumeOwner
        Assert-HelpVolume
        Assert-PreviewVolume
        Assert-HelpMount $web
        Assert-PreviewMount $web
        if (!$web.State.Running) { Invoke-Docker start $web.Id | Out-Host }
    } else {
        $inputFile = (Get-Item -LiteralPath $ConfigPath).FullName
        $volumes = @(Invoke-Docker volume ls --format '{{.Name}}')
        if (@($volumes | Where-Object { $_ -like 'nas-design-workbench-state*' -and $_ -ne $volume }).Count) {
            throw 'Existing workbench state was found. Restore or upgrade the existing deployment.'
        }
        if ($volumes -contains $volume) {
            Assert-VolumeOwner
            if (@(Invoke-Docker ps -aq --filter "volume=$volume").Count) { throw 'Another container uses the target volume.' }
        }
        Invoke-Docker image load --input (Join-Path $PSScriptRoot 'workbench-image.tar.gz') | Out-Host
        if ((Invoke-Docker image inspect --format '{{.Os}}/{{.Architecture}}' $tag) -ne 'linux/amd64') { throw 'Unexpected image architecture.' }
        Assert-HelpVolume -Create
        Assert-PreviewVolume -Create
        if ($volumes -notcontains $volume) {
            Invoke-Docker volume create --label "io.nas-workbench.distribution=$owner" --label 'io.nas-workbench.fresh-version=1.1.31' $volume | Out-Host
            Assert-VolumeOwner
        }
        $init = Join-Path $PSScriptRoot 'init-volume.py'
        Invoke-Docker run --rm --pull never --network none --read-only --platform linux/amd64 --mount "type=volume,src=$volume,dst=/state,volume-nocopy" -v "${inputFile}:/input.yaml:ro" -v "${init}:/init.py:ro" --entrypoint python $tag /init.py | Out-Host
        Invoke-Docker @compose up -d --no-build --pull never web | Out-Host
    }
    $id = Invoke-Docker @compose ps -aq web
    for ($n = 0; $n -lt 75; $n++) {
        $health = Invoke-Docker inspect --format '{{.State.Health.Status}}' $id
        if ($health -eq 'healthy') {
            $web = @(Invoke-Docker inspect $id | Out-String | ConvertFrom-Json)[0]
            Assert-HelpMount $web
            Assert-PreviewMount $web
            Write-Host "Workbench 1.1.31 is healthy. State volume: $volume. Help volume: $helpVolume"
            return
        }
        if ($health -eq 'unhealthy') { break }
        Start-Sleep -Seconds 2
    }
    throw 'The container did not become healthy. Inspect docker compose logs web in this directory before retrying.'
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
