param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('install', 'uninstall', 'start', 'stop', 'status')]
    [string]$Action
)

$ErrorActionPreference = 'Stop'
$RepoDir = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$VbsPath = Join-Path $PSScriptRoot 'start-watch-hidden.vbs'
$StartupDir = [Environment]::GetFolderPath('Startup')
$ShortcutPath = Join-Path $StartupDir 'AI-Memory-Hub-Community-Watcher.lnk'
if ($Action -eq 'uninstall') {
    if (Test-Path -LiteralPath $ShortcutPath) {
        Remove-Item -LiteralPath $ShortcutPath
    }
    Write-Output '社区版开机自启已移除。'
    return
}
$OriginalPythonPath = $env:PYTHONPATH
$OriginalPythonEncoding = $env:PYTHONIOENCODING
try {
    $env:PYTHONPATH = Join-Path $RepoDir 'src'
    $env:PYTHONIOENCODING = 'utf-8'
    $ConfigText = @'
import json
import sys
from pathlib import Path
from ai_memory_hub.config import load_config, require_sources
from ai_memory_hub.storage import validate_config
p = Path.home() / '.ai-memory-hub-community' / 'config.json'
result = {'state': 'missing', 'exists': False, 'ready': False, 'config': str(p.absolute()),
          'output': None, 'pythonw': str(Path(sys.executable).with_name('pythonw.exe'))}
phase = 'config'
try:
    p.stat()
    result['exists'] = True
    c = load_config(p)
    phase = 'paths'
    validate_config(c)
    result['output'] = str(c.output_dir.resolve())
    phase = 'sources'
    if any(s.enabled and s.adapter != 'pending' for s in c.sources):
        require_sources(c)
        result['ready'] = True
        result['state'] = 'ready'
    else:
        result['state'] = 'unselected'
except FileNotFoundError:
    result['state'] = 'io-error' if result['exists'] else 'missing'
except PermissionError:
    result['state'] = 'permission'
except OSError:
    result['state'] = 'io-error'
except (ValueError, TypeError, KeyError, AttributeError):
    result['state'] = 'invalid-path' if phase == 'paths' else 'invalid-config'
print(json.dumps(result))
'@ | & python -B -
    if ($LASTEXITCODE -ne 0) { throw '无法读取本项目配置。' }
    $HubConfig = $ConfigText | ConvertFrom-Json
} finally {
    $env:PYTHONPATH = $OriginalPythonPath
    $env:PYTHONIOENCODING = $OriginalPythonEncoding
}
switch ($HubConfig.state) {
    'permission' { throw '无法读取现有社区版配置或检查目录权限，请检查当前账户的访问权限。' }
    'io-error' { throw '无法读取现有社区版配置或访问目录，请检查文件及磁盘状态。' }
    'invalid-config' { throw '现有社区版配置格式或字段无效，请检查当前配置。' }
    'invalid-path' { throw '现有社区版目录配置不安全，请检查目录重叠、Git 目录、链接或路径格式。' }
}
if ($HubConfig.state -notin @('missing', 'unselected', 'ready')) {
    throw '无法确认社区版配置状态，请检查 Python 环境。'
}
if ($Action -in @('install', 'start')) {
    if ($HubConfig.state -eq 'missing') {
        throw '尚未创建社区版配置，请先运行 python -m ai_memory_hub init --source ID。'
    }
    if ($HubConfig.state -eq 'unselected') {
        throw '现有社区版配置尚未启用来源，请检查当前配置并明确启用至少一个已支持的来源。'
    }
    if (-not (Test-Path -LiteralPath $HubConfig.pythonw -PathType Leaf)) {
        throw '当前 Python 环境缺少 pythonw.exe。请使用完整的 Windows Python 安装。'
    }
}
if (-not $HubConfig.exists) {
    if ($Action -eq 'status') {
        $autostart = if (Test-Path -LiteralPath $ShortcutPath) { '已启用' } else { '未启用' }
        Write-Output "社区版开机自启 $autostart"
    }
    Write-Output '尚未创建社区版用户配置，无法定位监听实例。'
    return
}
$MetaDir = Join-Path $HubConfig.output '.ai-memory-hub'
$PidFile = Join-Path $MetaDir 'watcher.pid'
$LaunchArguments = '"' + $VbsPath + '" "' + $HubConfig.pythonw + '"'

