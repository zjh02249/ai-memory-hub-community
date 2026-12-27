# AI Memory Hub Community

[简体中文](README.zh-CN.md) · [Releases](https://github.com/zjh02249/ai-memory-hub-community/releases) · [Privacy and security](SECURITY.md) · [MIT](LICENSE)

Keep the AI rules and notes you choose in a local, searchable archive. Open `INDEX.md` in a text editor, compare saved versions in `HISTORY.md`, and verify a snapshot before restoring it into a separate directory.

**Windows · Python 3.10+ · No required third-party runtime packages.** The program uses local files. No accounts, API keys, model calls, or cloud uploads are required. Windows launcher scripts are included in the source distribution.

> **Your archive is plaintext.** It can contain exact originals, older versions, project names, and absolute paths. Keep archives and snapshots outside repositories and shared folders. A sync client can upload files independently. Never attach real notes, configuration, logs, or snapshots to a public issue.

## Open the interactive dashboard

[Download Memory Atlas for Windows x64](https://github.com/zjh02249/ai-memory-hub-community/releases/latest/download/memory-atlas.exe) or [try the self-contained demo](https://github.com/zjh02249/ai-memory-hub-community/releases/latest/download/memory-atlas-demo.html). The Chinese-language dashboard opens an invented collection by default. Click a group to explore its notes, search with Ctrl+K, or compare two saved versions. The demo never opens your archive.

![Memory Atlas with fictional sample notes](docs/atlas.png)

To read your own archive, drag the folder containing `.ai-memory-hub` onto the executable. The Rust desktop service uses a short-lived local session and a Python 3.10+ reader. It needs Edge or Chrome. [Build, controls and privacy boundaries](dashboard/README.md).

The Windows executable is unsigned. Check the downloaded files against `SHA256SUMS.txt` with `Get-FileHash -Algorithm SHA256`. You can also build the viewer offline from the source.

## Try it without sharing any files

Download the wheel from the [latest release](https://github.com/zjh02249/ai-memory-hub-community/releases/latest). In PowerShell, open the folder containing the download and run the following commands. Use a separate virtual environment to avoid collisions with other installations.

~~~powershell
py -m venv .venv
$hub = ".\.venv\Scripts\ai-memory-hub.exe"
.\.venv\Scripts\python.exe -m pip install --no-index --no-deps .\ai_memory_hub_community-0.4.0-py3-none-any.whl
& $hub demo --json
~~~

Expected result

~~~json
{"entries": 1, "versions": 2, "objects": 2, "ok": true}
~~~

The demo writes two revisions of a fictional note, verifies them, then removes its temporary files. It does not load your configuration or scan your tools.

To install from source instead, create the virtual environment in the repository and run `.\.venv\Scripts\python.exe -m pip install .`. Building from source may download build tools. For a checkout-only session you can also set `$env:PYTHONPATH = (Resolve-Path .\src).Path` and use `py -m ai_memory_hub` instead of `& $hub`.

## Choose what to archive

1. Run `& $hub catalog` to see available templates. Listing them does not probe your computer. **All 27 templates start disabled.**
2. Run **one** of the initialization examples below. Use only sources you recognize and trust. Initialization creates a local configuration and leaves the source files untouched.
3. Run `& $hub sources --json`. Check the file count and status of each selected source before syncing.

Choose a specific tool file, for example, if you have a Codex global instructions file

~~~powershell
& $hub init --source codex-global-agents
~~~

Or choose an existing, dedicated folder containing Markdown or text notes. Replace the example with your own folder.

~~~powershell
& $hub init --folder "$HOME\ExampleNotes" --output "$HOME\AI-Memory-Archive"
~~~

Repeat `--source ID` within one command to combine sources. You may include one `--folder`. Existing configurations are never overwritten by `init`. Edit the local JSON to change the selection. For an independent profile, put `--config <absolute-path>` **before** the subcommand and use a separate archive.

~~~powershell
& $hub sources --json
# Continue only if the selection and counts match your intent.
& $hub sync
if ($LASTEXITCODE -ne 0) { throw 'Check the source status before continuing.' }
& $hub audit
& $hub coverage
~~~

`audit` checks the archive. `coverage` compares the configured sources with that archive. Missing sources are reported separately. Version history covers changes captured by a scan, so intermediate edits between scans may be absent.

## Where files live

| Location | What it contains |
| --- | --- |
| `~/.ai-memory-hub-community/config.json` | The sources you chose and your output settings |
| `~/AI-Memory-Archive` | Default archive, including saved originals, readable pages and history |
| `%LOCALAPPDATA%\AI-Memory-Hub-Community` | Default private state, local snapshots and separate restores |

Select an empty archive directory outside your source folders and all Git working trees. Starting `watch` is optional. It polls for changes until you press Ctrl+C. Automatic snapshots start disabled. The program never installs a startup shortcut on its own.

## Search, verify, and restore

~~~powershell
& $hub search "example" --limit 5
& $hub pending
$point = & $hub snapshot | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Snapshot failed.' }
& $hub verify-snapshot $point.path
if ($LASTEXITCODE -ne 0) { throw 'Verification failed.' }
& $hub restore-snapshot $point.path
~~~

The final command prints a new recovery directory. Check it with `& $hub --output "<recovery-directory>" audit`. Original tool files are never overwritten by the restore command. Only use snapshots you trust. A valid checksum does not prove who created a file.

Large batches of missing notes are retained for review. Investigate missing folders, permissions and offline disks before considering `confirm-missing`. A same-disk snapshot cannot protect you from disk failure.

## Documentation

- [中文日常操作](docs/OPERATIONS.md) and [快照与恢复](docs/PORTABLE.md) cover Windows startup, offline restore and review of missing files.
- [Scope and limitations](docs/PLAN.md) and [release checks](docs/ACCEPTANCE.md) are currently in Chinese. Some CLI diagnostics and generated indexes also use Chinese.
- [Contributing](CONTRIBUTING.md) explains the synthetic test suite and review boundaries.

Independent community software. Tool names identify compatible file layouts and do not imply endorsement. Released under the [MIT License](LICENSE).
