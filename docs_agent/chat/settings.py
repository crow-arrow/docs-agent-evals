"""Reads the [chat] part of docs-agent.toml: the look, the texts and the limits of the chat."""

import json
import re
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

THEMES = ("auto", "light", "dark")
POSITIONS = ("right", "left")
FALLBACK_LANGUAGE = "en"
DEFAULT_TEXTS = json.loads(Path(__file__).with_name("texts.json").read_text(encoding="utf-8"))
TEXT_KEYS = set(DEFAULT_TEXTS[FALLBACK_LANGUAGE])

SITE = re.compile(r"https?://(\*\.)?[a-z0-9-]+(\.[a-z0-9-]+)*(:\d+)?")
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
LINK = re.compile(r"https?://\S+")


@dataclass(frozen=True)
class ChatSettings:
    sites: tuple[str, ...] = ()
    accent: str = "#2563eb"
    theme: str = "auto"
    position: str = "right"
    languages: tuple[str, ...] = (FALLBACK_LANGUAGE,)
    privacy_url: str = ""
    visitor_questions: int = 30
    day_questions: int = 200
    database: str = "chat-limits.sqlite"
    visitor_ip_header: str = ""
    texts: dict = field(default_factory=dict)

    @property
    def text_on_accent(self) -> str:
        """Black or white, whichever is easier to read on the accent colour."""
        channels = [int(self.accent[start : start + 2], 16) / 255 for start in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
        return "#000000" if (luminance + 0.05) ** 2 > 1.05 * 0.05 else "#ffffff"

    def public(self) -> dict:
        """Everything that the browser needs. The limits and the database stay on the server."""
        names = ("accent", "theme", "position", "languages", "privacy_url", "texts")
        return {name: getattr(self, name) for name in names} | {"on_accent": self.text_on_accent}


def load_chat_settings(data: dict) -> ChatSettings:
    known = {item.name: item for item in fields(ChatSettings)}
    for name, value in data.items():
        if name not in known:
            _stop(f"unknown setting {name}. Known: {', '.join(known)}")
        kind = {"sites": list, "languages": list}.get(name, known[name].type)
        if not isinstance(value, kind) or isinstance(value, bool):
            _stop(f"{name} must be a {'text' if kind is str else kind.__name__}")
    texts = data.get("texts", {})
    settings = ChatSettings(
        **data
        | {
            "sites": tuple(data.get("sites", ())),
            "languages": tuple(data.get("languages", ())) or tuple(texts) or (FALLBACK_LANGUAGE,),
        }
    )
    _check(settings)
    merged = {name: _texts(name, texts.get(name, {})) for name in settings.languages}
    return replace(settings, texts=merged)


def _check(settings: ChatSettings) -> None:
    for site in settings.sites:
        if not isinstance(site, str) or not SITE.fullmatch(site):
            _stop(f"{site!r} in sites must look like https://www.example.com, without a path")
    for language in settings.languages:
        if not isinstance(language, str) or not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]+)?", language):
            _stop(f"{language!r} in languages must be a code such as en")
    unused = set(settings.texts) - set(settings.languages)
    if unused:
        _stop(f"texts for {', '.join(sorted(unused))}, but languages does not have it")
    if not COLOUR.fullmatch(settings.accent):
        _stop("accent must be a colour such as #2563eb")
    if settings.theme not in THEMES:
        _stop(f"theme must be one of {', '.join(THEMES)}")
    if settings.position not in POSITIONS:
        _stop(f"position must be one of {', '.join(POSITIONS)}")
    if settings.privacy_url and not LINK.fullmatch(settings.privacy_url):
        _stop("privacy_url must start with https://")
    if settings.visitor_questions < 1 or settings.day_questions < 1:
        _stop("visitor_questions and day_questions must be at least 1")


def _texts(language: str, own: dict) -> dict:
    if not isinstance(own, dict):
        _stop(f"texts.{language} must be a table")
    own = dict(own)
    questions = own.pop("questions", [])
    unknown = set(own) - TEXT_KEYS
    if unknown:
        _stop(f"unknown text in texts.{language}: {', '.join(sorted(unknown))}")
    if not all(isinstance(text, str) for text in own.values()):
        _stop(f"every text in texts.{language} must be a string")
    if not isinstance(questions, list) or not all(_is_question(item) for item in questions):
        example = '{label = "...", question = "..."}'
        _stop(f"questions in texts.{language} must be a list of {example}")
    defaults = DEFAULT_TEXTS[FALLBACK_LANGUAGE] | DEFAULT_TEXTS.get(language, {})
    return defaults | own | {"questions": questions}


def _is_question(item) -> bool:
    return (
        isinstance(item, dict)
        and set(item) == {"label", "question"}
        and all(isinstance(text, str) and text.strip() for text in item.values())
    )


def _stop(message: str):
    raise SystemExit(f"[chat] in docs-agent.toml: {message}")
