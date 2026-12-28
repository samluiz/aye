"""Texts shown to the user, in the language of the interface.

The code, the logs and the AI model use English. ``T`` keeps the English text usable as a
normal string and remembers how it was built, so ``shown`` can translate it at the last moment.
The translations are in ``po/``. Run ``scripts/update_translations.sh`` after changing a text.
"""

from __future__ import annotations

import gettext
import os
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import BeforeValidator

_LOCALE = Path(__file__).with_name("locale")
_CATALOGS = {"pt": "pt_BR"}
_language = "en"


class T(str):
    """An English text that can be translated. Its placeholders may hold other ``T`` texts."""

    template: str
    values: dict[str, Any]

    def __new__(cls, template: str, **values: Any) -> T:
        text = super().__new__(cls, template.format(**values) if values else template)
        text.template = template
        text.values = values
        return text

    def __str__(self) -> str:
        return self  # str() would drop the template, for example in str(exception).


def supported(language: str) -> str:
    """Return the closest language that has translations."""
    return "pt" if language.lower().startswith("pt") else "en"


def system_language(environment: Mapping[str, str] = os.environ) -> str:
    """Return the language of the session, following the order gettext uses."""
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if value := environment.get(name):
            break
    else:
        return "en"
    if value.partition(".")[0] in {"C", "POSIX"}:
        return "en"
    for choice in [*environment.get("LANGUAGE", "").split(":"), value]:
        if choice[:2].lower() in {"pt", "en"}:
            return supported(choice)
    return "en"


def set_language(language: str) -> None:
    """Choose the language of the interface. Speech and replies have their own."""
    global _language
    _language = supported(language)


def interface_language() -> str:
    return _language


@cache
def _catalog(language: str) -> gettext.NullTranslations:
    if language not in _CATALOGS:
        return gettext.NullTranslations()
    # Without the file the texts stay in English, which is better than no message at all.
    return gettext.translation("aye", _LOCALE, [_CATALOGS[language]], fallback=True)


def shown(text: Any, language: str | None = None) -> str:
    """Translate a ``T``, or an exception made with one. Other texts stay as they are."""
    if isinstance(text, BaseException):
        text = str(text)
    if not isinstance(text, T):
        return str(text)
    chosen = _language if language is None else supported(language)
    template = _catalog(chosen).gettext(text.template) if text.template else ""
    if not text.values:
        return template
    values = {
        name: shown(value, chosen) if isinstance(value, (T, BaseException)) else value
        for name, value in text.values.items()
    }
    return template.format(**values)


Shown = Annotated[
    str, BeforeValidator(lambda value: shown(value) if isinstance(value, T) else value)
]
