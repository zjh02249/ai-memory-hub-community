Option Explicit
Dim fso, shell, scriptDir, repoDir, srcDir, env, pythonw, python, check, result, cmd
If WScript.Arguments.Count <> 1 Then WScript.Quit 2
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoDir = fso.GetParentFolderName(scriptDir)
srcDir = repoDir & "\src"

Set env = shell.Environment("Process")
env("PYTHONPATH") = srcDir
env("PYTHONIOENCODING") = "utf-8"
pythonw = WScript.Arguments(0)
If InStr(pythonw, """") > 0 Then WScript.Quit 2
If Not fso.FileExists(pythonw) Then WScript.Quit 2
If LCase(fso.GetFileName(pythonw)) <> "pythonw.exe" Then WScript.Quit 2
If fso.GetAbsolutePathName(pythonw) <> pythonw Then WScript.Quit 2
python = fso.BuildPath(fso.GetParentFolderName(pythonw), "python.exe")
If Not fso.FileExists(python) Then WScript.Quit 2

shell.CurrentDirectory = repoDir
check = """" & python & """ -B -c ""from ai_memory_hub.config import load_config, require_sources; require_sources(load_config())"""
result = shell.Run(check, 0, True)
If result <> 0 Then WScript.Quit result
cmd = """" & pythonw & """ -B -m ai_memory_hub watch --quiet"
shell.Run cmd, 0, False
