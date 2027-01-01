import pytest

from docs_agent.tools import (
    MAX_SECTION_LENGTH,
    DocumentTools,
    ToolError,
    split_sections,
    title_of,
    without_part,
)

DOCUMENT = """# Title

Intro.

## Backups

The server is append-only.

```bash
# a comment
## not a heading
```

### Detail

More.

## Roles

Text.
"""


def test_sections_split_at_level_2_outside_code():
    sections = split_sections("a.md", DOCUMENT)
    assert [section.id for section in sections] == ["a.md#Title", "a.md#Backups", "a.md#Roles"]
    assert "## not a heading" in sections[1].text and "### Detail" in sections[1].text


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("---\ntitle: 'From the front matter'\n---\n# Other", "From the front matter"),
        ("Text\n\n# Heading #\n", "Heading"),
        ("```\n# a comment\n```\nText", "a.md"),
    ],
)
def test_the_title_of_a_document(text, title):
    assert title_of("a.md", text) == title


def test_equal_headings_get_their_own_ids():
    sections = split_sections("a.md", "## Usage\none\n## Usage\ntwo\n## Usage\nthree")
    assert [section.id for section in sections] == [
        "a.md#Usage",
        "a.md#Usage (2)",
        "a.md#Usage (3)",
    ]


@pytest.mark.parametrize("separator", ["\n\n", "\n", ""])
def test_a_long_section_is_cut_without_losing_text(separator):
    text = "## Long\n" + separator.join(f"word{number}" for number in range(5000))
    tools = DocumentTools({"a.md": text})
    ids = list(tools.sections)
    assert len(ids) > 3 and ids[1] == "a.md#Long [part 2]"
    assert all(len(section.text) <= MAX_SECTION_LENGTH for section in tools.sections.values())
    joined = "".join("".join(section.text.split()) for section in tools.sections.values())
    assert joined == "".join(text.split())
    assert "goes on in a.md#Long [part 2]" in tools.read_section(ids[0])
    assert "goes on" not in tools.read_section(ids[-1])
    assert {without_part(section_id) for section_id in ids} == {"a.md#Long"}


def test_search_puts_the_best_section_first():
    tools = DocumentTools(
        {"a.md": DOCUMENT, "β.md": "## Αντίγραφο\nΟ διακομιστής κρατά αντίγραφο."}
    )
    assert tools.search_docs("append-only backup").startswith("a.md#Backups")
    assert tools.search_docs("αντίγραφο").startswith("β.md#Αντίγραφο")


def test_search_without_a_match_and_wrong_calls():
    tools = DocumentTools({"a.md": DOCUMENT})
    assert "No section" in tools.search_docs("salary")
    with pytest.raises(ToolError, match="no words"):
        tools.search_docs("the of")
    with pytest.raises(ToolError, match="a.md#Backups"):
        tools.read_section("a.md#Backup")
    with pytest.raises(ToolError, match="No such document"):
        tools.read_section("../.env")
    with pytest.raises(ToolError, match="wrong arguments"):
        tools.run("read_section", {})