function Get-VerifiedHubWatcher {
    if (-not (Test-Path -LiteralPath $PidFile)) { return $null }
    try {
        $data = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
    } catch [System.Management.Automation.ItemNotFoundException] {
        return $null
    } catch [System.IO.FileNotFoundException] {
        return $null
    } catch [System.IO.DirectoryNotFoundException] {
        return $null
    }
    $proc = Get-Process -Id ([int]$data.pid) -ErrorAction SilentlyContinue
    if (-not $proc) { return $null }
    try {
        $cmd = Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.Id)"
        if (-not $data.instance_id -or -not $data.process_identity -or
            $data.repo_dir -ne $RepoDir -or $data.config_path -ne $HubConfig.config -or
            $data.output_dir -ne $HubConfig.output -or
            $proc.Path -ne $data.executable -or
            $proc.StartTime.ToUniversalTime().ToFileTimeUtc().ToString() -ne [string]$data.process_identity -or
            $cmd.CommandLine -notmatch '(?i)(?:^|\s)-m\s+ai_memory_hub\s+watch(?:\s|$)') {
            throw '监听器身份未通过核验。保留进程，需检查旧版记录或配置。'
        }
    } catch {
        # The watcher may exit between process queries during a graceful stop.
        if (-not (Get-Process -Id ([int]$data.pid) -ErrorAction SilentlyContinue)) {
            return $null
        }
        throw
    }
    return $data
}

switch ($Action) {
    'install' {
        $ws = New-Object -ComObject WScript.Shell
        $sc = $ws.CreateShortcut($ShortcutPath)
        $sc.TargetPath = 'wscript.exe'
        $sc.Arguments = $LaunchArguments
        $sc.WorkingDirectory = $RepoDir
        $sc.Description = 'AI Memory Hub Community background watcher'
        $sc.Save()
        Write-Output '开机自启已安装。'
    }
    'start' {
        $existing = Get-VerifiedHubWatcher
        if ($existing) {
            Write-Output "后台监听已运行 (PID=$($existing.pid))。"
        } else {
            Start-Process 'wscript.exe' -ArgumentList $LaunchArguments -WorkingDirectory $RepoDir -WindowStyle Hidden
            $deadline = (Get-Date).AddSeconds(30)
            do {
                Start-Sleep -Milliseconds 500
                $current = Get-VerifiedHubWatcher
            } until ($current -or (Get-Date) -ge $deadline)
            if (-not $current) { throw '启动未确认，请检查本项目 watcher.log。' }
            Write-Output "后台监听已启动 (PID=$($current.pid))。"
        }
    }
    'stop' {
        $existing = Get-VerifiedHubWatcher
        if ($existing) {
            $requestPath = Join-Path $MetaDir 'watcher.stop.json'
            $temporaryPath = Join-Path $MetaDir ('stop-' + [guid]::NewGuid().ToString('N') + '.tmp')
            @{instance_id=$existing.instance_id} | ConvertTo-Json | Set-Content -LiteralPath $temporaryPath -Encoding UTF8
            Move-Item -LiteralPath $temporaryPath -Destination $requestPath -Force
            $deadline = (Get-Date).AddSeconds(60)
            do {
                Start-Sleep -Milliseconds 250
                $current = Get-VerifiedHubWatcher
                if ($current -and $current.instance_id -ne $existing.instance_id) {
                    throw '原实例已停止，但另一个实例已启动，保留新实例。'
                }
            } until (-not $current -or (Get-Date) -ge $deadline)
            if ($current) { throw '停机请求已发出，当前同步仍在运行。保留进程，请检查状态。' }
            Write-Output '后台监听已完成当前同步并停止。'
        } else {
            Write-Output '后台监听当前未运行。'
        }
    }
    'status' {
        $autostart = if (Test-Path -LiteralPath $ShortcutPath) { '已启用' } else { '未启用' }
        $current = Get-VerifiedHubWatcher
        $runText = if ($current) { "运行中 (PID=$($current.pid))" } else { '未运行' }
        Write-Output "开机自启 $autostart"
        Write-Output "监听进程 $runText"
    }
}
