"""Interpret a spoken yes or no. Anything unclear is not consent."""

from __future__ import annotations

import re
import unicodedata

# One pattern per meaning, matched against whole words without accents.
_NO = re.compile(r"nao|no|nunca|cancel(?:a|ar|e)|pare|negativo|negado|nego|don't|dont|stop|deny")
_YES = re.compile(
    r"sim|confirm(?:o|ar|ado|ed)?|autoriz(?:o|ado)|aprov(?:o|ado)|yes|yeah|yep|approved?"
)
_FILLER = re.compile(
    r"pode|continuar|prosseguir|seguir|fazer|executar|mandar|ir|isso|com|certeza|claro|ok|okay"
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


def question(action: str, language: str, *, retry: bool = False) -> str:
    """Build the question read aloud before a risky action.

    It asks for a phrase because Whisper often mishears a lone "sim".
    """
    action = " ".join(action.split())[:160]
    if language.lower().startswith("pt"):
        start = "Não entendi." if retry else f"Preciso da sua confirmação para: {action}."
        return f"{start} Diga: sim, pode continuar. Ou diga: não."
    start = "I didn't catch that." if retry else f"I need your confirmation for: {action}."
    return f"{start} Say: yes, go ahead. Or say: no."
