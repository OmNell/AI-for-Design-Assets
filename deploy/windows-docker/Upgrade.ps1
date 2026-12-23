#requires -Version 5.1
[CmdletBinding()]
param([ValidateSet('Apply','Status','Start','Stop','Rollback')][string]$Action = 'Apply')
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$project = 'nas-design-workbench'
$originalVolume = 'nas-design-workbench-state'
$tag = 'nas-design-workbench:1.1.32'
$previousTag = 'nas-design-workbench:1.1.18'
$legacy = 'nas-design-workbench:1.1.17'
$hotfix = 'nas-design-workbench:1.1.17-reviewfix-20261207'
$distribution = 'io.nas-workbench.distribution'
$owner = 'windows-docker-v1'
$helpVolume = 'nas-design-workbench-help'
$previewVolume = 'nas-design-workbench-office-v1'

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

function Get-Web {
    $ids = @(Invoke-Docker ps -aq --filter "label=com.docker.compose.project=$project" --filter 'label=com.docker.compose.service=web')
    if ($ids.Count -ne 1) { throw 'Expected exactly one existing workbench web container.' }
    $web = @(Invoke-Docker inspect $ids[0] | Out-String | ConvertFrom-Json)[0]
    if ($web.Config.Labels.$distribution -ne $owner) { throw 'The container is not managed by the Windows Docker installer.' }
    return $web
}

function Get-StateVolume($Web) {
    $mounts = @($Web.Mounts | Where-Object { $_.Destination -eq '/state' })
    if ($mounts.Count -ne 1 -or $mounts[0].Type -ne 'volume') { throw 'Expected /state to be a named volume.' }
    return $mounts[0].Name
}

function Get-ComposeFiles($Web) {
    $label = $Web.Config.Labels.'com.docker.compose.project.config_files'
    if (Test-Path -LiteralPath $label -PathType Leaf) { return $label }
    $paths = @($label.Split(',') | ForEach-Object { $_.Trim() })
    foreach ($file in $paths) {
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw 'Keep the original deployment and previous upgrade directories at their original paths.' }
    }
    return $paths
}

function Get-SourceRevision([string]$ImageName, [string]$VolumeName) {
    if ($ImageName -eq $legacy -and $VolumeName -eq $originalVolume) { return '0027_company_map_retirement' }
    if ($ImageName -eq $hotfix -and $VolumeName -match '^nas-design-workbench-state-reviewfix-[0-9a-f]{32}$') { return '0028_action_receipts' }
    if ($ImageName -eq 'nas-design-workbench:1.1.19' -and $VolumeName -match '^nas-design-workbench-state-v119-[0-9a-f]{32}$') { return '0029_product_remix' }
    if ($ImageName -eq 'nas-design-workbench:1.1.20' -and $VolumeName -match '^nas-design-workbench-state-v120-[0-9a-f]{32}$') { return '0030_usage_dashboard' }
    if ($ImageName -eq 'nas-design-workbench:1.1.21' -and $VolumeName -match '^nas-design-workbench-state-v121-[0-9a-f]{32}$') { return '0030_usage_dashboard' }
    if ($ImageName -eq 'nas-design-workbench:1.1.22' -and $VolumeName -match '^nas-design-workbench-state-v122-(?:clean|[0-9a-f]{32})$') { return '0030_usage_dashboard' }
    if ($ImageName -eq 'nas-design-workbench:1.1.23' -and $VolumeName -match '^nas-design-workbench-state-v123-(?:clean|[0-9a-f]{32})$') { return '0030_usage_dashboard' }
    if ($ImageName -eq 'nas-design-workbench:1.1.24' -and $VolumeName -match '^nas-design-workbench-state-v124-(?:clean|[0-9a-f]{32})$') { return '0031_usage_upload_details' }
    if ($ImageName -eq 'nas-design-workbench:1.1.25' -and $VolumeName -match '^nas-design-workbench-state-v125-(?:clean|[0-9a-f]{32})$') { return '0031_usage_upload_details' }
    if ($ImageName -eq 'nas-design-workbench:1.1.26' -and $VolumeName -match '^nas-design-workbench-state-v126-(?:clean|[0-9a-f]{32})$') { return '0031_usage_upload_details' }
    if ($ImageName -eq 'nas-design-workbench:1.1.27' -and $VolumeName -match '^nas-design-workbench-state-v127-(?:clean|[0-9a-f]{32})$') { return '0032_search_fields' }
    if ($ImageName -eq 'nas-design-workbench:1.1.28' -and $VolumeName -match '^nas-design-workbench-state-v128-(?:clean|[0-9a-f]{32})$') { return '0032_search_fields' }
    if ($ImageName -eq 'nas-design-workbench:1.1.29' -and $VolumeName -match '^nas-design-workbench-state-v129-(?:clean|[0-9a-f]{32})$') { return '0033_project_categories' }
    if ($ImageName -eq 'nas-design-workbench:1.1.30' -and $VolumeName -match '^nas-design-workbench-state-v130-(?:clean|[0-9a-f]{32})$') { return '0034_briefings' }
    if ($ImageName -eq 'nas-design-workbench:1.1.31' -and $VolumeName -match '^nas-design-workbench-state-v131-(?:clean|[0-9a-f]{32})$') { return '0034_briefings' }
    if ($ImageName -eq $previousTag -and $VolumeName -match '^nas-design-workbench-state-v118-[0-9a-f]{32}$') { return '0028_action_receipts' }
    throw 'Expected an existing v1.1.31, v1.1.30, v1.1.29, v1.1.28, v1.1.27, v1.1.26, v1.1.25, v1.1.24, v1.1.23, v1.1.22, v1.1.21, v1.1.20, v1.1.19, v1.1.18, v1.1.17 or v1.1.17 review hotfix installation.'
}

