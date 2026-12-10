# Research Log — Zero-Screenshot Windows AI Copilot

## Milestone 0: Problem Validation, Related Work & Architecture

**Date:** 2026-12-10

### 1. Problem Statement & Motivation
Everyday Windows users, researchers, and privacy-sensitive professionals need an OS-level copilot that works across native desktop apps and browser tabs without capturing, storing, or uploading screen pixels. Screenshot-based assistants suffer from:
1. **Privacy & Compliance Risk:** Capturing raw pixels exposes background notifications, adjacent windows, and sensitive fields.
2. **Token Cost:** Vision-Language Models (VLMs) consume ~850–1,700+ image tokens per screenshot step (often 2,000–5,000 total tokens/step in multi-step loops).
3. **Latency & Hardware Lock-in:** VLM image encoding adds latency; local snapshot tools like Windows Recall require Copilot+ PCs (40+ TOPS NPU).
4. **Viewport Blindness:** Screenshots only capture the visible viewport, missing off-screen PDF/document text and programmatic UI states (`IsPassword`, `IsEnabled`).

### 2. Related Work & Separated Citations
* **Microsoft UFO (UI-Focused Agent for Windows OS Interaction):** Chaoyun Zhang et al., *arXiv:2402.07939* (2024). Introduces a dual-agent framework (`HostAgent` + `AppAgent`) using Windows UI Automation (UIA) alongside Vision-Language Models (`visual_mode: true`, annotated screenshots) to ground and execute desktop actions.
* **Microsoft UFO2 (The Desktop AgentOS):** Subsequent evolution of UFO adding `Win32`/`WinCOM` deep API integration, hybrid GUI-API control detection (UIA + visual grounding fallback), speculative multi-action planning, and Picture-in-Picture (PiP) virtual desktop isolation. Still relies on visual/VLM grounding when UIA nodes are insufficient.
* **Microsoft Copilot Vision (Windows):** Opt-in live screen-sharing mode sending visual screen streams to Microsoft cloud models for analysis.
* **Windows Recall:** Periodic local screenshot capture indexed on-device via 40+ TOPS NPU with VBS Enclaves and Windows Hello ESS encryption; passive timeline search rather than an interactive cross-app action/summarizer copilot.
* **Screenshot Computer-Use Agents (Anthropic Computer Use, OpenAI Operator, OSWorld):** Rely on continuous screenshot → VLM → pixel coordinate loops (`click(x, y)`), incurring high token overhead (~100k+ tokens on long workflows) and cloud image transmission.

### 3. Research Gap
Existing production assistants rely on cloud screen-sharing or NPU-locked local snapshots, while research agents (UFO, UFO2, OSWorld) still depend on screenshots/VLMs as primary or fallback observation channels. Our system targets a **strictly zero-screenshot, hardware-agnostic Windows OS copilot** combining:
1. Pruned UIA accessibility trees + `PyMuPDF` full-document extraction,
2. Deterministic 3-tier hybrid privacy routing (Blocked / Local Ollama / Cloud) with Zero-Leak Fallback, and
3. Human-in-the-loop UIA execution + lock-screen-aware proactive scheduling.

### 4. Known Limitations (Tracked Honestly)
* Apps with poor or missing UIA accessibility trees (some games, custom-drawn canvases, or unlabelled Electron apps) cannot be deeply inspected without screenshots.
* Very large UIA trees (e.g., dense browsers or spreadsheets) require strict depth/node pruning to stay fast and token-efficient.
* Local CPU-only Ollama inference has higher latency and lower structured-output reliability than cloud frontier models.

### 5. Success Metrics (Baseline Targets)
1. **Token Efficiency:** ≥75% fewer tokens per request (pruned UIA JSON vs. mathematical VLM image-token baseline for the same window resolution).
2. **End-to-End Latency:** Median & p95 latency (Cloud vs. Local Ollama).
3. **Action Success Rate:** Pass rate (%) on a fixed multi-app Windows benchmark suite.
4. **Summary Quality:** Structural adherence (e.g., 7-step research review) and factual grounding.
5. **Privacy Guarantee:** 0% screenshot capture/upload; 0% Tier 1/Tier 2 cloud leakage.

---

## Milestone 1: Zero-Screenshot UIA Reader, Document Extractor & Deterministic Privacy Router

**Date:** 2026-12-10

