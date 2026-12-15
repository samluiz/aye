# vox2ai

**vox2ai** is a simple, plug-and-play AI desktop agent integrated into GNOME/Linux.

Press **`Ctrl+Space`** (or click the top-bar dot) to speak or type — ask a question, attach a screenshot, or let it act on your PC using a small, safe set of native tools.

## Quick Install

Install or update without cloning the repository:

```bash
curl -fsSL https://raw.githubusercontent.com/samluiz/vox2ai/main/install.sh | bash
```

On GNOME Wayland, **log out and back in once** so GNOME Shell loads the extension, then press **`Ctrl+Space`** (or click the panel dot).

<details>
<summary>What the installer sets up (and how to install from a local clone)</summary>

The single-command installer:
1. Downloads the latest `main` archive into a temporary directory.
2. Installs `vox2ai` into an isolated virtualenv at `~/.local/share/vox2ai/venv` and symlinks `~/.local/bin/vox2ai`.
3. Installs and starts the `systemd --user` backend (`vox2ai.service`).
4. Installs and enables the GNOME Shell extension (`vox2ai@samluiz.com`).
5. Runs `vox2ai doctor` to verify your environment.

To install from a local git clone instead:

```bash
git clone https://github.com/samluiz/vox2ai.git
cd vox2ai
./install.sh
```

</details>

### Prerequisites

- **GNOME Shell** `47`–`50` (with `systemd --user`)
- **Python** `>= 3.11`
- **PortAudio** (for microphone recording) and optional desktop utilities:

| Distro | Command |
|---|---|
| **Fedora** | `sudo dnf install portaudio wl-clipboard tesseract` |
| **Ubuntu / Debian** | `sudo apt install python3-venv libportaudio2 wl-clipboard tesseract-ocr` |
| **Arch Linux** | `sudo pacman -S portaudio wl-clipboard tesseract` |

> `wl-clipboard` (or `xclip` on X11) enables the clipboard tool; `tesseract` provides OCR fallback for non-vision models.

## First Run (Zero-Config)

You don't need to edit config files to get started:

- If `OPENAI_API_KEY` or `OPENROUTER_API_KEY` is set in your environment, `vox2ai` picks it up automatically.
- If **Ollama** is running locally (`localhost:11434`), `vox2ai` auto-detects your first model.
- Otherwise, click the panel dot (or press `Ctrl+Space`) and paste an API key — or select Ollama — in the inline **Quick Setup** card.

## What It Does (Deliberately Minimal)

- **One unified assistant**: Q&A, follow-up chat, and PC actions in one flow — no modes to juggle.
- **Voice or text**: Press `Ctrl+Space` to speak with live waveform and silence auto-send, or type directly.
- **5 core PC tools** via native LLM tool calling:
  - `run_command` — shell commands (`git`, `systemctl`, system checks, etc.) gated by safety rules
  - `read_file` / `write_file` — inspect or edit files (writes always ask for approval)
  - `clipboard` — read/write the system clipboard (`wl-clipboard` / `xclip`)
  - `open_target` — open URLs, files, or folders (`xdg-open`)
- **Explicit safety**: Destructive commands are always blocked; mutating actions pause and show an inline **Approve / Deny** card before running.
- **Ask about screen**: Click the camera icon to attach a screenshot (uses vision if supported, falls back to `tesseract` OCR).

## Configuration

Single source of truth at `~/.config/vox2ai/config.toml` (also editable via GNOME Extension Preferences):

```toml
[llm]
provider = "openai"       # openai | openrouter | ollama | lmstudio | custom
model = "gpt-4.1-mini"
base_url = ""             # optional override for custom endpoints
api_key = ""              # or use OPENAI_API_KEY / OPENROUTER_API_KEY
supports_vision = true

[voice]
whisper_model = "small"
language = "auto"
input_device = ""         # empty = automatic
auto_finish = true

[safety]
command_approval = "ask"  # ask | safe_only
working_directory = "~"

[server]
host = "127.0.0.1"
port = 8765
```

## CLI & Service Management

| Command | Description |
|---|---|
| `vox2ai` / `vox2ai server` | Run the local WebSocket backend |
| `vox2ai doctor` | Check provider, mic, screen capture, and desktop tools |
| `vox2ai init` | Write a default `config.toml` |
| `vox2ai config-path` | Print resolved `config.toml` path |
| `vox2ai audio-devices` | List microphone input devices |

Useful `systemd` and GNOME checks:

```bash
systemctl --user status vox2ai.service --no-pager
journalctl --user -u vox2ai.service -f
gnome-extensions info vox2ai@samluiz.com
```

## Uninstall

```bash
systemctl --user disable --now vox2ai.service
gnome-extensions disable vox2ai@samluiz.com || true
rm -rf ~/.config/systemd/user/vox2ai.service \
       ~/.local/share/gnome-shell/extensions/vox2ai@samluiz.com \
       ~/.local/share/vox2ai \
       ~/.local/bin/vox2ai
systemctl --user daemon-reload
```

*(Your config at `~/.config/vox2ai/config.toml` is preserved unless you delete `~/.config/vox2ai`.)*

## Development

```bash
git clone https://github.com/samluiz/vox2ai.git
cd vox2ai
pip install -e ".[dev]"
ruff check .
ruff format --check .
mypy src
pytest
```
