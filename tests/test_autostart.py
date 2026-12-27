import os
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


HARNESS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$global:ProcessReads = 0
$global:Scenario = $env:AMH_TEST_SCENARIO
$global:FakeStart = [datetime]'2025-01-01T00:00:00Z'
$global:FakeRepo = Split-Path -Parent (Split-Path -Parent $env:AMH_TEST_SCRIPT)
$global:FakeOutput = Join-Path $global:FakeRepo 'archive'
$global:FakeConfig = Join-Path $global:FakeRepo 'settings.json'
$global:FakePid = Join-Path $global:FakeOutput '.ai-memory-hub\watcher.pid'
$global:FakePythonw = Join-Path $global:FakeRepo 'Python 示例\pythonw.exe'
$global:Launched = $false
$global:Saved = $false
$global:Stopped = $false
$global:PythonReads = 0
function python {
    param([Parameter(ValueFromRemainingArguments=$true)]$Arguments,
          [Parameter(ValueFromPipeline=$true)]$InputText)
    $global:PythonReads += 1
    if ($env:AMH_TEST_ACTION -eq 'uninstall') { throw 'Uninstall must not load user settings' }
    $global:LASTEXITCODE = 0
    $state = switch ($global:Scenario) {
        'missing-config' { 'missing' }
        'disabled' { 'unselected' }
        'invalid-config' { 'invalid-config' }
        'invalid-path' { 'invalid-path' }
        'permission' { 'permission' }
        'io-error' { 'io-error' }
        default { 'ready' }
    }
    @{output=$global:FakeOutput;config=$global:FakeConfig;
      state=$state;
      exists=($global:Scenario -ne 'missing-config');ready=($global:Scenario -notin @('missing-config','disabled'));
      pythonw=$global:FakePythonw} | ConvertTo-Json -Compress
}
function Test-Path {
    param($LiteralPath,$PathType)
    if ($LiteralPath -eq $global:FakePythonw) { return $global:Scenario -ne 'missing-pythonw' }
    if ([IO.Path]::GetFileName($LiteralPath) -eq 'AI-Memory-Hub-Community-Watcher.lnk') {
        return $global:Scenario -eq 'installed'
    }
    return $LiteralPath -eq $global:FakePid
}
function Get-Content {
    param($LiteralPath,[switch]$Raw)
    if ($LiteralPath -ne $global:FakePid) { throw 'Unexpected file access' }
    if ($global:Scenario -eq 'pid-disappeared') {
        throw [System.Management.Automation.ItemNotFoundException]::new('gone')
    }
    if ($global:Scenario -eq 'pid-denied') { throw [UnauthorizedAccessException]::new('denied') }
    $identity = $global:FakeStart.ToUniversalTime().ToFileTimeUtc().ToString()
    $repo = if ($global:Scenario -eq 'wrong-repo') { 'wrong' } else { $global:FakeRepo }
    @{
        pid=12345;instance_id='example';process_identity=$identity
        repo_dir=$repo;config_path=$global:FakeConfig;output_dir=$global:FakeOutput
        executable='C:\example\pythonw.exe'
    } | ConvertTo-Json -Compress
}
function Get-Process {
    param($Id,$ErrorAction)
    $global:ProcessReads += 1
    if ($global:Stopped -or ($global:Scenario -eq 'start-new' -and -not $global:Launched)) { return $null }
    if ($global:Scenario -eq 'already-exited' -or
        ($global:ProcessReads -gt 1 -and $global:Scenario -in @('cim-empty-exited','cim-error-exited','property-error-exited'))) {
        return $null
    }
    if ($global:Scenario -eq 'property-error-exited') {
        $obj = [pscustomobject]@{Id=12345;Path='C:\example\pythonw.exe'}
        $obj | Add-Member -MemberType ScriptProperty -Name StartTime -Value {throw 'exited'}
        return $obj
    }
    return [pscustomobject]@{Id=12345;Path='C:\example\pythonw.exe';StartTime=$global:FakeStart}
}
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($global:Scenario -in @('cim-error-exited','cim-error-live')) { throw 'query failed' }
    if ($global:Scenario -eq 'cim-empty-exited') { return $null }
    $command = if ($global:Scenario -eq 'wrong-command') { 'other' } else { 'pythonw.exe -m ai_memory_hub watch --quiet' }
    return [pscustomobject]@{CommandLine=$command}
}
function Start-Process {
    param($FilePath,$ArgumentList,$WorkingDirectory,$WindowStyle)
    if ($env:AMH_TEST_ACTION -ne 'start' -or $global:Scenario -ne 'start-new') { throw 'Unexpected process launch' }
    $expect = '"' + (Join-Path $global:FakeRepo 'scripts\start-watch-hidden.vbs') + '" "' + $global:FakePythonw + '"'
    if ($FilePath -ne 'wscript.exe' -or $ArgumentList -cne $expect -or $WorkingDirectory -ne $global:FakeRepo -or $WindowStyle -ne 'Hidden') { throw 'Unexpected launch arguments' }
    $global:Launched = $true
}
function Stop-Process { throw 'Unexpected process termination' }
function Remove-Item {
    param($LiteralPath)
    if ($env:AMH_TEST_ACTION -ne 'uninstall' -or [IO.Path]::GetFileName($LiteralPath) -ne 'AI-Memory-Hub-Community-Watcher.lnk') { throw 'Unexpected delete' }
    Write-Output 'TEST_REMOVED_COMMUNITY_SHORTCUT'
}
function New-Object {
    param($ComObject)
    if ($ComObject -ne 'WScript.Shell' -or $env:AMH_TEST_ACTION -ne 'install') { throw 'Unexpected COM access' }
    $shell = [pscustomobject]@{}
    $shell | Add-Member -MemberType ScriptMethod -Name CreateShortcut -Value {
        param($path)
        if ([IO.Path]::GetFileName($path) -ne 'AI-Memory-Hub-Community-Watcher.lnk') { throw 'Incorrect startup name' }
        $shortcut = [pscustomobject]@{TargetPath='';Arguments='';WorkingDirectory='';Description=''}
        $shortcut | Add-Member -MemberType ScriptMethod -Name Save -Value {
            $expect = '"' + (Join-Path $global:FakeRepo 'scripts\start-watch-hidden.vbs') + '" "' + $global:FakePythonw + '"'
            if ($this.TargetPath -ne 'wscript.exe' -or $this.Arguments -cne $expect -or $this.WorkingDirectory -ne $global:FakeRepo) { throw 'Incorrect shortcut arguments' }
            $global:Saved = $true
        }
        return $shortcut
    }
    return $shell
}
function Start-Sleep { param($Milliseconds) }
function Set-Content {
    param($LiteralPath,$Encoding,[Parameter(ValueFromPipeline=$true)]$Value)
    process {
        if ($env:AMH_TEST_ACTION -ne 'stop' -or (Split-Path -Parent $LiteralPath) -ne (Split-Path -Parent $global:FakePid) -or ($Value | ConvertFrom-Json).instance_id -ne 'example') { throw 'Unexpected stop write' }
    }
}
function Move-Item {
    param($LiteralPath,$Destination,[switch]$Force)
    if ($env:AMH_TEST_ACTION -ne 'stop' -or $Destination -ne (Join-Path (Split-Path -Parent $global:FakePid) 'watcher.stop.json')) { throw 'Unexpected stop request' }
    $global:Stopped = $true
}
$parseErrors = $null
$tokens = $null
[void][Management.Automation.Language.Parser]::ParseFile($env:AMH_TEST_SCRIPT,[ref]$tokens,[ref]$parseErrors)
if ($parseErrors.Count) { throw 'PowerShell syntax error' }
try {
    & $env:AMH_TEST_SCRIPT -Action $env:AMH_TEST_ACTION
    if ($global:Saved) { Write-Output 'TEST_SAVED_COMMUNITY_SHORTCUT' }
    if ($global:Launched) { Write-Output 'TEST_STARTED_PINNED_PYTHON' }
    if ($global:Stopped) { Write-Output 'TEST_STOPPED_VERIFIED_INSTANCE' }
} catch {
    Write-Output ('TEST_ERROR ' + $_.Exception.GetType().Name + ' ' + $_.Exception.Message)
    exit 1
}
"""


class PreflightClassificationTests(unittest.TestCase):
    def preflight(self, scenario):
        source = Path(__file__).resolve().parents[1] / "scripts/manage-autostart.ps1"
        text = source.read_text(encoding="utf-8-sig")
        code = text.split("$ConfigText = @'", 1)[1].split("'@ |", 1)[0]
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config_file = root / ".ai-memory-hub-community/config.json"
            if scenario != "missing":
                config_file.parent.mkdir()
                config_file.write_bytes(b"{}")
            config = types.SimpleNamespace(
                output_dir=root / "archive",
                sources=[] if scenario == "unselected" else [
                    types.SimpleNamespace(enabled=True, adapter="directory")
                ],
            )
            module = types.ModuleType("ai_memory_hub.config")
            storage = types.ModuleType("ai_memory_hub.storage")

            def load_config(_path):
                if scenario == "permission":
                    raise PermissionError("private fixture path")
                if scenario == "io-error":
                    raise OSError("private fixture path")
                if scenario == "invalid-config":
                    raise json.JSONDecodeError("private fixture content", "bad", 0)
                return config

            def validate_config(_config):
                if scenario == "invalid-path":
                    raise ValueError("private fixture path")

            module.load_config = load_config
            module.require_sources = lambda cfg: None
            storage.validate_config = validate_config
            stream = io.StringIO()
            with patch.dict(sys.modules, {
                "ai_memory_hub.config": module,
                "ai_memory_hub.storage": storage,
            }), patch("pathlib.Path.home", return_value=root), contextlib.redirect_stdout(stream):
                exec(compile(code, "<isolated-preflight>", "exec"), {})
            result = json.loads(stream.getvalue())
            self.assertNotIn("private fixture", stream.getvalue())
            self.assertFalse((root / "archive").exists())
            return result

    def test_preflight_classifies_errors_without_private_exception_details(self):
        for state in ("missing", "unselected", "ready", "invalid-config",
                      "invalid-path", "permission", "io-error"):
            with self.subTest(state=state):
                result = self.preflight(state)
                self.assertEqual(state, result["state"])
                self.assertEqual(state == "ready", result["ready"])


@unittest.skipUnless(os.name == "nt", "Windows PowerShell management script")
class AutostartTests(unittest.TestCase):
    def status(self, scenario, action="status"):
        source = Path(__file__).resolve().parents[1] / "scripts/manage-autostart.ps1"
        self.assertTrue(source.read_bytes().startswith(b"\xef\xbb\xbf"))
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "社区 示例"
            root.mkdir()
            script = root / "scripts/manage-autostart.ps1"
            script.parent.mkdir()
            script.write_bytes(source.read_bytes())
            harness = root / "harness.ps1"
            harness.write_text(HARNESS, encoding="utf-8-sig")
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(harness),
                ],
                env=dict(
                    os.environ, AMH_TEST_SCRIPT=str(script), AMH_TEST_SCENARIO=scenario,
                    AMH_TEST_ACTION=action,
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return result

    def test_valid_identity_is_running(self):
        result = self.status("normal")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("PID=12345", result.stdout)

    def test_initially_missing_process_is_stopped(self):
        result = self.status("already-exited")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("未运行", result.stdout)

    def test_exit_during_identity_queries_is_stopped(self):
        for scenario in (
            "cim-empty-exited",
            "cim-error-exited",
            "property-error-exited",
        ):
            with self.subTest(scenario=scenario):
                result = self.status(scenario)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertIn("未运行", result.stdout)

    def test_live_mismatch_or_query_failure_is_rejected(self):
        for scenario in ("wrong-repo", "wrong-command", "cim-error-live"):
            with self.subTest(scenario=scenario):
                result = self.status(scenario)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertIn("TEST_ERROR", result.stdout)

    def test_pid_disappearing_during_read_is_stopped(self):
        result = self.status("pid-disappeared")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("未运行", result.stdout)

    def test_pid_access_denied_is_rejected(self):
        result = self.status("pid-denied")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)

    def test_start_and_install_require_selected_sources(self):
        for action in ("install", "start"):
            for scenario in ("missing-config", "disabled", "invalid-config", "missing-pythonw"):
                with self.subTest(action=action, scenario=scenario):
                    result = self.status(scenario, action)
                    self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                    self.assertNotIn("TEST_SAVED", result.stdout)
                    self.assertNotIn("TEST_STARTED", result.stdout)

    def test_invalid_existing_configuration_is_blocked_with_specific_guidance(self):
        cases = {
            "invalid-config": "格式或字段无效",
            "invalid-path": "目录配置不安全",
            "permission": "访问权限",
            "io-error": "文件及磁盘状态",
        }
        for scenario, message in cases.items():
            for action in ("status", "stop", "install", "start"):
                with self.subTest(scenario=scenario, action=action):
                    result = self.status(scenario, action)
                    self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                    self.assertIn(message, result.stdout)
                    self.assertNotIn(" init", result.stdout)
                    self.assertNotIn("TEST_STARTED", result.stdout)
                    self.assertNotIn("TEST_STOPPED", result.stdout)

    def test_status_without_configuration_is_read_only(self):
        result = self.status("missing-config")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("尚未创建", result.stdout)

    def test_install_uses_community_name_and_quoted_python(self):
        result = self.status("normal", "install")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("TEST_SAVED_COMMUNITY_SHORTCUT", result.stdout)

    def test_start_uses_quoted_python_and_checks_identity(self):
        result = self.status("start-new", "start")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("TEST_STARTED_PINNED_PYTHON", result.stdout)
        self.assertIn("PID=12345", result.stdout)

    def test_stop_requests_only_verified_instance(self):
        result = self.status("normal", "stop")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("TEST_STOPPED_VERIFIED_INSTANCE", result.stdout)

    def test_uninstall_does_not_require_configuration_or_python(self):
        result = self.status("installed", "uninstall")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("TEST_REMOVED_COMMUNITY_SHORTCUT", result.stdout)

    def test_vbs_rejects_missing_or_invalid_interpreter_without_launching(self):
        source = Path(__file__).resolve().parents[1] / "scripts/start-watch-hidden.vbs"
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "社区 示例"
            root.mkdir()
            script = root / source.name
            script.write_bytes(source.read_bytes())
            for args in ([], [str(root / "absent" / "pythonw.exe")], ['bad"path']):
                with self.subTest(args=args):
                    result = subprocess.run(
                        ["cscript.exe", "//B", "//Nologo", str(script), *args],
                        capture_output=True, timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    self.assertEqual(2, result.returncode, result.stdout + result.stderr)

    def test_sync_command_returns_python_failure_code(self):
        source = Path(__file__).resolve().parents[1] / "scripts/sync-now.cmd"
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "社区 示例"
            root.mkdir()
            script = root / "scripts" / source.name
            script.parent.mkdir()
            script.write_bytes(source.read_bytes())
            (root / "python.cmd").write_bytes(b"@echo off\r\nexit /b 23\r\n")
            # The fallback also stays within synthetic source if command lookup
            # selects an installed Python ahead of the local command fixture.
            package = root / "src/ai_memory_hub"
            package.mkdir(parents=True)
            (package / "__init__.py").write_bytes(b"")
            (package / "__main__.py").write_bytes(b"raise SystemExit(23)\n")
            result = subprocess.run(
                ["cmd.exe", "/D", "/C", str(script)], cwd=root,
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                capture_output=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.assertEqual(23, result.returncode, result.stdout + result.stderr)

    def test_vbs_rechecks_source_selection_before_background_launch(self):
        interpreter = Path(sys.executable).with_name("pythonw.exe")
        if not interpreter.is_file():
            self.skipTest("pythonw is absent from this test interpreter")
        source = Path(__file__).resolve().parents[1] / "scripts/start-watch-hidden.vbs"
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "社区 示例"
            script = root / "scripts" / source.name
            script.parent.mkdir(parents=True)
            script.write_bytes(source.read_bytes())
            package = root / "src/ai_memory_hub"
            package.mkdir(parents=True)
            (package / "__init__.py").write_bytes(b"")
            (package / "config.py").write_bytes(
                b"def load_config(): return None\n"
                b"def require_sources(config): raise SystemExit(27)\n"
            )
            # Any mistaken background launch only reaches this synthetic module.
            (package / "__main__.py").write_bytes(b"raise SystemExit(29)\n")
            result = subprocess.run(
                ["cscript.exe", "//B", "//Nologo", str(script), str(interpreter)],
                capture_output=True, timeout=10,
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.assertEqual(27, result.returncode, result.stdout + result.stderr)
