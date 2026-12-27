# 日常操作

本文适用于 AI Memory Hub Community 0.4.0。运行环境为 Windows 和 Python 3.10 或更新版本。先按 [README](../README.md) 安装程序，以下命令在 PowerShell 中执行。安装到所选 Python 环境后，也可以把 `py -m ai_memory_hub` 换成 `ai-memory-hub`。

## 首次配置

先查看可选来源，再选择本机实际存在且希望归档的来源。随包模板的来源全部关闭，目录布局可能随工具版本变化。`catalog` 列出候选来源，`sources` 检查当前配置的来源。

~~~powershell
py -m ai_memory_hub catalog
py -m ai_memory_hub init --source codex-global-agents --output "$env:USERPROFILE\AI-Memory-Archive"
py -m ai_memory_hub sources --json
~~~

将示例中的来源 ID 替换成自己选定的项目。同一条 `init` 命令可重复使用 `--source` 选择多个来源。已有的 Markdown 或 TXT 文件夹可通过 `init --folder "<文件夹绝对路径>"` 选择，也可与 `--source` 并用。`init-local-config` 保留为 `init` 的别名。未选择来源时不允许采集。

用户配置位于 `~/.ai-memory-hub-community/config.json`。默认归档目录为用户目录下的 `AI-Memory-Archive`。配置中的 `sources` 决定采集范围，`output_dir` 决定归档位置。初始化不会覆盖已有配置，也会拒绝把用户配置写进 Git 工作树。

指定另一份配置或临时覆盖归档目录时，将全局选项放在子命令之前。

~~~powershell
py -m ai_memory_hub --config "<配置文件绝对路径>" sources --json
py -m ai_memory_hub --output "<归档目录绝对路径>" audit
~~~

来源应是有限的工具目录或选定的项目目录。归档、备份目录和整个用户目录不适合作为来源。工具未找到、来源为空和访问失败是不同状态，应分别核实。希望先体验功能时，可以使用 `py -m ai_memory_hub demo`。

## 单次采集与检查

~~~powershell
py -m ai_memory_hub sync
if ($LASTEXITCODE -ne 0) { throw '采集未完成，请检查来源状态' }
py -m ai_memory_hub audit
if ($LASTEXITCODE -ne 0) { throw '归档校验失败，请保留现场' }
py -m ai_memory_hub status --json
~~~

打开归档目录中的 `INDEX.md` 浏览内容。`HISTORY.md` 提供历史版本入口，`HEALTH.md` 展示来源状态。来源原文、历史版本、标题和路径都可能包含私人信息。

| 命令 | 行为 |
| --- | --- |
| `sources --json` | 发现配置中的来源并报告文件数和状态 |
| `sync` | 增量采集并写入归档 |
| `audit` | 只读核验归档原件、历史、清单、导出和导航 |
| `coverage` | 对比当前来源范围与归档，报告差异和待复查项 |
| `check` | 重新采集、校验并修复可恢复副本，会写入归档 |
| `status --json` | 查看配置、监听进程、快照位置和最近运行结果 |
| `pending` | 查看批量缺失来源的待复查批次 |
| `risks` | 统计启发式识别的敏感内容，不保证发现所有私人资料 |

需要搜索归档时，可使用 `py -m ai_memory_hub search "关键词" --limit 10`。搜索结果也可能包含私人标题和路径。

来源批量消失时，先排查工具升级、目录移动、磁盘离线和权限变化。程序会保留待复查记录，确认流程见[快照与恢复](PORTABLE.md)。

## 后台运行

先完成一次采集与校验。前台监听可使用 `py -m ai_memory_hub watch`，按 Ctrl+C 停止。

Windows 管理脚本需要完整的源码目录。在该目录的 PowerShell 中执行下列命令。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\manage-autostart.ps1 -Action start
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\manage-autostart.ps1 -Action status
~~~

将 `-Action` 改成 `stop` 可停止监听。确认当前配置和目录正常后，使用 `install` 安装当前用户登录启动项，使用 `uninstall` 移除。社区版使用独立的 `AI-Memory-Hub-Community-Watcher.lnk` 快捷方式。

启动项引用安装时的源码位置。移动或升级源码前先停止监听，之后从新位置重新核对并安装启动项。身份检查失败时，先核对实际运行目录和配置。

监听、补扫和完整校验采用各自的时间安排。两次扫描之间已被覆盖的内容无法补回。自动明文快照默认关闭，启用方法见[快照与恢复](PORTABLE.md)。

## 存储、错误与升级

归档中的 `.ai-memory-hub/objects` 保存原始字节，清单与镜像保存来源、版本和阅读副本的映射。`exports/memories.jsonl` 是当前内容的导出。历史会占用额外磁盘空间。

私有运行数据与恢复副本默认位于 `%LOCALAPPDATA%\AI-Memory-Hub-Community`。自定义 `private_data_dir` 时，使用已存在的固定磁盘专用目录，并限制为当前账户和 SYSTEM 访问。该目录应位于来源、归档和云盘同步范围之外。

配置或存储不可用时，保留错误状态并核对路径和权限。`audit` 检查失败时，先保存现场，再决定是否使用会写入归档的 `check`。恢复始终先在新目录验证，避免直接覆盖唯一有效副本。

升级前停止监听，创建并校验快照，记录程序版本与本机配置。升级后检查来源、归档和监听状态。回退旧版本前，先在隔离副本确认兼容性。公开反馈只提交虚构样例和经过检查的错误摘要，不要附带完整归档、用户配置或运行日志。
