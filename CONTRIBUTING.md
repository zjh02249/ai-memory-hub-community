# Contributing · 参与贡献

Start with a disposable folder. Invent two short notes, change one and remove the other. Include the expected behavior, the observed behavior and a regression test. Keep the archive, application settings and generated files outside the checkout. Read [SECURITY.md](SECURITY.md) before opening an issue.

请用临时文件夹和虚构笔记复现。说明预期行为、实际结果和验证方法，附上回归测试。归档、运行配置和生成文件应保存在 Git 工作树之外。提交前请阅读[隐私与安全说明](SECURITY.md)。

## Local checks

Use Python 3.10 or newer on Windows. Run the following from the repository root in PowerShell.

~~~powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
python -B -m ai_memory_hub demo --json
python -B -m unittest discover -s tests
python -B -m unittest discover -s dashboard/tests
cargo test --manifest-path dashboard/Cargo.toml --locked --offline
~~~

For the dashboard, see [the build and verification guide](dashboard/README.md). Only synthetic data belongs in examples and screenshots. Keep the public defaults opt-in, the source folders read-only, and restored files isolated from originals. Add a test before expanding what the reader can access.

看板的构建与验证见[看板说明](dashboard/README.md)。示例和截图只能使用虚构数据。新来源默认关闭，读取来源时不得修改原文，恢复目录与原文隔离。扩大读取范围前先补足测试。
