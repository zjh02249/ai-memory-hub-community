# Privacy and security · 隐私与安全

## Reporting a problem

If the repository's **Security** tab offers **Report a vulnerability**, use that private form. Otherwise open a minimal issue to arrange private contact. Keep exploit details and sensitive data out of public issues. Include the release number, operating system, expected result and a reproduction using invented text.

请优先使用仓库 Security 页里的私密漏洞报告入口。如果入口不可用，先通过不含敏感细节的 Issue 约定私下沟通方式。复现时请使用虚构数据，附上版本、操作系统和预期行为。

**Never attach real memories, configuration, diagnostics, paths, session URLs, screenshots of your archive, logs, snapshots or keys.**  
**请勿公开真实记忆、配置、诊断文件、个人路径、会话链接、真实看板截图、日志、快照和密钥。**

## What to protect

- The archive contains plaintext source copies and historical versions. Deleting a source does not erase earlier copies. Treat generated Markdown, object files, search results, and portable ZIPs as private.
- Use a dedicated local archive outside source trees and Git. Check which folders a cloud client or backup agent can access. Restrict Windows permissions as appropriate. A synced plaintext ZIP is readable by anyone with access to that copy.
- Review each source before enabling it. Secret detection and filename exclusions cannot identify every sensitive sentence. A Markdown file may itself contain a credential.
- Only open trusted archives. A checksum detects changes relative to the expected value. Someone who can replace both data and checksums can replace that baseline too.
- The dashboard serves the selected archive on this computer only. Read it in a trusted Windows session. Never share the launch URL or expose its port. Browser extensions, screen recorders and software running as you can observe content.
- If a credential is published accidentally, revoke or rotate it with its provider promptly. Removing a commit alone cannot recall copies.

## 自查清单

1. 启用来源前逐项检查目录和文件内容。排除规则不能识别所有敏感信息。
2. 原文、历史版本、搜索结果和便携 ZIP 都可能包含隐私。删除来源文件后，历史备份仍会保留。请核对云盘同步范围和本机账户权限。
3. 只打开可信归档。若原文和校验值一起被替换，校验成功也无法确认来源。
4. 看板只在本机读取指定目录。请勿转发启动链接、映射端口或在共享屏幕时打开私人记忆。浏览器扩展和同一账户下的程序可能接触内容。
5. 如有凭据意外公开，请优先在签发方撤销或轮换。删除一次提交无法收回他人的副本。
