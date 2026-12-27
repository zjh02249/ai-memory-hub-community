# 明文快照与恢复

AI Memory Hub Community 0.4.0 使用标准 ZIP 保存完整归档。快照包含历史原文、来源路径、项目名和索引，持有文件的人可以读取其中内容。所有复制、共享和存储位置都应按包内完整资料的敏感程度选择。

快照功能不连接云服务。云盘客户端可能独立同步选定目录，其上传、下载和异机恢复结果需要单独验证。

## 创建并校验快照

先按[日常操作](OPERATIONS.md)配置来源、执行采集并通过 `audit`。在 PowerShell 中运行下列命令。

~~~powershell
$report = py -m ai_memory_hub snapshot | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '快照未完成' }

py -m ai_memory_hub verify-snapshot $report.path
if ($LASTEXITCODE -ne 0) { throw '快照未通过校验' }

py -m ai_memory_hub snapshot-list
~~~

`snapshot` 会新建完整包，或核验并复用内容相同的最新包。`snapshot --force` 要求另存完整包。每个成功生成的包有相邻的 `.sha256` 文件，半成品不会被计作完成包。哈希校验用于检测内容损坏，不能认证文件提供者的身份。

`snapshot-list` 逐包检查并展示保留建议。它不会删除历史快照。每个包都是独立全量包，建议定期查看占用空间，并在移除旧包前确认剩余恢复点可用。

## 位置与自动快照

默认的 `private` 模式将快照存入 `%LOCALAPPDATA%\AI-Memory-Hub-Community\portable\<归档标识>`。配置顶层的 `private_data_dir` 可指定另一处已存在、访问受限的固定磁盘专用目录，详见[日常操作](OPERATIONS.md)。

需要将完成的包保存在归档内时，在用户配置的 `watch` 对象中设置 `"portable_snapshot_location": "archive"`。手动和自动快照都会写入归档下的 `backups`，锁和运行索引仍在私有目录。归档模式会先在归档旁的临时私有目录生成并验证包，因此需要同盘父目录写权限。

用 `py -m ai_memory_hub status --json` 核对 `portable_dir` 和 `portable_control_dir`。前者是快照位置，后者是锁和索引位置。配置的位置不可用时会报告错误。

自动快照默认关闭。在用户配置的 `watch` 对象中设置 `"portable_snapshots": true` 后，重新启动监听。监听启动时会检查快照，随后按小时检查内容变化并生成或复用恢复点。失败会保留错误状态和原成功记录。

切换快照位置不会自动搬迁或删除已有包。需要迁移时成对复制 ZIP 和校验文件，比较两端哈希，再执行 `verify-snapshot` 和 `snapshot-list`。归档内符合程序保留格式的快照文件不会再次打进下一份包，不要用程序的备份命名格式保存其他资料。

## 隔离恢复

下面的占位路径需要替换为已核验包的完整路径。

~~~powershell
py -m ai_memory_hub verify-snapshot "<快照文件绝对路径>"
if ($LASTEXITCODE -ne 0) { throw '快照未通过校验' }

py -m ai_memory_hub restore-snapshot "<快照文件绝对路径>"
if ($LASTEXITCODE -ne 0) { throw '恢复未完成' }
~~~

成功后记录返回的新恢复目录，并继续只读核验。

~~~powershell
py -m ai_memory_hub --output "<返回的恢复目录>" audit
if ($LASTEXITCODE -ne 0) { throw '恢复副本校验失败' }
~~~

恢复写入私有数据目录下的唯一新目录。原归档和来源文件保留。先检查恢复结果及当前机器的来源配置，再决定是否将恢复副本用于后续采集。

单个历史版本可从 `HISTORY.md` 取得版本 ID，再执行 `py -m ai_memory_hub --output "<恢复目录>" restore-version "<版本 ID>"`。提取结果保存到独立的版本恢复目录。

配置丢失或损坏时，`restore-snapshot --offline` 允许使用内置保护范围。它不能证明旧来源在新机器上的位置正确。先核验包，再检查恢复目录，重新创建本机配置后才启用采集。

`verify-snapshot` 可离线核验 ZIP。也可从可信的源码版本取出 `src/ai_memory_hub/portable_verify.py`，用 `py -I -B portable_verify.py "<包路径>"` 独立检查。运行脚本前确认其来源。验证通过后可把包解压至空目录，打开 `INDEX.md` 浏览。包里没有保存过的历史字节无法补造。

## 处理来源批量缺失

先排除磁盘离线、工具升级、目录移动和权限故障。无法确认时保留待复查状态。

1. 用 `audit` 和 `coverage` 检查现状，创建并校验一个快照。
2. 执行 `py -m ai_memory_hub pending --details`，在本机核对批次、来源路径和数量。
3. 确认该批次的缺失是预期结果后，执行 `py -m ai_memory_hub confirm-missing "<完整批次 ID>"`。
4. 重新执行 `audit`，在 `HISTORY.md` 中检查相关记录。

确认缺失会将记录转入历史并保留原件。批次失效时重新预览，不沿用旧编号批准变化后的来源。

## 复制到其他位置

普通文件复制也会暴露完整包。程序提供可选的 `copy-snapshot` 入口，先预览策略，再显式执行。

策略 JSON 保存在本机私有目录中。`destination` 指定已存在的绝对目录，`sha256` 固定获准复制的包，`scope` 为 `personal` 或 `company`，`source_scopes` 覆盖包内全部来源且范围一致，`allow_full_plaintext` 必须为布尔真值。个人和工作资料混合且未明确归属时，应先整理来源范围。

~~~powershell
py -m ai_memory_hub copy-snapshot "<包路径>" --policy "<策略文件路径>"
py -m ai_memory_hub copy-snapshot "<包路径>" --policy "<策略文件路径>" --apply
~~~

只有第二条命令会复制，且不覆盖同名目标。复制成功只能证明目标文件通过本次本地核验。需要独立备份时，应从目标介质或云端重新取回，在新目录校验并演练恢复。

## 兼容与限制

`backup`、`verify-backup` 和 `restore` 保留为旧 DPAPI 格式的兼容命令，依赖原 Windows 账户环境。社区版的新明文快照使用本页的 `snapshot` 流程。

归档规模、可用磁盘空间、文件权限和包校验限制可能导致创建或恢复失败。保留有效恢复点并处理错误原因。不要通过删除唯一原件或绕过校验来完成恢复。
