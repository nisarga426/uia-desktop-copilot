# Project Rules — Windows AI Copilot

- Follow the approved folder structure (`core/`, `ui/`, `db/`, `config/`, `tests/`, `docs/`); do not add new dependencies to `requirements.txt` without user approval.
- **Zero-Screenshot Policy:** Never capture, save, or upload screenshots under any circumstances.
- **Secrets & Logging:** Never hardcode or log API keys; never log raw window text from user applications.
- **Mandatory Gateways:** Every UIA action and LLM request must pass through `core/safety.py` and `core/privacy_router.py`.
- **Zero-Leak Fallback:** Never silently fall back to a cloud LLM when a request is classified as **Private (Tier 2)** and the local Ollama model is unavailable.
- **Code & Tests:** Add Python type hints and docstrings to all functions; write `pytest` unit/integration tests for all new modules and run them before marking a task done.
- **Milestone Gate:** Run the `security-review` skill before marking any milestone complete.
