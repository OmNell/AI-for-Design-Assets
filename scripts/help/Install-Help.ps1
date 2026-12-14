#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Windows', 'Docker')][string]$Target,
    [string]$Root = (Join-Path $env:ProgramData 'NASDesignWorkbench')
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
if ($env:OS -ne 'Windows_NT') { throw '请在安装工作台的 Windows 主机上运行。' }

$source = Join-Path $PSScriptRoot 'help'
$names = @('cover.jpg', 'manual.pdf', 'uploader.pdf', 'first-review.pdf', 'final-review.pdf',
           'business.pdf', 'admin.pdf', 'checklist.pdf') + @(0..6 | ForEach-Object { "lesson-0$_.mp4" }) + 'index.html'
$sums = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'SHA256SUMS') -Encoding UTF8
$hashes = [ordered]@{}
foreach ($name in $names) {
    $lines = @($sums | Where-Object { $_ -cmatch ('^[0-9a-f]{64}  help/' + [regex]::Escape($name) + '$') })
    if ($lines.Count -ne 1) { throw "资料包校验清单缺少或重复记录 $name。" }
    $hashes[$name] = $lines[0].Substring(0, 64)
}
$items = @((Get-Item -LiteralPath $source -Force)) + @(Get-ChildItem -LiteralPath $source -Force)
if ($items.Count -ne $names.Count + 1 -or @($items | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }).Count) {
    throw '请解压完整的原始帮助资料包，help 目录不能包含链接或多余文件。'
}

# 共用相同的逐文件校验和续装逻辑。最后发布首页，已存在的文件绝不覆盖。
$copy = @'
import base64, hashlib, json, os, shutil, sys, tempfile
from pathlib import Path

src, dest = map(Path, sys.argv[1:3])
hashes = json.loads(base64.b64decode(sys.argv[3]))

def check(path, expected):
    if path.is_symlink() or not path.is_file():
        sys.exit(f"Missing or unsupported help file: {path.name}")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            sys.exit(f"Checksum mismatch: {path.name}. Existing files are never overwritten.")

for name, expected in hashes.items():
    check(src / name, expected)
if dest.is_symlink() or dest.is_junction() or src.resolve() == dest.resolve():
    sys.exit("Invalid help destination. Extract the package outside the installation.")
dest.mkdir(mode=0o755, exist_ok=True)
staged = {}
for path in dest.iterdir():
    if path.name in hashes:
        check(path, hashes[path.name])
    elif path.name.startswith(".install-") and path.suffix == ".tmp" and path.is_file() and not path.is_symlink():
        staged[path.stat().st_ino] = path
    else:
        sys.exit("Unexpected contents in the help directory. Check the installation.")
for name, expected in hashes.items():
    target = dest / name
    if target.exists():
        # 容器可能在 link 与 unlink 之间退出。只清理与已校验目标同一文件的暂存名。
        info = target.stat()
        if info.st_nlink > 1:
            alias = staged.get(info.st_ino)
            if os.name == "nt" or info.st_nlink != 2 or alias is None or not alias.samefile(target):
                sys.exit(f"Unexpected hard link: {name}")
            alias.unlink()
        continue
    with tempfile.NamedTemporaryFile(dir=dest, prefix=".install-", suffix=".tmp", delete=False) as stage:
        temp = Path(stage.name)
    try:
        shutil.copyfile(src / name, temp)
        check(temp, expected)
        if os.name == "nt":
            temp.rename(target)  # Windows refuses to replace existing files.
        else:
            temp.chmod(0o644)
            os.link(temp, target)
    finally:
        temp.unlink(missing_ok=True)
'@
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($copy))
$code = "exec(__import__('base64').b64decode('$encoded'))"
$manifest = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($hashes | ConvertTo-Json -Compress)))

function Invoke-LocalDocker {
    & docker.exe @args
    if ($LASTEXITCODE -ne 0) { throw "Docker 操作失败，退出码 $LASTEXITCODE。" }
}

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
    # 新目录和临时文件均在安装根目录内创建，继承原生安装器授予 LocalService 的读取权限。
    & $python -I -S -c $code $source $dest $manifest
    if ($LASTEXITCODE -ne 0) { throw '安装未完成，请核对资料包和安装目录后重试。' }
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
        -v "${source}:/input:ro" --mount "type=volume,src=$volume,dst=/help,volume-nocopy" `
        --entrypoint python $web.Image -I -S -c $code /input /help $manifest
}
Write-Host '帮助资料已安装并校验。请打开工作台的「帮助」查看，不需要重启工作台。'
