# Zero-Screenshot Windows AI Copilot

A lightweight, privacy-first Windows desktop AI copilot that reads active applications and documents via **Windows UI Automation (UIA)** and **PyMuPDF**—**never** capturing, saving, or uploading screenshots.

---

## Problem & Solution
* **Problem:** Screenshot-based desktop assistants stream raw screen pixels to cloud VLMs (exposing background chats, notifications, and credentials), burn **516–1,548+ image tokens per step**, and miss off-screen PDF/document text. Local snapshot tools like Windows Recall require Copilot+ NPU hardware.
* **Solution:**
  1. **Zero-Screenshot Context Engine:** Extracts a pruned UIA accessibility tree (`el_1`..`el_N`) on a dedicated COM worker thread + full-text local PDF extraction (`PyMuPDF`), with immediate `IsPassword=true` redaction.
  2. **Deterministic 3-Tier Hybrid Privacy Router:**
     * **Tier 1 (`⛔ Blocked`):** Password managers, banking portals, and password fields are never read.
     * **Tier 2 (`🔒 Private`):** Messaging, email, PII-containing text, or manual Private Mode routes strictly to local **Ollama** (`127.0.0.1:11434`) with a **Zero-Leak Fallback** (never silently falls back to cloud).
     * **Tier 3 (`☁️ Cloud`):** Public tasks scrub residual PII/keys and route over HTTPS (`verify=True`) to Gemini or Groq.
  3. **Safe UIA Action Engine & Proactive Scheduler:** Human-in-the-loop action preview (`invoke`, `set_value`, `toggle`), Emergency Kill Switch (`Ctrl+Alt+Backspace` or triple-`Esc`), and an `APScheduler` + SQLite state machine with `OpenInputDesktop` lock-screen detection and `GetLastInputInfo` idle guards.

---

## Architecture

```mermaid
flowchart TD
    User["User (Hotkey / Floating Ask / Schedule)"] --> Safety["Lock & Idle Guards (core/safety.py)"]
    Safety --> UIA["Dedicated UIA Thread (core/uia_reader.py)"]
    UIA --> Doc["PyMuPDF / TextPattern (core/doc_extractor.py)"]
    Doc --> Router["3-Tier Privacy Router (core/privacy_router.py)"]
    Router -->|"Tier 1: Blocked"| Refuse["Refuse Read & Send"]
    Router -->|"Tier 2: Private"| Ollama{"Ollama Local?"}
    Ollama -->|Yes| Local["Local Ollama (127.0.0.1)"]
    Ollama -->|No| Pause["Zero-Leak Pause & Prompt"]
    Router -->|"Tier 3: General"| Cloud["Cloud LLM HTTPS (Gemini / Groq)"]
    Local --> Val["Strict JSON Schema Validator"]
    Cloud --> Val
    Val --> UI["PyQt6 Overlay / Tray / Pre-Flight Popup"]
    Val --> Act["UIA Action Engine (Re-verify + Kill Switch)"]
```

---

## Measured Benchmark Results (`scripts/run_benchmark.py`)
Evaluated on an 8-case fixed suite (live PyQt6 & Notepad UIA windows + routing test cases; VLM image tokens computed mathematically from provider formulas—zero screenshots taken):

| Metric | Measured Result |
| :--- | :--- |
| **Privacy Routing Accuracy** | **100.0%** (**0.0% cloud leakage**) |
| **Avg Token Reduction vs. Gemini VLM** | **83.0%** |
| **Avg Token Reduction vs. OpenAI VLM** | **86.4%** |
| **Live UIA Extraction Latency** | **15.4 ms** (Tier 1 Block) – **193.9 ms** (Notepad) |
| **Automated Test Suite (`pytest`)** | **25 passed, 0 failed** |

---

## Tech Stack
* **Desktop UI:** `PyQt6` (floating button, Markdown overlay, `🔒 Local` / `☁️ Cloud` badge, pre-flight popup, system tray)
* **OS Automation & Docs:** `uiautomation`, `pymupdf`, `pynput`
* **Hybrid AI & Security:** `httpx`, `pydantic`, `keyring` (Windows Credential Manager), `python-dotenv`
* **Scheduling & Persistence:** `APScheduler`, `sqlite3` (with corruption quarantine & JSON backup/import)

---

## Setup & Running
```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
python main.py
```
On first launch, the **Onboarding Wizard** stores your Gemini or Groq API key in Windows Credential Manager (`keyring`) and checks local Ollama (`http://127.0.0.1:11434`).

* **Default Global Hotkeys:**
  * Summon Overlay: `Ctrl + Alt + Space`
  * Toggle Private Mode (`🔒 Local`): `Ctrl + Alt + P`
  * Emergency Kill Switch: `Ctrl + Alt + Backspace` (or rapid triple-`Esc`)

---

## 90-Second Hackathon / Interview Demo Script
1. **Show Zero-Screenshot Privacy:** Open a test login form with a password field (`tests/fixtures/sample_pyqt_window.py`) and press `Ctrl + Alt + Space`. Show that `Password Field` is redacted to `[REDACTED_PASSWORD]` and Tier 1 apps (`Bitwarden Password Manager`) show `⛔ Blocked`.
2. **Show Hybrid Routing & Zero-Leak Fallback:** Toggle `🔒 Private Mode` (`Ctrl + Alt + P`) or open a message containing an email/phone number. Watch the badge switch to `🔒 Local`. With Ollama stopped, click **Summarize** to demonstrate the Zero-Leak pause prompt.
3. **Show 7-Step Research Review & Action Preview:** Open a local PDF or Notepad window, select **7-Step Research Paper Review**, click **Summarize**, and then ask `"Set username to demo_user"` to show the `[Run]` / `[Cancel]` UIA action preview.