function Get-ComposeArgs([string]$Folder,[string[]]$ComposeFiles) {
    $result = @('compose','--project-name',$project,'--project-directory',$Folder)
    foreach ($file in $ComposeFiles) { $result += @('-f',$file) }
    return $result
}

function Assert-VolumeOwner([string]$VolumeName) {
    $source = @(Invoke-Docker volume inspect $VolumeName | Out-String | ConvertFrom-Json)[0]
    if ($source.Labels.$distribution -ne $owner) { throw 'Unexpected source volume owner.' }
}

function Test-Package {
    foreach ($name in @('workbench-image.tar.gz','stage-volume.py')) {
        $matchesFound = @(Get-Content -LiteralPath (Join-Path $PSScriptRoot 'SHA256SUMS') | Where-Object { $_ -match ('^[0-9a-f]{64}  ' + [regex]::Escape($name) + '$') })
        if ($matchesFound.Count -ne 1 -or (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $PSScriptRoot $name)).Hash -ne $matchesFound[0].Substring(0,64)) {
            throw "Checksum verification failed for $name."
        }
    }
}

function Get-PythonCommand([string]$Code) {
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Code))
    return "exec(__import__('base64').b64decode('$encoded'))"
}

function Wait-Healthy([string]$Volume, [string]$ImageName = $tag) {
    for ($n = 0; $n -lt 60; $n++) {
        $web = Get-Web
        if (!$web.State.Running -or $web.State.Health.Status -eq 'unhealthy') { break }
        if ($web.State.Health.Status -eq 'healthy') {
            if ((Get-StateVolume $web) -ne $Volume -or $web.Config.Image -ne $ImageName) { throw 'Unexpected volume or image after upgrade.' }
            if ($ImageName -ne $tag) { return }
            Assert-HelpMount $web
            Assert-PreviewMount $web
            $check = Get-PythonCommand "import sqlite3; db=sqlite3.connect('file:/state/data/app.db?mode=ro',uri=True); assert db.execute('select version_num from alembic_version').fetchone()==('0034_briefings',); assert db.execute('select revision from search_revision where id=1').fetchone()[0]>=0; [db.execute('select 1 from '+t+' limit 1') for t in ('field_indexes','field_vectors','product_field_embeddings','briefings','briefing_deliveries')]; assert not db.execute('pragma foreign_key_check').fetchone(); print('Updated schema verified.')"
            Invoke-Docker exec $web.Id python -c $check | Out-Host
            return
        }
        Start-Sleep -Seconds 2
    }
    throw 'The updated container did not become healthy.'
}

