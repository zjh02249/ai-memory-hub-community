# AI Memory Hub 社区版

[English](README.md) · [下载发行版](https://github.com/zjh02249/ai-memory-hub-community/releases/latest) · [隐私与安全](SECURITY.md) · [MIT 许可证](LICENSE)

把自己选中的 AI 工具记忆、全局指令和笔记保存在本地。打开 `INDEX.md` 可以浏览归档，`HISTORY.md` 可以查看已保存的版本。需要找回旧内容时，先校验快照，再恢复到独立目录。

适用于 **Windows 和 Python 3.10 及以上版本**。核心功能只需 Python 标准库。无需登录账号或提供 API 密钥，程序不会把笔记发送到模型、GitHub 或云盘。

> **归档和标准 ZIP 快照都是明文。** 其中可能包含原文、旧版本、项目名和本机绝对路径。请使用个人专用目录。云盘软件可能单独上传它监控的文件。请勿把真实配置、日志、记忆或快照放进 Git 仓库或公开工单。

## 打开记忆星图

[下载 Windows x64 看板](https://github.com/zjh02249/ai-memory-hub-community/releases/latest/download/memory-atlas.exe) · [下载可直接打开的离线演示](https://github.com/zjh02249/ai-memory-hub-community/releases/latest/download/memory-atlas-demo.html) · [构建与使用说明](dashboard/README.md)

双击程序先看虚构样例。点亮点打开记忆，按来源或项目筛选，按 Ctrl+K 搜索正文，选择历史版本后可以逐行对比。点击眼睛图标可临时遮住内容。

![记忆星图中的虚构演示数据](docs/atlas.png)

查看自己的数据时，把包含 `.ai-memory-hub` 的归档根目录拖到 `memory-atlas.exe` 上。Rust 看板只在本机启动临时服务，用 Python 读取并核验归档，界面需要 Edge 或 Chrome。Windows 程序尚未签名，可用 `Get-FileHash -Algorithm SHA256` 对照发行页的 `SHA256SUMS.txt`，也可以从源码离线构建。

## 先用虚构数据试一下

从[最新发行版](https://github.com/zjh02249/ai-memory-hub-community/releases/latest)下载 `.whl` 文件。在下载目录打开 PowerShell，执行以下命令。独立虚拟环境可以避免影响已有安装。

~~~powershell
py -m venv .venv
$hub = ".\.venv\Scripts\ai-memory-hub.exe"
.\.venv\Scripts\python.exe -m pip install --no-index --no-deps .\ai_memory_hub_community-0.4.0-py3-none-any.whl
& $hub demo --json
~~~

正常结果如下。

~~~json
{"entries": 1, "versions": 2, "objects": 2, "ok": true}
~~~

演示写入同一条虚构笔记的两个版本，校验成功后清理临时目录。它不读取个人配置，也不扫描真实工具目录。

如果下载的是源码，在仓库根目录创建虚拟环境，使用 `.\.venv\Scripts\python.exe -m pip install .` 安装。构建时可能下载工具。只想运行源码，也可设置 `$env:PYTHONPATH = (Resolve-Path .\src).Path`，将以下命令中的 `& $hub` 换成 `py -m ai_memory_hub`。

## 第一次归档

1. 运行 `& $hub catalog` 查看 27 个可选来源。列表来自随包模板，默认全部关闭，列出时不会扫描本机。
2. 从下面两种方式中选择一种初始化。请按实际需要替换示例。`init` 只创建配置，不采集文件。
3. 运行 `& $hub sources --json` 核对来源和文件数，再决定是否执行同步。

例如，只归档已经存在的 Codex 全局指令文件。

~~~powershell
& $hub init --source codex-global-agents
~~~

也可以指定一个已有的 Markdown 和 TXT 笔记目录。请把示例路径改成自己的专用文件夹。

~~~powershell
& $hub init --folder "$HOME\ExampleNotes" --output "$HOME\AI-Memory-Archive"
~~~

同一条命令可多次使用 `--source ID`，也可以同时指定一个 `--folder`。`init` 不会覆盖现有配置。后续可直接在本机编辑 JSON。需要独立配置时，在子命令前加 `--config <配置文件绝对路径>` 并使用单独的归档目录。

~~~powershell
& $hub sources --json
# 仅在来源范围和文件数量符合预期时继续
& $hub sync
if ($LASTEXITCODE -ne 0) { throw '请先检查来源状态' }
& $hub audit
& $hub coverage
~~~

`audit` 检查归档内部是否完整，`coverage` 将配置中的来源与归档对照。两次扫描之间被覆盖的内容可能无法找回。

## 文件放在哪里

| 默认位置 | 用途 |
| --- | --- |
| `~/.ai-memory-hub-community/config.json` | 本机来源选择与输出配置 |
| `~/AI-Memory-Archive` | 原文、阅读页、历史版本和检索数据 |
| `%LOCALAPPDATA%\AI-Memory-Hub-Community` | 私有状态、本机快照和隔离恢复目录 |

初次配置请选择空目录，避开采集来源和所有 Git 工作树。`watch` 可在前台轮询，按 Ctrl+C 停止。自动快照默认关闭。开机启动需要单独安装，相关脚本随源码提供。

## 找回旧版本

~~~powershell
& $hub search "示例" --limit 5
& $hub pending
$point = & $hub snapshot | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '生成快照失败' }
& $hub verify-snapshot $point.path
if ($LASTEXITCODE -ne 0) { throw '校验失败' }
& $hub restore-snapshot $point.path
~~~

最后一条命令会显示新建的恢复目录。用 `& $hub --output "<返回的恢复目录>" audit` 复核。恢复不会覆盖工具原文件。只使用来源可信的快照，校验值不能证明文件由谁提供。

来源批量消失时会保留待复查记录。先排查目录变化、磁盘离线和权限问题，再考虑确认缺失。存在同一块磁盘上的快照无法防范硬盘损坏。

## 更多说明

- [日常操作和后台监听](docs/OPERATIONS.md)
- [明文快照、离线恢复和缺失复核](docs/PORTABLE.md)
- [功能边界](docs/PLAN.md) · [测试与发布检查](docs/ACCEPTANCE.md)
- [参与贡献](CONTRIBUTING.md) · [隐私与安全](SECURITY.md)

本项目独立维护，工具名称只用于说明兼容的文件布局。源码按 [MIT 许可证](LICENSE) 提供。
