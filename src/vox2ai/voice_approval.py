"""Interpret a spoken yes or no. Anything unclear is not consent."""

from __future__ import annotations

import re
import unicodedata

# One pattern per meaning, matched against whole words without accents.
_NO = re.compile(
    r"nao|no|nunca|cancel(?:a|ar|e)|pare|parar|negativo|negado|nego|don't|dont|stop|deny"
)
_YES = re.compile(
    r"sim|pode|confirm(?:o|ar|ado|ed)?|autoriz(?:o|ado)|aprov(?:o|ado)|yes|yeah|yep|approved?"
)
_FILLER = re.compile(
    r"continuar|prosseguir|seguir|fazer|executar|mandar|ir|isso|com|certeza|claro|ok|okay"
    r"|por|favor|eu|e|a|acao|go|ahead|please|do|it|i|sure"
)


def parse_reply(text: str) -> bool | None:
    """Return True or False for a clear short answer, otherwise None."""
    plain = unicodedata.normalize("NFKD", text.lower())
    words = re.findall(r"[a-z']+", "".join(c for c in plain if not unicodedata.combining(c)))
    if any(_NO.fullmatch(word) for word in words):
        return False
    if (
        0 < len(words) <= 6
        and any(_YES.fullmatch(word) for word in words)
        and all(_YES.fullmatch(word) or _FILLER.fullmatch(word) for word in words)
    ):
        return True
    return None


# What to say for tools that have no description of their own.
_ACTIONS = {
    "write_file": ("gravar o arquivo {}", "write the file {}"),
    "read_file": ("ler o arquivo {}", "read the file {}"),
    "open_target": ("abrir {}", "open {}"),
}


def describe(tool: str, spoken: str, command: str, language: str) -> str:
    """Say in a few words what is about to happen. The card on screen has the details."""
    portuguese = language.lower().startswith("pt")
    if spoken:
        return spoken
    if tool in _ACTIONS:
        target = command.partition(" ")[2].rstrip("/").rpartition("/")[2]
        return _ACTIONS[tool][0 if portuguese else 1].format(target)
    if tool in {"remember", "remind", "windows", "controls"}:
        return "fazer o que está na tela" if portuguese else "do what is on the screen"
    if len(command) <= 40:
        return f"{'executar' if portuguese else 'run'} {command}"
    return "executar o que está na tela" if portuguese else "do what is on the screen"


def caution(risky: str, language: str) -> str:
    """Add what vox2ai itself found, since the description comes from the model."""
    if language.lower().startswith("pt"):
        return f"O comando usa {risky}." if risky else "Confira o comando na tela."
    return f"The command uses {risky}." if risky else "Check the command on screen."


def question(action: str, language: str, *, warning: str = "", retry: bool = False) -> str:
    """Build the question read aloud before a risky action. Short, because the user waits."""
    action = " ".join(action.split()).rstrip(".?!")[:120]
    if language.lower().startswith("pt"):
        if retry:
            return "Não entendi. Diga: sim, pode continuar. Ou diga: não."
        return f"Posso {action}? " + (f"{warning} " if warning else "") + "Sim ou não?"
    if retry:
        return "I didn't catch that. Say: yes, go ahead. Or say: no."
    return f"May I {action}? " + (f"{warning} " if warning else "") + "Yes or no?"