$mutex = New-Object Threading.Mutex($false, 'Global\NASDesignWorkbenchDockerInstaller')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { throw 'A workbench deployment operation is already running.' }
    if ($env:OS -ne 'Windows_NT') { throw 'Use Windows PowerShell on the existing Docker Desktop host.' }
    $context = Invoke-Docker context show
    $endpoint = Invoke-Docker context inspect $context --format '{{.Endpoints.docker.Host}}'
    if ($env:DOCKER_HOST -and !$env:DOCKER_CONTEXT) { $endpoint = $env:DOCKER_HOST }
    if ($endpoint -notmatch '^npipe://' -or (Invoke-Docker info --format '{{.OSType}}') -ne 'linux') { throw 'Select local Docker Desktop with Linux containers.' }
    $web = Get-Web
    $volume = Get-StateVolume $web
    if ($Action -eq 'Status') {
        Write-Host "Container $($web.Name)  Image $($web.Config.Image)  Running $($web.State.Running)  Volume $volume"
        return
    }
    if ($Action -in @('Start','Stop')) {
        if ($web.Config.Image -ne $tag) { throw 'The upgraded container is not installed.' }
        if ($Action -eq 'Stop') { Invoke-Docker stop --timeout 45 $web.Id | Out-Host }
        else { Assert-HelpVolume; Assert-HelpMount $web; Assert-PreviewVolume; Assert-PreviewMount $web; Invoke-Docker start $web.Id | Out-Host; Wait-Healthy $volume }
        return
    }
    $folder = $web.Config.Labels.'com.docker.compose.project.working_dir'
    if (!(Test-Path -LiteralPath $folder -PathType Container)) { throw 'The original deployment directory is missing.' }
    $files = @(Get-ComposeFiles $web)
    if ($Action -eq 'Rollback') {
        if ($web.Config.Image -ne $tag -or $files.Count -lt 2 -or
            $volume -notmatch '^nas-design-workbench-state-v132-[0-9a-f]{32}$' -or
            [IO.Path]::GetFileName($files[-1]) -ne "compose-$volume.yml") {
            throw 'This container does not have a v1.1.32 rollback configuration.'
        }
        $previous = @(Get-ComposeArgs $folder $files[0..($files.Count - 2)])
        $model = Invoke-Docker @previous config --format json | Out-String | ConvertFrom-Json
        $null = Get-SourceRevision $model.services.web.image $model.volumes.state.name
        Assert-VolumeOwner $model.volumes.state.name
        $wasRunning = $web.State.Running
        try {
            Invoke-Docker @previous up -d --no-deps --no-build --pull never web | Out-Host
            Wait-Healthy $model.volumes.state.name $model.services.web.image
            if (!$wasRunning) { Invoke-Docker @previous stop web | Out-Host }
        } catch {
            $restore = @(Get-ComposeArgs $folder $files)
            Invoke-Docker @restore up -d --no-deps --no-build --pull never web | Out-Host
            if (!$wasRunning) { Invoke-Docker @restore stop web | Out-Host }
            throw
        }
        Write-Host "Previous deployment restored on $($model.volumes.state.name). The updated volume remains available at $volume."
        return
    }
    if ($web.Config.Image -eq $tag) { throw 'The running installation already uses the target tag. Do not replace a deployed image with the same version.' }
    $schema = Get-SourceRevision $web.Config.Image $volume
    Assert-VolumeOwner $volume
    $base = @(Get-ComposeArgs $folder $files)
    $env:COMPOSE_IGNORE_ORPHANS = '1'
    $originalModel = Invoke-Docker @base config --format json | Out-String | ConvertFrom-Json
    if ($originalModel.services.web.image -ne $web.Config.Image -or $originalModel.volumes.state.name -ne $volume) {
        throw 'The saved compose configuration does not match the running installation.'
    }
    Test-Package
    Invoke-Docker image load --input (Join-Path $PSScriptRoot 'workbench-image.tar.gz') | Out-Host
    if ((Invoke-Docker image inspect --format '{{.Os}}/{{.Architecture}}' $tag) -ne 'linux/amd64') { throw 'Image verification failed.' }
    $next = "nas-design-workbench-state-v132-$([Guid]::NewGuid().ToString('N'))"
    $override = Join-Path $PSScriptRoot ("compose-" + $next + ".yml")
    $health = "import json,urllib.request; r=json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/health',timeout=3)); assert r['mode']=='prod' and r['version'].lstrip('v')=='1.1.32' and r['database_available']"
    $healthYaml = ConvertTo-Json -Compress -InputObject @('CMD','python','-c',$health)
    @"
