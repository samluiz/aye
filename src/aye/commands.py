"""Shell command safety classification and execution."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from aye.apps import SETTINGS_PAGES, is_app_name
from aye.config import SafetyConfig
from aye.errors import CommandExecutionError
from aye.shell_reading import is_only_reading

CommandRisk = Literal["low", "medium", "high"]

_SHELL_MUTATION_TOKENS = (";", "&&", "||", ">", "$(", "`", "\n")

_SAFE_PREFIXES = (
    "ls",
    "cat ",
    "head ",
    "tail ",
    "wc ",
    "stat ",
    "file ",
    "find ",
    "grep ",
    "rg ",
    "pwd",
    "whoami",
    "id",
    "hostname",
    "uname",
    "uptime",
    "date",
    "nproc",
    "free",
    "df",
    "du ",
    "ps",
    "pgrep ",
    "which ",
    "command -v ",
    "lspci",
    "lsusb",
    "ip ",
    "ss ",
    "journalctl",
    "systemctl status",
    "systemctl --user status",
    "git status",
    "git log",
    "git diff",
    "git branch",
    "echo ",
)


@dataclass(frozen=True)
class CommandResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool


def is_blocked(command: str, config: SafetyConfig) -> bool:
    """Return True if *command* matches any configured blocked pattern."""
    # Match whole words, so "dd " does not block "git add ".
    return any(
        re.search(r"(?<![\w-])" + re.escape(pattern.lower()), command.lower())
        for pattern in config.blocked_patterns
    )


def is_safe_command(command: str) -> bool:
    """Return True only for simple read-only commands without shell chaining/redirection."""
    cmd = command.strip()
    if not cmd:
        return False
    if any(tok in cmd for tok in _SHELL_MUTATION_TOKENS):
        return False
    if "|" in cmd:
        return False
    lower = cmd.lower()
    if " -exec " in lower or " -delete" in lower:
        return False
    return any(lower == prefix.strip() or lower.startswith(prefix) for prefix in _SAFE_PREFIXES)


def requires_approval(command: str, config: SafetyConfig) -> bool:
    """Return True when the user must explicitly approve *command* before running."""
    if config.command_approval == "auto":
        return is_dangerous_command(command)
    return not (config.command_approval == "safe_only" and is_safe_command(command))


# Automatic mode runs everything except these. A false match only costs a question,
# so the patterns lean towards asking. This is a guard rail, not a sandbox.
_SEPARATED = r"[^;&|\n]*?(?<![\w-])"
_DESTRUCTIVE = re.compile(
    r"(?<![\w-])(?:"
    r"(?:rm|rmdir|unlink|shred|truncate|dd|mkfs[\w.]*|wipefs|fdisk|parted|cryptsetup|mount|umount"
    r"|sudo|su|doas|pkexec|run0|chmod|chown|chattr|setfacl|kill|killall|pkill|shutdown|reboot"
    r"|poweroff|halt|crontab|passwd|usermod|useradd|userdel|tee|xargs|eval|ssh|scp|sftp|rsync"
    r"|nc|ncat|loginctl|gnome-session-quit|kubectl|helm|terraform|gcloud|aws|az|secret-tool"
    r"|busctl|gdbus|dbus-send)(?![\w-])"
    r"|(?:mv|cp)(?!\s+-n\b)\s"
    r"|git\s" + _SEPARATED + r"(?:push|reset|clean|rebase|restore|checkout|switch|stash|rm|"
    r"filter-branch|branch\s+-\w*d)\b"
    r"|systemctl\s" + _SEPARATED + r"(?:stop|disable|mask|kill|poweroff|reboot|suspend|hibernate"
    r"|halt|isolate|restart|edit)\b"
    r"|(?:dnf|apt|apt-get|flatpak|snap|rpm|dpkg|pipx?3?|uv|npm|pnpm|yarn|cargo|gem|brew)\s"
    r"" + _SEPARATED + r"(?:remove|uninstall|erase|purge|autoremove|install|add|upgrade|update"
    r"|publish|i|ci)\b"
    r"|(?:pacman|rpm|dpkg)\s+-\w*[SRUie]"
    r"|(?:docker|podman)\s" + _SEPARATED + r"(?:rm|rmi|prune|down|kill|stop|exec|run)\b"
    r"|gh\s" + _SEPARATED + r"(?:delete|merge|create|close|edit|api|secret|release)\b"
    r"|ip\s" + _SEPARATED + r"(?:del|delete|flush|set|add)\b"
    r"|nmcli\s" + _SEPARATED + r"(?:delete|down|off|modify|add)\b"
    r"|(?:dconf|gsettings)\s+reset"
    r"|(?:drop|truncate)\s+(?:table|database)|delete\s+from"
    r")",
    re.IGNORECASE,
)
# Commands whose real effect is hidden, or that send data out.
_OPAQUE = re.compile(
    r"(?<![\w.-])(?:bash|sh|zsh|dash|fish|python[\d.]*|perl|ruby|node|php|lua|gjs|npx|make)(?![\w-])"
    r"|(?:^|[;&|\n]\s*)(?:\.{0,2}/|~/|\$)"
    r"|(?:^|[;&|\n]\s*)(?:\.|source|exec|env|nohup|setsid)\s"
    r"|\$\(|`|<\(|\$'|\\\w|\w['\"]+\w|system\("
    r"|\s-(?:delete|exec|execdir|ok|okdir|fprint\w*)\b|\bsed\s[^;&|\n]*-\w*i"
    r"|\b(?:curl|wget)\b[^;&|\n]*\s(?:-\w*[dFTX]\b|--(?:data|form|upload|post|request|method|body))",
    re.IGNORECASE,
)
_SECRETS = re.compile(
    r"\.(?:ssh|gnupg|aws|kube|netrc|pgpass|mozilla)\b|\.env\b|keyring|id_rsa|id_ed25519"
    r"|/etc/shadow|cookies|aye/(?:config|backups)",
    re.IGNORECASE,
)
_HARMLESS_REDIRECT = re.compile(r"\d?>&\d|[&\d]?>{1,2}\s*/dev/null")


def is_destructive_text(text: str) -> bool:
    """Return True when typed text looks like a destructive command."""
    return bool(_DESTRUCTIVE.search(text))


def risky_words(command: str) -> list[str]:
    """Return the parts of *command* that change or remove things, for reading aloud."""
    found = (" ".join(match.group().split()) for match in _DESTRUCTIVE.finditer(command))
    return [word[:30] for word in dict.fromkeys(found)][:3]


def is_dangerous_command(command: str) -> bool:
    """Return True when automatic mode must still ask before running *command*."""
    if _SECRETS.search(command):
        return True
    if command.strip() == "loginctl lock-session" or is_only_reading(command):
        return False
    return (
        is_destructive_text(command)
        or bool(_OPAQUE.search(command))
        or ">" in _HARMLESS_REDIRECT.sub("", command)
    )


def is_dangerous_write(path: str, *, append: bool = False) -> bool:
    """Return True for overwrites, hidden files, and anything outside the home folder."""
    home = Path.home().resolve()
    try:
        target = Path(path).expanduser().resolve()
        relative = target.relative_to(home)
    except (OSError, RuntimeError, ValueError):
        return True
    if any(part.startswith(".") for part in relative.parts):
        return True
    # Adding to a note loses nothing. Adding to a script could run something later.
    return target.exists() and not (append and target.suffix.lower() in {".txt", ".md", ".csv"})


def is_sensitive_read(path: str) -> bool:
    """Return True for files that commonly hold credentials."""
    try:
        return bool(_SECRETS.search(f"{path} {Path(path).expanduser().resolve()}"))
    except (OSError, RuntimeError):
        return True


def is_dangerous_target(target: str) -> bool:
    """Return True unless *target* is a web page, an ordinary file or an installed app."""
    raw = target.strip()
    if raw.startswith(("http://", "https://")):
        return False
    if raw.removeprefix("settings:") in SETTINGS_PAGES:
        return False
    if raw.lower().startswith("mailto:"):
        return "attach" in raw.lower()  # Only opens a draft, but some apps can attach files.
    path = Path(raw.removeprefix("file://")).expanduser()
    if not path.exists():
        return not is_app_name(raw)  # A name can only start an app that is installed.
    return path.suffix.lower() in {
        ".desktop",
        ".sh",
        ".run",
        ".appimage",
        ".py",
        ".rpm",
        ".deb",
        ".flatpakref",
        ".exe",
        ".jar",
    }


def classify_command_risk(command: str) -> CommandRisk:
    """Classify shell command risk for the approval card."""
    cmd = command.strip().lower()
    high_markers = (
        "rm -rf",
        "rm -r",
        "mkfs",
        "dd ",
        "shutdown",
        "reboot",
        "docker compose down -v",
        "docker system prune",
        "chmod -r",
        "chown -r",
        "drop database",
        "truncate table",
    )
    if any(marker in cmd for marker in high_markers):
        return "high"

    medium_markers = (
        "sudo ",
        "dnf ",
        "apt ",
        "pacman ",
        "npm install",
        "pip install",
        "mv ",
        "cp ",
        "rm ",
        "chmod ",
        "chown ",
        "sed -i",
        "systemctl start",
        "systemctl stop",
        "systemctl restart",
        ">",
    )
    if any(marker in cmd for marker in medium_markers):
        return "medium"

    return "low"


def run_command(
    command: str,
    working_directory: Path,
    timeout_seconds: int = 30,
    max_output_chars: int = 12000,
) -> CommandResult:
    """Execute a shell command and return captured stdout/stderr."""
    cwd = working_directory.expanduser()
    try:
        proc = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            cwd=cwd,
        )
        timed_out = False
        exit_code = proc.returncode
        stdout = str(proc.stdout or "")
        stderr = str(proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        stdout = str(exc.stdout or "")
        stderr = str(exc.stderr or "")
    except FileNotFoundError as exc:
        raise CommandExecutionError("Working directory not found: {path}", path=cwd) from exc
    except OSError as exc:
        raise CommandExecutionError("Failed to execute command: {error}", error=exc) from exc

    if len(stdout) > max_output_chars:
        stdout = stdout[:max_output_chars] + "\n... [truncated]"
    if len(stderr) > max_output_chars:
        stderr = stderr[:max_output_chars] + "\n... [truncated]"

    return CommandResult(
        command=command,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
    )
