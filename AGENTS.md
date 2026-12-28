# AGENTS.md — Aye

Compact repo guide for coding sessions.

## Project shape

- **Single desktop frontend**: GNOME Shell extension in `gnome-extension/` talking over WebSocket (`ws://127.0.0.1:8765`) to a `systemd --user` Python backend.
- **Python backend**: `src/aye/` (requires Python >= 3.11), CLI entry point `aye` → `aye.cli:cli`.
- **Unified agent**: `src/aye/agent/loop.py` uses native OpenAI tool calling (`src/aye/llm.py`) with 7 core tools (`run_command`, `read_file`, `write_file`, `clipboard`, `open_target`, `remember`, `remind`), `windows` when the extension is connected, the desktop tools in `desktop_control.py`, and a real async approval gate (`request_approval`).
- **Desktop control**: prefer `controls` (AT-SPI, through `atspi_helper.py` run by the system Python) over `screen` and `mouse`. Compositor work (windows, text input, clipboard, brightness) goes through `gnome-extension/lib/windows.js`.
- **Conversation**: the extension splits the answer around `tool_started`, so steps stay in order. For `run_command` a step shows `purpose`, and its details hold the command.
- **Translations**: write interface texts in English inside `T(...)` or an `AyeError` (Python) and `_(...)` (extension), with `{names}` instead of f-strings. Then run `scripts/update_translations.sh` and fill in `po/pt_BR.po`. The backend translates only when it sends an event, so logs and the AI model stay in English. `interface-language` lives in GSettings and the extension sends it to the backend.
- **Speech**: replies are spoken whenever the message was spoken (`_by_voice`). `_voice` only means handsfree, which listens again afterwards.
- **User data**: `preferences.py` (`~/.config/aye/preferences.md`) and `reminders.py` (`~/.local/state/aye/reminders.json`). No credential vault, by decision: `wait_for_user` hands logins to the user.
- **Website**: `site/` is static, with no build step. `index.html` (English) and `pt/index.html` must keep the same structure. `stage.js` and `stage.css` hold the simulated desktop, used by the landing page and by `/demo/`. The demo runs in an `<iframe sandbox="allow-scripts">`, so it cannot load modules, font files or storage.
- **Minimal config**: `src/aye/config.py` (`~/.config/aye/config.toml`) is the single source of truth (`[llm]`, `[voice]`, `[safety]`, `[server]`). GSettings (`gnome-extension/schemas/org.gnome.shell.extensions.aye.gschema.xml`) only stores GNOME UI/shortcut keys.

## Setup & Verification

```bash
pip install -e ".[dev]"
ruff check .
ruff format --check .
mypy src
pytest
```

- `ruff`: target `py311`, line length `100`, double quotes.
- `mypy`: `strict = true`, excludes `tests/`.
- `pytest`: `pythonpath = ["src"]`, `asyncio_mode = "auto"`.
- After editing the GNOME schema XML, run `glib-compile-schemas gnome-extension/schemas`.
- `tests/conftest.py` isolates the session bus, config and state. Tests must never touch the real desktop session.
- Never use deprecated `add_actor` in `gnome-extension/`; always use `add_child`.

## Safety model

- `src/aye/commands.py` enforces `blocked_patterns` (always rejected) and `requires_approval` (`ask`, `safe_only` or `auto`). In `auto`, only actions matched by the `is_dangerous_*` rules ask, plus desktop steps the model marks `sensitive`.
- `shell_reading.py` lets composed read-only commands run without asking. It must answer False for anything it does not fully understand.
- Password fields are never filled by the agent, and text read from pages or files must not be saved as a note without asking.
- Requests made by voice are also confirmed by voice (`voice_approval.py`). A typed answer goes through the same `parse_reply`. Only a clear yes counts, in either language; unclear answers leave the approval pending.
- `AgentLoop` pauses on an `asyncio.Future` awaiting `approve_tool` / `deny_tool` before executing any tool requiring confirmation (`write_file`, unapproved `run_command`, `open_target` in `ask` mode, risky actions in `auto` mode).