### Implemented Components
* `config/excluded_apps.json` & `config/private_apps.json`: Tier 1 (Blocked) and Tier 2 (Private) deterministic rulesets (process names, URL domains, title regexes).
* `core/privacy_router.py`: Pre-read metadata classifier (`classify_metadata`) + full context classifier (`classify_context`) with PII regexes (email, phone, card, SSN/Aadhaar/PAN patterns) and manual Private Mode toggle.
* `core/uia_reader.py`: Dedicated COM-initialized worker thread (`UIAutomationInitializerInThread()`) extracting pruned UIA JSON (`el_1`..`el_N`), enforcing Tier 1 pre-read blocking and immediate `IsPassword=true` redaction (`[REDACTED_PASSWORD]`).
* `core/doc_extractor.py`: Local PDF full-text extraction via `pymupdf` (`file:///` URL and Windows path resolution) with UIA `TextPattern` fallback and overlap chunking.
* `scripts/cli_inspect.py`: Standalone CLI tool to inspect any window and print pruned JSON + privacy tier.

### Verification Results
* `pytest -v`: **12 passed, 0 failed, 0 skipped** (`test_doc_extractor.py`: 4, `test_privacy_router.py`: 5, `test_uia_reader.py`: 3 against isolated Notepad and PyQt6 windows).
* Verified `SuperSecret123!` in an isolated PyQt6 `EchoMode.Password` field is redacted to `[REDACTED_PASSWORD]` and Tier 1 window titles return `blocked=True` with empty `controls` and `text_blocks`.

---

## Milestone 2: Hybrid LLM Client, Safety Guardrails, Summarizer & Safe Action Engine

**Date:** 2026-12-10

### Implemented Components
* `core/safety.py`: Strict Pydantic `ActionPlan` schema (`extra="forbid"`), `ALLOWED_ACTION_TYPES` (`invoke`, `set_value`, `toggle`), `HIGH_RISK_KEYWORDS` detector, `<untrusted_data>` prompt-injection wrapper, `redact_for_cloud()` residual PII/API-key scrubber, thread-safe `KillSwitch`, and `RotatingFileHandler` logger.
* `core/llm_client.py`: `HybridLLMClient` wired strictly through `PrivacyTier`:
  * Tier 1 (`TIER_1_BLOCKED`): raises `BlockedContextError`.
  * Tier 2 (`TIER_2_PRIVATE`): routes to local Ollama (`127.0.0.1:11434`); if offline, raises `OllamaOfflineError` (Zero-Leak Fallback—never silently falls back to cloud).
  * Tier 3 (`TIER_3_GENERAL`): applies `redact_for_cloud()` and calls Gemini or Groq over HTTPS (`verify=True`) using `keyring` / `.env` credentials.
* `core/summarizer.py`: Built-in `eli5`, `research_7_step` (strictly ordered 1–7 sections), `action_items`, and `custom` presets with map-reduce chunking.
* `core/action_engine.py`: Pre-execution schema validation, dedicated-thread UIA control re-verification, `KillSwitch` abort checks, password-field refusal, and mandatory human confirmation for high-risk actions.

### Verification Results
* `pytest -v`: **20 passed, 0 failed, 0 skipped** in `6.27s` (`test_safety_and_action_engine.py`: 3 including isolated PyQt6 `set_value`/`toggle`, high-risk refusal, and `KillSwitch`; `test_llm_and_summarizer.py`: 5 including Zero-Leak Fallback, PII redaction on explicit approval, localhost enforcement, and 7-step map-reduce chunking).

---

## Milestone 3: SQLite Persistence, Corruption Recovery & Proactive Scheduler

**Date:** 2026-12-10

### Implemented Components
* `db/storage.py`: Thread-safe SQLite storage for `scheduled_tasks`, `summary_templates`, and metadata-only `audit_logs`. Includes `PRAGMA integrity_check` with automatic quarantine & recreation on corruption, plus JSON `export_backup()` / `import_backup()`.
* `core/scheduler.py`: `ProactiveScheduler` (`APScheduler` `BackgroundScheduler`) implementing `scheduled` → `pre_flight` → `running` / `waiting_approval` / `pending_unlock` → `completed` / `failed` / `cancelled` / `expired`, with `OpenInputDesktop` lock-screen detection, `GetLastInputInfo` idle-time guard, automatic high-risk downgrade in `auto_run`, and stale-task expiry.

### Verification Results
* `pytest -v`: **23 passed, 0 failed, 0 skipped** in `7.35s` (`test_storage_and_scheduler.py`: 3 tests covering CRUD, JSON backup/restore, corrupt DB recovery, `wait_for_approval` + expiry, `auto_run` high-risk downgrade, lock-screen `pending_unlock`, active-user idle guard, snooze, and cancel).

---

## Milestone 4: PyQt6 Desktop UI, Pre-Flight Popup, System Tray & Global Hotkeys

**Date:** 2026-12-10

