# Privacy Policy — Zero-Screenshot Windows AI Copilot

**Effective Date:** 2026-12-10  
**Compliance Alignment:** Digital Personal Data Protection (DPDP) Act, India

## 1. Zero-Screenshot & Zero-Background-Recording Guarantee
This application **never** captures, saves, or uploads screenshots or screen recordings. Window context is read **only on explicit user trigger** (hotkey or "Ask Copilot" button) or when a user-approved scheduled task runs, using the Windows UI Automation (UIA) accessibility tree and local file extraction (`PyMuPDF`).

## 2. What Data Is Read & How It Is Routed (3-Tier Hybrid Router)
Every inspection passes through our deterministic local classifier (`core/privacy_router.py`):
1. **Tier 1 — Blocked (`excluded_apps.json` & `IsPassword=true`):** Password managers, banking portals, and password fields are **never read** and never sent to any AI model.
2. **Tier 2 — Private (`private_apps.json`, PII detection, or manual `🔒 Private` toggle):** Messaging apps, email clients, sensitive documents, and text containing detected PII (emails, phone numbers, card/ID patterns) are routed **strictly on-device** to your local Ollama instance (`127.0.0.1:11434`). If Ollama is offline, execution pauses—data is never silently sent to the cloud.
3. **Tier 3 — General (Default):** Public browser tabs, research papers, and non-sensitive apps are scrubbed for residual PII/API keys (`redact_for_cloud`) and sent over HTTPS (`verify=True`) to your configured Cloud LLM (Gemini or Groq).

## 3. Data Storage, Retention & User Rights (DPDP Act)
* **Local Storage Only:** Scheduled tasks, user-saved summary templates, and metadata-only audit logs are stored locally in SQLite (`copilot_data.db`). Raw window text is **not** persisted beyond the active session unless you explicitly export a summary.
* **Credentials:** Cloud API keys are stored in Windows Credential Manager (`keyring`) in release builds and are never logged or transmitted except as authentication headers to the selected provider.
* **Right to Inspect, Export & Erase:** You can preview redacted payloads before sending (`Preview Payload`), export/import your templates and tasks as JSON, or delete `copilot_data.db` and `logs/` at any time to erase all local state.
