"""Recognize shell commands that can only read, however they are combined.

Automatic mode asks about anything it cannot understand. That also stopped harmless checks,
such as a loop that reads the battery files. This parser covers a small part of the shell
language. It answers False for everything else, so the user is asked as before.
"""

from __future__ import annotations

import re

_READERS = frozenset(
    {
        *("awk", "basename", "cat", "cmp", "column", "comm", "cut", "date", "df", "diff"),
        *("dirname", "du", "echo", "egrep", "false", "file", "find", "free", "grep", "gsettings"),
        *("head", "hostname", "id", "iostat", "journalctl", "jq", "ls", "lsblk"),
        *("lscpu", "lsmod", "lspci", "lsusb", "md5sum", "nl", "nproc"),
        *("pgrep", "printf", "ps", "pwd", "readlink", "realpath", "seq", "sensors", "sha256sum"),
        *("sleep", "sort", "stat", "tail", "test", "tr", "tree", "true", "uname", "uniq"),
        *("uptime", "upower", "wc", "which", "whoami", "wpctl", "xdg-user-dir", "["),
    }
)
_BEFORE = {"do", "then", "else", "if", "elif", "while", "until", "!", "{", "time"}
_ALONE = {"done", "fi", "}", "break", "continue"}
_UNSAFE_NAMES = re.compile(r"(?:PATH|IFS|ENV|BASH_ENV|PS4|SHELLOPTS|LD_\w+)\+?=")
# Options that make these readers write files, run programs, or change the system.
_UNSAFE_ARGUMENTS = {
    "awk": r".*(?:system|getline|\||@|print[^;}]*>|close\s*\(|\0).*|-[iflE].*|--.*",
    "date": r"-s.*|--s.*|\d+",
    "file": r"-C.*|--compile",
    "find": r"-(?:delete|exec|execdir|ok|okdir|fprint\w*|fls)",
    "gsettings": r"set|reset.*|monitor",
    "hostname": r"[^-].*|-[FbB].*|--(?:file|boot).*",
    "journalctl": r"--(?:rotate|vacuum|flush|sync|relinquish|smart|setup|update|cursor-file).*",
    "sort": r"-\w*[oT].*|--.*",
    "tree": r"-\w*o.*|--output.*",
    "uniq": r"[^-].*",
    "wpctl": r"set-.*|clear.*|settings",
}
_SUBSTITUTED = "\0"  # Marks text that is only known when the command runs.


class _UnknownError(Exception):
    """The command uses something this parser does not cover."""


def _closing(text: str, start: int) -> int:
    """Return the index of the parenthesis that closes a substitution opened before *start*."""
    depth, quote, i = 1, "", start
    while i < len(text):
        char = text[i]
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "\\":
            i += 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return i
        i += 1
    raise _UnknownError


def _commands(text: str) -> list[list[str]]:
    """Split *text* into simple commands, including those inside substitutions."""
    found: list[list[str]] = []
    words: list[str] = []
    word: str | None = None
    quote, i = "", 0

    def end_word() -> None:
        nonlocal word
        if word is not None:
            words.append(word)
        word = None

    def end_command() -> None:
        nonlocal words
        end_word()
        if words:
            found.append(words)
        words = []

    while i < len(text):
        char = text[i]
        if quote == "'":
            if char == "'":
                quote = ""
            else:
                word = (word or "") + char
        elif char == "\\":
            i += 1
            if i >= len(text) or text[i] == "\n":
                raise _UnknownError
            word = (word or "") + ("\\" if quote and text[i] not in '$`"\\' else "") + text[i]
        elif char == "`" or text.startswith(("<<", "<(", "$((", "$[", "$'", '$"'), i):
            raise _UnknownError
        elif text.startswith("$(", i):
            end = _closing(text, i + 2)
            found.extend(_commands(text[i + 2 : end]))
            word = (word or "") + _SUBSTITUTED
            i = end
        elif char == "$":
            word = (word or "") + _SUBSTITUTED
            if text.startswith("${", i):
                end = text.find("}", i)
                if end < 0 or not re.fullmatch(r"\$\{\w+(?:[#%]{1,2}[\w/.*-]*)?", text[i:end]):
                    raise _UnknownError
                i = end
        elif quote:
            if char == quote:
                quote = ""
            else:
                word = (word or "") + char
        elif char in "'\"":
            quote = char
            word = word or ""
        elif char in " \t":
            end_word()
        elif char in ";&|\n":
            end_command()
        elif char in "()>" or (char == "#" and word is None):
            raise _UnknownError
        elif char == "<":
            end_word()
        else:
            word = (word or "") + char
        i += 1
    if quote:
        raise _UnknownError
    end_command()
    return found


def _only_reads(words: list[str]) -> bool:
    while words and words[0] in _BEFORE:
        words = words[1:]
    if not words or (words[0] in _ALONE and len(words) == 1):
        return True
    if words[0] == "for":
        return len(words) > 2 and words[2] == "in" and not _UNSAFE_NAMES.match(f"{words[1]}=")
    if re.match(r"\w+\+?=", words[0]):
        # Variables on their own. Before a command they could change what it does.
        return all(re.match(r"\w+\+?=", w) and not _UNSAFE_NAMES.match(w) for w in words)
    if any("$(" in word or "`" in word for word in words):
        return False  # Quoted, but some programs evaluate it again.
    name = words[0].removeprefix("/usr/bin/").removeprefix("/bin/")
    arguments = words[1:]
    if name == "xargs":
        while arguments and re.fullmatch(r"-[0rtx]|-[nPLI]?\d*|-I?\{\}|\d+|\{\}", arguments[0]):
            arguments = arguments[1:]
        # xargs adds arguments that cannot be checked, so allow only readers without exceptions.
        return bool(arguments) and arguments[0] in _READERS - _UNSAFE_ARGUMENTS.keys()
    if name not in _READERS:
        return False
    unsafe = _UNSAFE_ARGUMENTS.get(name)
    if unsafe is None:
        return True
    if name == "uniq":
        return not any(re.fullmatch(unsafe, a) for a in arguments)
    return not any(
        re.fullmatch(unsafe, a, re.DOTALL) or (a.startswith(_SUBSTITUTED) and name != "date")
        for a in arguments
    )


def is_only_reading(command: str) -> bool:
    """Return True only when every part of *command* is a known program that just reads."""
    harmless = re.sub(r"(?<!\S)(?:\d?>&\d|[12&]?>{1,2}\s*/dev/null)(?=[\s;|&)]|$)", " ", command)
    try:
        commands = _commands(harmless)
        return bool(commands) and all(map(_only_reads, commands))
    except _UnknownError:
        return False
