---
name: security-review
description: Audits the Windows AI Copilot codebase against the mandatory 12-point Security Checklist. Use before finishing any milestone or preparing a release. Do NOT use for routine UI styling, documentation edits, or pure code refactoring that does not touch security boundaries.
---

# Security Review Skill

## When to Use
- Before marking any Milestone (1–5) as done.
- Before tagging or packaging a release.

## When Not to Use
- Pure UI styling/layout tweaks, typo fixes, or non-behavioral refactoring.

## Audit Procedure
Inspect the current codebase (`core/`, `ui/`, `db/`, `config/`, `requirements.txt`, `.gitignore`, `.env.example`) and evaluate **every** item below. For each item, report:
- **Status:** `handled` | `missing` | `risky`
- **Evidence:** Exact `file:line` references (or note absence)
- **Fix:** Concrete remediation if `missing` or `risky`

## Security Checklist (12 Items)
1. **Secrets:** API keys stored in Windows Credential Manager (`keyring`) for release builds; `.env` used only in development and listed in `.gitignore`; keys never logged or displayed in UI.
2. **Prompt Injection:** Window text, web pages, and PDFs are treated strictly as untrusted data, clearly delimited from system/user instructions, and never allowed to trigger actions without user confirmation.
3. **Action Safety:** Strict allowlist of permitted UIA action types (`invoke`, `set_value`, `toggle`); high-risk actions (`send`, `delete`, `pay`, `submit`, `uninstall`, or irreversible operations) always require explicit human confirmation, even in `auto_run` mode.
4. **Hybrid Routing & Cloud Data:** Tier 1 (`excluded_apps.json` + `IsPassword=true`) is never read; Tier 2 (`private_apps.json` + PII + manual toggle) never leaks to cloud even when Ollama is offline; Tier 3 displays `☁️ Cloud` badge, redacts residual sensitive values, and offers payload preview.
5. **Local Data:** SQLite DB and logs are stored securely in app data; raw window text is never persisted beyond the active session unless explicitly saved by the user.
6. **Encryption in Transit:** All cloud API calls use HTTPS with certificate verification enabled; local Ollama calls are strictly bound to `127.0.0.1` / `localhost`.
7. **Input Validation:** Every Cloud and Local LLM response is validated against a strict JSON schema before execution; unknown element IDs or action types are rejected.
8. **Dependencies:** Versions are pinned in `requirements.txt` and scanned with `pip-audit` for known vulnerabilities.
9. **Reliability:** API timeouts, rate limits, Ollama-offline states, and network loss are handled gracefully without hanging the PyQt6 UI or user desktop.
10. **Error Monitoring:** Structured local logging with rotation (`RotatingFileHandler`); no raw window content logged; any optional crash reporting is opt-in and scrubbed.
11. **Backups & Recovery:** Export/import support for saved templates and scheduled tasks; clean recovery if the SQLite database is corrupted or deleted.
12. **Update & Distribution Safety:** Published checksums (and code signing where possible); no auto-download or execution of unverified remote code.
