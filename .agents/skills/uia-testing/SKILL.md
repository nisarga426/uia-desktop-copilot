---
name: uia-testing
description: Safe procedures for testing Windows UI Automation (UIA) reading, password redaction, and control actions against isolated test targets (Notepad, a sample PyQt6 window, or a local HTML page) instead of real user applications. Use whenever writing or running UIA tests.
---

# UIA Testing Skill

## Core Safety Rules
1. **Never target real user windows** (e.g., personal browsers, email clients, password managers, banking tabs, or IDE windows) during automated tests.
2. **Use isolated test fixtures only:**
   - **Notepad (`notepad.exe`)** launched with a temporary file in `tmp_path` and terminated in fixture teardown.
   - **Sample PyQt6 Test Window** spawned in a subprocess with known controls (`QPushButton`, `QCheckBox`, `QLineEdit`, and a `QLineEdit` with `EchoMode.Password` to verify `IsPassword=true` redaction).
   - **Local HTML Page** (`file:///...`) served locally or opened in a controlled test browser window when testing document/tab extraction.
3. **COM Threading:** Always execute UIA calls inside a dedicated worker thread initialized with `uiautomation.UIAutomationInitializerInThread()` (or `comtypes.CoInitialize()` / `CoUninitialize()`). Never run UIA calls on the PyQt6 main GUI thread.
4. **Element Re-Verification:** Before executing `invoke`, `set_value`, or `toggle` in tests, verify that the target `el_id` still resolves to the expected `ControlType` and `Name`.
5. **Kill Switch & Cleanup:** Ensure every test fixture terminates spawned test processes in `finally` / `yield` teardown so no orphan windows remain.
