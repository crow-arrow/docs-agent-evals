"""Marks answers with code alone. Free-text answers stay open for a person or the judge."""

import re
import unicodedata

from docs_agent.tools import without_part

DIRECT = "direct"
FREE_TEXT = "free_text"
NOT_IN_DOCUMENTS = "not_in_documents"
LANGUAGES = ("en", "de")


def normalize(text: str) -> str:
    """Ignore case, accents, punctuation, extra spaces and the kind of dash."""
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", text)
    text = re.sub(r"[^\w\s%-]", " ", text)
    return " ".join(text.split())


def says_no(short_answer: str) -> bool:
    """A "no" with a reason, such as "No, only Linux" or "No (in memory)".

    There is no such rule for "yes": a condition after it can change the answer.
    """
    plain = re.match(r"\s*no\s*[,.;:(\u2013\u2014]", short_answer, re.IGNORECASE)
    return bool(plain) and not {"but", "yes"} & set(normalize(short_answer).split())


def grade(case: dict, short_answer: str, found_in_documents: bool) -> bool | None:
    """True or false, or None when a person has to mark the answer."""
    if case["type"] == NOT_IN_DOCUMENTS:
        return not found_in_documents
    if not found_in_documents:
        return False
    if case["type"] == DIRECT:
        accepted = {normalize(form) for form in case["accepted"]}
        if "no" in accepted and says_no(short_answer):
            return True
        return normalize(short_answer) in accepted
    return None


GERMAN = frozenset(
    "der das den dem ein eine einen und ist sind nicht kein keine von zu zum zur mit für auf bei "
    "im aus auch sich wird wurde hat ich nur oder über nach seit ab als".split()
)
ENGLISH = frozenset(
    "the a an and is are not of to with for on at by from it its has have this that but only or "
    "they their i be been would".split()
)


def is_not_latin(char: str) -> bool:
    return char.isalpha() and "LATIN" not in unicodedata.name(char, "")


def is_in_language(text: str, language: str) -> bool:
    """True when no sentence is in another language."""
    for sentence in re.split(r"(?<=[.!?:])\s+|\n", text):
        words = re.findall(r"\w+", sentence.casefold())
        found = {
            "en": sum(word in ENGLISH for word in words),
            "de": sum(word in GERMAN for word in words),
            "other script": sum(any(map(is_not_latin, word)) for word in words),
        }
        if max(found.values()) > found[language]:
            return False
    return True


def right_length(case: dict, answer: str) -> bool:
    """At most `max_words`. An answer to "tell me more" must also be longer than the one before."""
    words = len(answer.split())
    if case.get("more_detail") and words <= len(case["history"][-1]["answer"].split()):
        return False
    return words <= case.get("max_words", words)


def grade_tool_calls(case: dict, tool_calls: list[dict]) -> bool | None:
    """Did the agent open a section that holds the answer, without a wrong call on the way?

    None when the question names no section.
    """
    if not case.get("sources"):
        return None
    opened = {
        without_part(str(call["input"].get("section")))
        for call in tool_calls
        if call["tool"] == "read_section"
    }
    expected = {without_part(source) for source in case["sources"]}
    return bool(opened & expected) and not any(call["error"] for call in tool_calls)