### Implemented Components
* `ui/overlay.py`: `FloatingAskButton` (frameless, draggable, always-on-top) + `CopilotOverlay` with non-blocking background worker threads (`_OverlayWorkerSignals`), live `🔒 Local` / `☁️ Cloud` / `⛔ Blocked` routing badge, manual Private Mode toggle, `[Preview Payload]`, Summary Preset Selector (`ELI5`, `7-Step Research Paper Review`, `Action Items`, `Custom` + saved SQLite templates), Markdown viewer (`[Copy]`, `[Export to Markdown]`), action preview (`[Run]` / `[Cancel]`), and the Ollama-offline Zero-Leak Fallback `QMessageBox`.
* `ui/preflight_popup.py`: Bottom-right non-blocking countdown popup (`Run Now`, `Snooze 10m`, `Cancel`).
* `ui/tray.py`: `CopilotTray` system tray icon with `Waiting Approval Queue (<count>)` badge, `WaitingQueueDialog` (showing overdue duration + `[Approve & Run]` / `[Dismiss]`), and `ScheduleTaskDialog`.
* `main.py`: Wires `pynput` global hotkeys (`Ctrl+Alt+Space`, `Ctrl+Alt+P`, `Ctrl+Alt+Backspace`) + rapid triple-`Esc` emergency kill switch, scheduler, tray, and overlay.

### Verification Results
* `pytest -v`: **25 passed, 0 failed, 0 skipped** in `7.21s` (`test_ui_smoke.py`: 2 comprehensive UI smoke tests verifying floating button, badge switching, template loading, Markdown rendering, action preview cancel, Ollama-offline prompt, pre-flight countdown/snooze, and tray waiting queue).

---

## Milestone 5: Evaluation Benchmarks, CI, Packaging & Documentation

**Date:** 2026-12-10

### Implemented Components
* `scripts/run_benchmark.py`: 8-case zero-screenshot benchmark measuring UIA JSON token counts against mathematical Gemini & OpenAI VLM image-token formulas, UIA extraction latency, and privacy routing accuracy.
* `ui/onboarding.py`: First-run wizard storing Cloud API keys in Windows Credential Manager (`keyring`) and verifying local Ollama (`127.0.0.1:11434`).
* `.github/workflows/ci.yml`: Windows CI running `QT_QPA_PLATFORM=offscreen pytest -v` and `pip-audit -r requirements.txt`.
* `build_exe.py`: PyInstaller single-file build script with SHA-256 checksum generation.
* `docs/privacy-policy.md` & `README.md`: DPDP-aligned privacy policy, architecture diagram, benchmark results, and demo script.

### Measured Benchmark Output (`scripts/run_benchmark.py`)
* **Routing Accuracy:** `100.0%` (`0.0%` cloud leakage across all 8 cases).
* **Average Token Reduction:** `83.0%` vs. Gemini VLM image baseline; `86.4%` vs. OpenAI VLM image baseline.
* **Live UIA Extraction Latency:** `15.41 ms` (Bitwarden Tier 1 Block), `115.34 ms` (PyQt6 Form), `193.94 ms` (Notepad).

---

## Milestone 6: Zero-Key Local Auto-Discovery, Desktop Chatbot UIA Bridge & Auto-Run Mode

**Date:** 2026-12-10

### Implemented Components
* `core/local_discovery.py`: Strictly loopback (`127.0.0.1`) auto-discovery for Ollama (`11434`), LM Studio (`1234`), Jan (`1337`), and GPT4All (`4891`).
* `core/chatbot_bridge.py`: Automated UIA bridge for open desktop chatbots (ChatGPT Desktop, Claude Desktop, Microsoft Copilot) with Tier 1/2 privacy refusal (`ChatbotPrivacyError`), Tier 3 PII redaction + `<untrusted_data>` wrapping, automatic prompt injection & Send triggering, streaming stability detection (`1.5s` unchanged), `KillSwitch.is_aborted()` polling, and original HWND focus restoration.
* `core/llm_client.py`: Added OpenAI-compatible local `/v1/chat/completions` support, Zero-Key auto-routing for Tier 2 & Tier 3, explicit `httpx.Timeout(10, 60, 10, 10)` with timeout retry, `gemini-2.5-flash` (`thinkingBudget: 0`), and automatic Groq fallback.
* `ui/overlay.py` & `ui/onboarding.py`: Zero-Key onboarding option, live Backend/Model selector (`Auto`, Local AIs, Desktop Chatbots, Cloud APIs), and `Auto-run safe actions` toggle (strictly gated by `not validated.is_high_risk`).

### Verification Results
* `pytest -v`: **31 passed, 0 failed, 0 skipped** in `12.08s` (`tests/test_zero_key_bridge.py` verified loopback discovery, local OpenAI routing, Tier 1/2 chatbot refusal, automated UIA chatbot round-trip with streaming stability wait, `KillSwitch` mid-poll abort, and `Auto-run safe actions` vs. high-risk confirmation pause).
