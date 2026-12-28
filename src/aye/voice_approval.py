"""Interpret a spoken or typed yes or no. Anything unclear is not consent.

Both languages are always accepted, whatever the interface or the speech setting says.
"""

from __future__ import annotations

import re
import unicodedata

from aye.i18n import T, shown

# One pattern per meaning, matched against whole words without accents. A word that means no in
# either language always wins, such as the Portuguese "no", which only means "in the".
_NO = re.compile(
    r"nao|no|not|nope|nah|never|nunca|cancel(?:a|ar|e)?|pare|parar|negativo|negado|neg(?:o|ar|ue)"
    r"|recus(?:o|ar|e)|rejeit(?:o|ar|e)|don't|dont|stop|deny"
)
_YES = re.compile(
    r"sim|pode|confirm(?:o|ar|ado|ed)?|autoriz(?:o|ar|ado)|aprov(?:o|ar|ado)|permit(?:o|ir|ido)"
    r"|yes|yeah|yep|approved?|allow"
)
_FILLER = re.compile(
    r"continuar|prosseguir|seguir|fazer|executar|mandar|ir|isso|com|certeza|claro|ok|okay"
    r"|por|favor|eu|e|a|acao|go|ahead|please|do|it|i|sure"
)
# Accents and punctuation of a plain answer. Anything else, such as an emoji, may change it.
_ACCENTS = re.compile("[\u0300-\u0303\u0308\u0327]")
_PLAIN = re.compile(r"[\w\s.,!;:'\"-]*")
# The sentence goes on after these, so what was heard is not all of it: "Sim, eu".
_UNFINISHED = re.compile(r"e|a|eu|i|com|por|do|go")


def parse_reply(text: str) -> bool | None:
    """Return True or False for a clear short answer, otherwise None."""
    plain = unicodedata.normalize("NFKD", text.lower().replace("’", "'"))
    plain = _ACCENTS.sub("", plain)
    # Every word counts, in any script, so that nothing around a yes is overlooked.
    words = re.findall(r"[^\W_]+(?:'[^\W_]+)*", plain)
    if any(_NO.fullmatch(word) for word in words):
        return False
    if (
        _PLAIN.fullmatch(plain)  # Not "Sim?", which is how people answer a call.
        and ".." not in plain  # Also what "…" becomes. The person was still thinking.
        and 0 < len(words) <= 6
        and not _UNFINISHED.fullmatch(words[-1])
        and sorted(words) != ["isso", "pode"]  # "Pode isso" is a question, even without the "?".
        and any(_YES.fullmatch(word) for word in words)
        and all(_YES.fullmatch(word) or _FILLER.fullmatch(word) for word in words)
    ):
        return True
    return None


# What to say for tools that have no description of their own.
_ACTIONS = {
    "write_file": T("write the file {name}"),
    "read_file": T("read the file {name}"),
    "open_target": T("open {name}"),
}


def describe(tool: str, spoken: str, command: str, language: str) -> str:
    """Say in a few words what is about to happen. The card on screen has the details."""
    if spoken:
        return spoken
    if tool in _ACTIONS:
        target = command.partition(" ")[2].rstrip("/").rpartition("/")[2]
        return shown(T(_ACTIONS[tool].template, name=target), language)
    if tool in {"remember", "remind", "windows", "controls"}:
        return shown(T("do what is on the screen"), language)
    if len(command) <= 40:
        return shown(T("run {command}", command=command), language)
    return shown(T("run what is on the screen"), language)


def caution(risky: str, language: str) -> str:
    """Add what Aye itself found, since the description comes from the model."""
    if risky:
        return shown(T("The command uses {words}.", words=risky), language)
    return shown(T("Check the command on screen."), language)


def question(action: str, language: str, *, warning: str = "", retry: bool = False) -> str:
    """Build the question read aloud before a risky action. Short, because the user waits."""
    action = " ".join(action.split()).rstrip(".?!")[:120]
    if retry:
        return shown(T("I didn't catch that. Say: yes, go ahead. Or say: no."), language)
    if warning:
        return shown(
            T("May I {action}? {warning} Yes or no?", action=action, warning=warning), language
        )
    return shown(T("May I {action}? Yes or no?", action=action), language)
