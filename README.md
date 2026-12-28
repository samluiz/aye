# Aye

**Aye** is a simple, plug-and-play AI desktop agent integrated into GNOME/Linux.

Press **`Ctrl+Space`** (or click the top-bar dot) to speak or type — ask a question, attach a screenshot, or let it act on your PC using a small, safe set of native tools.

## Quick Install

Install or update without cloning the repository:

```bash
curl -fsSL https://raw.githubusercontent.com/samluiz/aye/main/install.sh | bash
```

On GNOME Wayland, **log out and back in once** so GNOME Shell loads the extension, then press **`Ctrl+Space`** (or click the panel dot).

<details>
<summary>What the installer sets up (and how to install from a local clone)</summary>

The single-command installer:
1. Downloads the latest `main` archive into a temporary directory.
2. Installs `aye` into an isolated virtualenv at `~/.local/share/aye/venv` and symlinks `~/.local/bin/aye`.
3. Installs and starts the `systemd --user` backend (`aye.service`).
4. Installs and enables the GNOME Shell extension (`aye@samluiz.com`).
5. Runs `aye doctor` to verify your environment.

To install from a local git clone instead:

```bash
git clone https://github.com/samluiz/aye.git
cd aye
./install.sh
```

</details>

Coming from **vox2ai**, the old name? Run the same installer. It moves your settings, notes,
reminders and API keys, and removes the old service and extension.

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

## Connect an account

