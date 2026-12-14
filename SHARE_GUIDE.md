# Workbench 6.0 distribution

Share the clean release archives and their SHA-256 list. Do not share an installation copied from a workstation. See [FIRST_START.md](FIRST_START.md) for platform requirements and migration. The desktop shells ship separately from the source and core packages.

## Preparing updates

Use a clean release checkout. Keep VERSION and app/version.py in sync. Run the tests, then build the core from tracked files with the command below, replacing 6.0 with the release version.

```sh
git archive --format=zip -o Workbench-Core-6.0.zip HEAD VERSION requirements.txt app templates
```

Use the exact filename with the corresponding stable tag, such as `v6.0.1` and `Workbench-Core-6.0.1.zip`. GitHub must supply the SHA-256 asset digest. Keep the homepage initialization marker and test first launch, update and failure recovery. A changed requirements.txt or launcher requires a complete desktop build. Rebuild instructions for each native runtime are included in the separate build kit.

## What The Clean Package Excludes

The package must not include:

- `.env`
- `.venv/`
- `data/`
- `reports/`
- `backups/`
- `code_backups/`
- `releases/`
- internal maintenance docs
- `*.db`, `*.sqlite`, `*.log`, `*.pyc`
- `data/.secret_key`

This keeps customer data, sender passwords, send history, local backups, and machine-specific runtime files out of the shared copy.

## Safe Defaults

The clean package starts with:

```text
DRY_RUN_EMAIL=true
ENABLE_OPEN_TRACKING=false
```

No real email is sent until the recipient configures sender settings and switches out of dry-run mode.

## Sender Setup

Before real SMTP sending, the recipient should:

1. Open the sender settings page.
2. Add their own sender mailbox.
3. Save their SMTP app password in the page, or configure the password variable in `.env`.
4. Test with `DRY_RUN_EMAIL=true`.
5. Only switch to real sending after checking sender, template, recipient list, and queue status.

## Signature Setup

The clean package includes the signature module, but the recipient should replace the default identity before sending:

1. Open `Settings`.
2. Find `Signature module`.
3. Edit sender name, title prefix, company name, address, default display email, phone numbers, country rules, and sender-mailbox rules.
4. Optionally import a `.docx` signature block for fixed images or visual formatting.
5. Return to `Workbench` and use `Signature confirmation` in the draft-generation step to preview the final signature by recipient country and sender mailbox.

Country rules use this format:

```text
United Kingdom, UK, Ireland|UK & IE|+1 555 0100
France|FR|+1 555 0100
Thailand, Vietnam, Malaysia, Singapore, Indonesia, Philippines|Southeast Asia|+1 555 0101
```

Sender-mailbox rules use this format:

```text
sender@example.com|display@example.com|+1 555 0100|UK & IE|Sender Name
```

## Verify A Package

Run the check from the source directory.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\verify_shareable_package.ps1 -PureEmpty -Path .\releases\<package>.zip
```

If verification fails, do not share the package.

