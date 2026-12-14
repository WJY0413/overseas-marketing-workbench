# Workbench 6.0 · 2026-12-14

## 群发工作台

- 先选名单，再预览、检查并安排发送。单封正文和附件只读，仍可选择、排除和删除整条记录。模板、签名、发件人和排期保留独立入口。
- 准备区的勾选与签名预览分离，避免重复请求。合并 CRM 翻页筛选、发件时段解析和联系人同步的重复逻辑，移除不再使用的样式。
- 桌面版重开后保留准备区。中断投递仍需核验，不会因为升级而自动重试结果未知的邮件。

## 桌面与更新

- Windows x64 与两种 Mac 芯片分别打包，复用系统 WebView，自带解释器。Linux / dot 提供独立本地服务包。
- 「工作台 → 检查更新」按需访问 GitHub Releases。确认下载后校验 SHA-256，下次打开时先备份再加载兼容的 6.x 核心。启动失败后下次打开会回到此前确认的程序版本，数据库不会自动回滚。
- 新装默认演练，5.x 数据不会自动迁入。请先阅读 [首次启动与升级](FIRST_START.md)。升级前暂停旧任务并保留完整备份，避免两套程序同时投递。
- 当前桌面包未完成 Windows 和 macOS 真机验收，未签名或公证，可能被系统拦截。联网升级依赖发布仓库中存在更高的兼容版本。运行库和启动器更新需要完整包。

## 历史版本 5.05

Released 2026-10-14.

LinkedIn library selection is now available in Settings. Use the native library or select an existing compatible SQLite library by absolute path. New installations create an empty native library; switching preserves both libraries and their histories. The active source and path are shown on LinkedIn pages. Validation is read-only, configuration persists, and stale pages cannot mark records after a library switch. A launcher environment override is shown explicitly and cannot be silently changed from the UI.

Startup memory is reduced by limiting numerical worker allocation before imports and loading Excel support only when needed. The release also includes the existing local fixes for queue concurrency, protected recipients, last-moment suppression checks, delivery-state display and suppression expiry timestamps.

Validation: 244 Python tests and 213 subtests passed, plus both JavaScript behavior suites. One Python-version-specific launcher test was skipped; the unchanged internal seed distribution was not rebuilt. Both public archives passed package checks and import smoke tests. No real mail was sent by validation.

Upgrade with the included updater after stopping Workbench. Preserve operator-owned data, credentials, queue settings and LinkedIn libraries. Public Clean and Pure Empty packages include ten bundled Workbench Skills and no operational database or credentials. The private history MCP runtime and operator-specific reconciliation are not public distribution contents.

---

## 历史版本 5.04

Released 2026-09-29.

This maintenance release retains the v5.03 application behavior and extracts the existing domain normalization helper without changing its matching rules. The private, read-only domain-history one-shot workflow is installed only in the operator's local workspace; it is not part of this public package.

The package includes 10 Workbench Skills. Existing sender settings, queue, database, and local credentials remain operator-owned during an in-place upgrade.

Validation: 38 domain-history regression tests passed in the internal source tree. The public Clean and Pure Empty archives passed package checks and a clean import smoke check. No real email was sent during validation.

### 5.04 Downloads

- Production Clean: application, setup scripts and bundled Skills, with no operational database or credentials.
- Pure Empty: no sample or seed data; same safe first-run defaults.

The internal LinkedIn/NO-GO seed distribution is not included in this public repository or release. Configure your own sender, signature and data sources. NO-GO feedback requires an explicit `WORKBENCH_NOGO_FEEDBACK_TO` environment variable and an operator action; no internal feedback recipient is embedded in the public build.

Stop the existing application before an in-place upgrade, back up its database, and use `scripts/update_existing_workbench.ps1`. Preserve the existing `.env`, local databases and operator-owned LinkedIn master. A queued or SMTP-accepted message is not proof of final delivery.