**ChatGPT** works through a recent Codex CLI that supports isolated dynamic tools.
If you already use Codex with ChatGPT, Aye can detect your login. Otherwise
install the [Codex CLI](https://developers.openai.com/codex/cli/) and run
`codex login`. Choose **ChatGPT** in Quick Setup or Preferences. Codex manages the login. The connection test
checks local sign-in and CLI compatibility only.

**Claude Code** works through its signed-in CLI, including desktop control.
**Gemini (Antigravity)** and **OpenCode Go** also use their CLIs, for text chat only. Gemini needs Bubblewrap (`bwrap`).

Preferences lists the models your provider offers. Keep **Automatic** for the
default, or choose **Other…** to enter a name yourself.

An existing configured provider takes precedence. On a fresh install, Aye
checks OpenAI and OpenRouter environment keys, the Codex login, then local
Ollama. Preferences also supports LM Studio and custom OpenAI-compatible
endpoints. Use a separate key for each endpoint. If you installed Codex through
a Node version manager after installing Aye, rerun the installer from a
terminal where `codex login status` works.

## Talk to Aye

- Click the panel dot to type. Press **Ctrl+Space** for one spoken message.
  The reply is spoken too. Typed messages get a written reply only.
  Press **Ctrl+Space** during a spoken reply to interrupt it and speak again. This also
  stops a task that is still running.
- Choose **Handsfree** to listen, send after a pause, speak the reply and listen
  again. The microphone closes during playback. Choose **Stop** to end the conversation.
- Pick a **Reply Voice** in Preferences and press **Listen** to hear it. The voices
  run on this computer and speak 31 languages. The installer downloads them once
  (about 400 MB). `espeak-ng` is an optional fallback, used only if they cannot be
  loaded.

Speech is recognized locally with Parakeet, which covers 25 European languages. For
others, Aye uses Whisper `small`. Your selected AI provider receives the
transcript. The reply is spoken sentence by sentence, while it is written.
No separate cloud speech account is required.

### Language

The menus and messages are in English and Brazilian Portuguese. **Interface language**
in Preferences follows the system by default, and a change applies right away, without
logging out. It does not touch **Speech language** or the language of the replies.

## Work with your desktop

Attach one screenshot with the camera button to ask about it. A vision model
receives the image. With vision disabled, Tesseract provides text instead.

For interactive control, enable **Desktop control** before sending a request. Try
“Show me the open app and click its search button.” Review each screen capture,
click, scroll, typing action or shortcut. Select one monitor when GNOME asks.
Each input needs a fresh look at the window, which automatic mode takes by itself after
each step. Choose **Allow once** to review every step, or
**Allow for this task** to cover viewing, clicking and typing until the request ends.
Text on screen can mislead the model, so watch longer tasks. The selected provider receives
the captured screen, so hide private information first. **Keyboard input goes
to the focused window**, which may be on another monitor.

Desktop control requires a vision model with tool support, the GNOME RemoteDesktop
and ScreenCast portals, PipeWire, GStreamer tools and the `pipewiresrc`,
`videoconvert`, `pngenc` and `fdsink` plugins. Control ends after the request.
An orange frame and **Controlling your PC** in the top bar show when Aye is using
the mouse and keyboard.

When a step needs your password, a code or a choice, Aye hands the computer to you
and waits. The frame turns to your accent color and a card says what to do. It does not
capture the screen meanwhile. Press **Ctrl+Space** or **Continue** when you are done.
It then captures the screen again, so close anything private first.

If you move the mouse during a task, Aye pauses. Press **Ctrl+Space** or **Continue**
to let it go on.

Where an app lists its buttons and fields through the system's accessibility service,
Aye reads that list instead of looking at pictures, which is faster and more exact.
The backend turns this service on for the session. Browsers only take part if they were
opened after that. Aye never fills password fields through this list.

**Ctrl+Shift+Esc** or **Stop** cancels the session and revokes desktop access.
Already executed actions and launched commands may continue.

### Automatic mode

Set **Command Approval** to **Automatic, confirm risky actions** to stop approving
ordinary steps. Aye still asks before overwriting or deleting, installing, pushing, running opaque scripts, sending data, or reading credentials.
For clicks and typing it relies on the model to flag sending, buying, deleting and
similar steps, which can fail. Commands in `blocked_patterns` never run. By default
they include every `sudo` and `rm`.

If you asked by voice, it asks by voice: say **“yes”** or **“no”** (**“sim”**, **“pode”** or **“não”**).
Press **Ctrl+Space** to skip the question and answer right away.
The buttons work too, and so does typing the answer. Anything unclear leaves the question open.
GNOME asks for the monitor once and remembers it.

The assistant can also inspect files, write files, use the clipboard, open
apps, pages, files and settings, arrange windows, change the screen brightness, take
screenshots and run commands. Review approvals carefully. The default command
policy asks before execution. Except in automatic mode, requests with screen
context require approval for every tool. The loopback WebSocket requires a per-launch token from
`$XDG_RUNTIME_DIR/aye/token`. Update the extension and backend together.

### What it did

The conversation shows each step between the texts, in the order it happened. Click a step
to see its output and, for commands, the exact command. Long commands can run in the
background, and a notification tells you when they end.

### Reminders and notes

- “Remind me at 3 pm to call Ana” or “every weekday at 9”. You can also ask to be told
  when a download or a program ends. Ask for the list to cancel one. Reminders survive a
  restart, but the computer must be on and you must be logged in.
- “Remember that I prefer short answers” adds a line to
  `~/.config/aye/preferences.md`. Edit or delete that file whenever you like. It is
  sent to your AI provider with each request, so do not keep secrets in it.

## Configuration

Single source of truth at `~/.config/aye/config.toml` (also editable via GNOME Extension Preferences):

```toml
[llm]
provider = "openai"       # gemini | claude | opencode | codex | openai | google | openrouter | ollama | lmstudio | custom
model = "gpt-4.1-mini"
base_url = ""             # optional override for custom endpoints
api_key = ""              # or use OPENAI_API_KEY / OPENROUTER_API_KEY
supports_vision = true

[voice]
whisper_model = "parakeet"  # or a Whisper size: tiny | base | small | medium
language = "auto"
voice = ""                # f1 (default) | m4 | m5
input_device = ""         # empty = automatic
auto_finish = true

[safety]
command_approval = "ask"  # ask | safe_only | auto
working_directory = "~"

[server]
host = "127.0.0.1"
port = 8765
```

## CLI & Service Management

| Command | Description |
|---|---|
| `aye` / `aye server` | Run the local WebSocket backend |
| `aye doctor` | Check provider, mic, screen capture, and desktop tools |
| `aye init` | Write a default `config.toml` |
| `aye config-path` | Print resolved `config.toml` path |
| `aye audio-devices` | List microphone input devices |

Useful `systemd` and GNOME checks:

```bash
systemctl --user status aye.service --no-pager
journalctl --user -u aye.service -f
gnome-extensions info aye@samluiz.com
```

## Uninstall

```bash
systemctl --user disable --now aye.service
gnome-extensions disable aye@samluiz.com || true
rm -rf ~/.config/systemd/user/aye.service \
       ~/.local/share/gnome-shell/extensions/aye@samluiz.com \
       ~/.local/share/aye \
       ~/.local/bin/aye
systemctl --user daemon-reload
```

*(Your config at `~/.config/aye/config.toml` is preserved unless you delete `~/.config/aye`.)*

## Development

```bash
git clone https://github.com/samluiz/aye.git
cd aye
pip install -e ".[dev]"
ruff check .
ruff format --check .
mypy src
pytest
```

For an optional integration test, run `./scripts/test_headless_gnome.sh` from
a checkout outside `/tmp`. It requires Bubblewrap, D-Bus and GNOME Shell with
headless Wayland support. It opens the extension in a private virtual display
and checks streamed text against a local test provider with external networking
disabled. It uses no account, microphone or real desktop input.