services:
  web:
    image: $tag
    environment:
      NASWB_HELP_DIR: /workbench-help
      NASWB_OFFICE_SOCKET: /run/preview/office.sock
    volumes:
      - help:/workbench-help:ro
      - preview:/run/preview:ro
    healthcheck:
      test: $healthYaml
volumes:
  preview:
    name: nas-design-workbench-office-v1
    external: true
  help:
    name: $helpVolume
    external: true
  state:
    name: $next
    external: true
"@ | Set-Content -LiteralPath $override -Encoding Ascii
    $updated = $base + @('-f',$override)
    $model = Invoke-Docker @updated config --format json | Out-String | ConvertFrom-Json
    if ($model.services.web.image -ne $tag -or $model.volumes.state.name -ne $next -or !$model.volumes.state.external) { throw 'Merged compose configuration is invalid.' }
    $mounts = @($model.services.web.volumes | Where-Object { $_.target -eq '/workbench-help' })
    if ($model.volumes.help.name -ne $helpVolume -or !$model.volumes.help.external -or
        $mounts.Count -ne 1 -or $mounts[0].type -ne 'volume' -or $mounts[0].source -ne 'help' -or !$mounts[0].read_only -or
        $model.services.web.environment.NASWB_HELP_DIR -ne '/workbench-help') {
        throw 'Merged compose configuration does not reference the read-only help volume.'
    }
    $previewMounts = @($model.services.web.volumes | Where-Object { $_.target -eq '/run/preview' })
    if ($model.volumes.preview.name -ne $previewVolume -or !$model.volumes.preview.external -or
        $previewMounts.Count -ne 1 -or $previewMounts[0].type -ne 'volume' -or $previewMounts[0].source -ne 'preview' -or !$previewMounts[0].read_only -or
        $model.services.web.environment.NASWB_OFFICE_SOCKET -ne '/run/preview/office.sock') {
        throw 'Merged compose configuration does not reference the read-only preview socket volume.'
    }
    Assert-HelpVolume -Create
    Assert-PreviewVolume -Create
    $null = Invoke-Docker volume create --label "$distribution=$owner" $next
    $wasRunning = $web.State.Running
    $recreating = $false
    try {
        if ($wasRunning) { Invoke-Docker stop --timeout 45 $web.Id | Out-Host }
        if (@(Invoke-Docker ps -q --filter "volume=$volume").Count -ne 0) { throw 'Another running container uses the original data. Close it before upgrading.' }
        $clone = Get-PythonCommand ([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'stage-volume.py'),[Text.Encoding]::UTF8))
        Invoke-Docker run --rm --pull never --network none --read-only --platform linux/amd64 --mount "type=volume,src=$volume,dst=/original,readonly,volume-nocopy" --mount "type=volume,src=$next,dst=/upgrade,volume-nocopy" --entrypoint python $tag -c $clone $schema | Out-Host
        $recreating = $true
        Invoke-Docker @updated up -d --no-deps --no-build --pull never web | Out-Host
        Wait-Healthy $next
        Write-Host "Updated. Active volume $next. The complete pre-upgrade volume is preserved as $volume."
    } catch {
        $failure = $_
        if ($recreating) {
            Write-Warning 'Restoring the former container configuration on the original volume.'
            Invoke-Docker @base up -d --no-deps --no-build --pull never web | Out-Host
            if (!$wasRunning) { Invoke-Docker @base stop web | Out-Host }
        } elseif ($wasRunning) { Invoke-Docker start $web.Id | Out-Host }
        throw $failure
    }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
