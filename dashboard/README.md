# 记忆星图 · Memory Atlas

A local, read-only Windows viewer for an AI Memory Hub v2 archive. The interface is in Simplified Chinese. Double-click `memory-atlas.exe` for a fictional exhibit. Drop a trusted archive folder onto the executable to read it. Nothing is selected by default.

[下载 Windows 版](https://github.com/zjh02249/ai-memory-hub-community/releases/latest) · [从零创建归档](../README.zh-CN.md) · [隐私说明](../SECURITY.md)

![演示数据星图，不含真实记忆](../docs/atlas.png)

## 直接体验

1. 在 Windows x64 上解压源码后打开 `dashboard/web/index.html`，或双击发布页中的 `memory-atlas.exe`，可以体验虚构样例。演示不读取本机配置，不需要 Python。
2. 阅读真实归档时，在系统上安装 Python 3.10 或更高版本。把**包含** `.ai-memory-hub` 的归档根目录拖到程序上。也可从 PowerShell 传入完整路径。只选择你信任的归档。
3. 点击来源或星图分组查看列表，点击单个亮点打开原文。按项目和按来源是两种归属关系。星图没有推测笔记之间的语义关联。
4. 在右上角选择历史版本，再切换到「对比」，查看所选版本与当前原文的逐行差异。「本次收藏」只在当前页面生效。

~~~powershell
$archive = Join-Path $HOME 'AI-Memory-Archive'
$python = (Get-Command python.exe).Source
.\memory-atlas.exe --archive $archive --python $python
~~~

`--python` 可省略，此时程序从系统搜索路径选择 Python。需要 Edge 或 Chrome。双击启动失败时可直接用浏览器打开源码里的演示页，真实归档需要运行本机程序。

| 操作 | 快捷键或入口 |
| --- | --- |
| 搜索标题、标签、摘要及当前正文 | Ctrl+K |
| 读取最新归档 | Ctrl+R 或刷新按钮 |
| 暂时遮挡内容 | Ctrl+Shift+H 或眼睛按钮 |
| 关闭阅读器、退出筛选 | Esc |
| 查看指南 | ? |
| 平移、缩放、回到初始视图 | 拖动、滚轮、缩放栏的复位按钮 |
| 结束本次服务 | 右下角「断开」 |

## 读取范围

- 当前条目和关联历史从经过校验的 v2 清单载入。已删除且没有当前条目的记录不出现在列表中，历史版本总数仍以完整清单为准。
- 原文仅按清单记录的内容摘要读取，版本归属也会核验。不会根据笔记里的路径、链接或图片地址访问其他文件或网络。阅读模式仅解析简单排版，原文模式保留文本。对比会限制长文本的计算量。
- 全文检索按字面匹配当前原文。单篇上限 8 MiB，清单上限 32 MiB，单次查询最多检查 128 MiB 的对象。未能检索的记录会显示跳过数量。遇到归档写入中或清单不一致，请等待同步结束后刷新。
- 看板不启动同步，不修改归档，不发送记忆，也不会自动恢复文件。使用「断开」立即结束会话，意外关窗后最后一次心跳超过四分钟会自动退出。遮屏只用于临时挡住内容，不提供身份验证或加密。
- 本机程序只监听随机 IPv4 回环端口。静态资源嵌入程序，数据请求同时校验主机、来源和会话标记。请勿分享启动链接、将端口映射到外网或使用不可信浏览器扩展。浏览器可能维护自己的历史、缓存和诊断记录。
- `--headless` 用于自动化测试，会把本机启动链接写到标准输出。链接中包含临时会话标记，请勿保存在日志或工单中。

## Build and verify

Rust 2024 drives the desktop executable, loopback transport, request validation and reader lifecycle. It has no third-party crates. The embedded Python reader uses the standard library for the existing JSON format, object verification and character decoding. Browser assets are local HTML, CSS and JavaScript. There is no front-end package installation.

From the repository root, use Rust 1.85+ with the Windows MSVC toolchain, the Windows SDK, Python 3.10+, and PowerShell. The build script can also use a compatible legacy SDK with the Rust linker.

~~~powershell
.\dashboard\build.ps1
$env:PYTHONPATH = (Resolve-Path .\src).Path
$env:MEMORY_ATLAS_EXE = (Resolve-Path .\dashboard\target\release\memory-atlas.exe).Path
python -B -m unittest discover -s dashboard/tests -v
cargo fmt --manifest-path dashboard/Cargo.toml -- --check
cargo clippy --manifest-path dashboard/Cargo.toml --all-targets --locked --offline -- -D warnings
~~~

The executable tests launch only temporary loopback sessions with invented notes. They check access control, history, search, refresh failure and byte-for-byte preservation. Without `MEMORY_ATLAS_EXE` the executable tests are skipped. The standalone HTML demo operates without a server and cannot open a local archive.
