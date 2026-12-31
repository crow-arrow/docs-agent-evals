"""The two tools of the search mode. Both only read the loaded documents.

search_docs finds sections by their words, read_section returns the text of one section. A section
is a level 2 heading with everything below it. Its id is "file.md#Heading". A second heading with
the same name gets " (2)", and a very long section is cut into parts: "file.md#Heading [part 2]".
"""

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

MAX_RESULTS = 6
MAX_SECTION_LENGTH = 8000
EXCERPT_LENGTH = 160
HEADING_WEIGHT = 3
STOP_WORDS_TEXT = """
a an and are as at be by can did do does for from has have how i in is it of on or that the this to
was what when where which who why with you your
"""
STOP_WORDS = frozenset(STOP_WORDS_TEXT.split())
PART = re.compile(r" \[part (\d+)\]$")

DEFINITIONS = [
    {
        "name": "search_docs",
        "description": (
            "Finds the sections of the documents that contain the words of the query. Returns the "
            "id of each section, best match first, with one matching line. The search matches "
            "words, not meaning. When it finds little, try other words, and also words in the "
            "language of the documents."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "A few key words"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_section",
        "description": (
            "Returns the full text of one section. A search result shows only one line, so read a "
            "section before you use it in an answer."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "description": "A section id exactly as search_docs returns it",
                }
            },
            "required": ["section"],
            "additionalProperties": False,
        },
    },
]


class ToolError(Exception):
    """The call was wrong. The message goes back to the model, so it can correct the call."""


@dataclass(frozen=True)
class Section:
    id: str
    heading: str
    text: str


def title_of(name: str, text: str) -> str:
    """The title in the front matter, or the first level 1 heading, or the file name."""
    front_matter = re.match(r"---\n(.*?)\n---(?:\n|$)", text, re.DOTALL)
    if front_matter:
        title = re.search(r"^title:\s*(.+)$", front_matter[1], re.MULTILINE)
        if title:
            return title[1].strip().strip("\"'")
    for line, in_code in _lines(text):
        if not in_code and line.startswith("# "):
            return _heading(line)
    return name


def split_sections(name: str, text: str) -> list[Section]:
    """Split one document at its level 2 headings. The text before the first is a section too."""
    title = title_of(name, text)
    chunks: list[tuple[str, list[str]]] = [(title, [])]
    for line, in_code in _lines(text):
        if not in_code and line.startswith("## "):
            chunks.append((_heading(line) or title, []))
        chunks[-1][1].append(line)

    sections = []
    used: set[str] = set()
    for heading, lines in chunks:
        body = "\n".join(lines).strip()
        if not body:
            continue
        label, number = heading, 1
        while label in used:
            number += 1
            label = f"{heading} ({number})"
        used.add(label)
        for part, piece in enumerate(_pieces(body), 1):
            suffix = f" [part {part}]" if part > 1 else ""
            sections.append(Section(f"{name}#{label}{suffix}", heading, piece))
    return sections


def without_part(section_id: str) -> str:
    return PART.sub("", section_id)


def words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(char for char in text if not unicodedata.combining(char))
    return [stem(word) for word in re.findall(r"\w+", text) if word not in STOP_WORDS]


def stem(word: str) -> str:
    """Good enough to match "backups" with "backup" and "deployed" with "deploy"."""
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word.removesuffix(ending)
    return word


class DocumentTools:
    def __init__(self, documents: dict[str, str]):
        self.sections = {
            section.id: section
            for name, text in documents.items()
            for section in split_sections(name, text)
        }
        self.counts = {
            section.id: Counter(words(section.text) + words(section.heading) * HEADING_WEIGHT)
            for section in self.sections.values()
        }
        self.sections_with = Counter(word for counts in self.counts.values() for word in counts)
        total = sum(counts.total() for counts in self.counts.values())
        self.average_length = max(total / len(self.counts), 1)

    def run(self, name: str, arguments: dict) -> str:
        if name == "search_docs" and isinstance(arguments.get("query"), str):
            return self.search_docs(arguments["query"])
        if name == "read_section" and isinstance(arguments.get("section"), str):
            return self.read_section(arguments["section"])
        raise ToolError(f"Unknown tool or wrong arguments: {name} {arguments}")

    def search_docs(self, query: str) -> str:
        terms = set(words(query))
        if not terms:
            raise ToolError("The query has no words to search for.")
        scores = {section_id: self._score(terms, section_id) for section_id in self.sections}
        best = sorted((id for id in scores if scores[id] > 0), key=lambda id: -scores[id])
        if not best:
            return "No section contains these words. Try other words."
        return "\n".join(
            f"{section_id}\n    {self._excerpt(terms, section_id)}"
            for section_id in best[:MAX_RESULTS]
        )

    def read_section(self, section_id: str) -> str:
        if section_id in self.sections:
            text = self.sections[section_id].text
            following = self._next_part(section_id)
            return f"{text}\n\n[This section goes on in {following}]" if following else text
        name = section_id.partition("#")[0]
        same_file = [id for id in self.sections if id.startswith(f"{name}#")]
        if same_file:
            raise ToolError("No such section. This file has: " + "; ".join(same_file[:50]))
        raise ToolError("No such document. Use an id that search_docs returned.")

    def _next_part(self, section_id: str) -> str | None:
        found = PART.search(section_id)
        number = int(found[1]) if found else 1
        following = f"{without_part(section_id)} [part {number + 1}]"
        return following if following in self.sections else None

    def _score(self, terms: set[str], section_id: str) -> float:
        """BM25: rare words count more, and a long section gets no advantage from its length."""
        counts = self.counts[section_id]
        length = 0.25 + 0.75 * counts.total() / self.average_length
        score = 0.0
        for term in terms:
            if counts[term]:
                having = self.sections_with[term]
                rarity = math.log(1 + (len(self.counts) - having + 0.5) / (having + 0.5))
                score += rarity * counts[term] * 2.5 / (counts[term] + 1.5 * length)
        return score

    def _excerpt(self, terms: set[str], section_id: str) -> str:
        lines = [line.strip() for line in self.sections[section_id].text.splitlines()]
        best = max(lines, key=lambda line: len(terms & set(words(line))))
        return best if len(best) <= EXCERPT_LENGTH else best[:EXCERPT_LENGTH] + "…"


def _heading(line: str) -> str:
    return line.lstrip("#").strip().rstrip("#").strip()


def _lines(text: str):
    """Every line with a mark that says whether it belongs to a code block."""
    fence = None
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if fence is None and marker in ("```", "~~~"):
            fence = marker
            yield line, True
        elif fence is not None:
            yield line, True
            if marker == fence:
                fence = None
        else:
            yield line, False


def _pieces(text: str) -> list[str]:
    """Cut a long text between paragraphs, or between lines or characters when it has none."""
    pieces = []
    while len(text) > MAX_SECTION_LENGTH:
        window = text[:MAX_SECTION_LENGTH]
        cut = max(window.rfind("\n\n"), 0) or max(window.rfind("\n"), 0) or MAX_SECTION_LENGTH
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    return [piece for piece in (*pieces, text) if piece]
