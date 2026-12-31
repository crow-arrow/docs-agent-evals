import json
import shutil
from pathlib import Path

import pytest

from docs_agent.cli import main
from docs_agent.config import DEFAULT_TONE, PACKAGE_DIR, load_config, load_documents
from docs_agent.cost import Usage, cost_usd, load_prices
from docs_agent.grade import grade
from docs_agent.questions import all_cases, find_mistakes

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "lanternfish"
TEMPLATE = PACKAGE_DIR / "template" / "docs-agent.toml"
MINIMAL = '[documents]\nfolder = "docs"\n[agent]\nsubject = "X"\n'


def project(tmp_path, config=MINIMAL, **documents):
    (tmp_path / "docs").mkdir()
    for name, text in (documents or {"a": "# A\nText."}).items():
        (tmp_path / "docs" / f"{name}.md").write_text(text, encoding="utf-8")
    file = tmp_path / "docs-agent.toml"
    file.write_text(config, encoding="utf-8")
    return file


def test_the_example_has_no_mistakes():
    config = load_config(EXAMPLE / "docs-agent.toml")
    assert find_mistakes(config, load_documents(config)) == []
    for case in all_cases(config).values():
        assert all(grade(case, form, True) for form in case.get("accepted", []))


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ("[documents]\n", "needs folder"),
        ('[documents]\nfolder = "docs"\n', "needs subject"),
        (MINIMAL + 'modle = "x"\n', "modle"),
        (MINIMAL + "[limit]\n", "limit"),
        (MINIMAL + 'mode = "fast"\n', "mode must be"),
        (MINIMAL + 'effort = "huge"\n', "effort must be"),
        (MINIMAL + 'extra_rules = "one"\n', "list of strings"),
        (MINIMAL + 'rules_file = "none.md"\n', "No file"),
        (MINIMAL + "tone = 3\n", "tone must be a text"),
        (MINIMAL + '[judge]\ncheck_tone = "yes"\n', "true or false"),
        ("[documents\n", "docs-agent.toml"),
    ],
)
def test_a_mistake_in_the_config_is_explained(tmp_path, config, message):
    with pytest.raises(SystemExit, match=message):
        load_config(project(tmp_path, config))


def test_the_tone_has_a_default_and_can_be_changed_or_switched_off(tmp_path):
    file = tmp_path / "docs-agent.toml"
    for text, expected in (("", DEFAULT_TONE), ('tone = ""\n', ""), ('tone = "Dry."\n', "Dry.")):
        file.write_text(MINIMAL + text)
        assert load_config(file).tone == expected
    assert load_config(EXAMPLE / "docs-agent.toml").tone == DEFAULT_TONE
    template = TEMPLATE.read_text()
    assert " ".join(DEFAULT_TONE.split()) in " ".join(template.split())


def test_own_rules_need_a_place_for_the_tone(tmp_path):
    (tmp_path / "own.md").write_text("Answer.")
    file = tmp_path / "docs-agent.toml"
    file.write_text(MINIMAL + 'rules_file = "own.md"\n')
    assert load_config(file).tone == ""
    file.write_text(MINIMAL + 'rules_file = "own.md"\ntone = "Dry."\n')
    with pytest.raises(SystemExit, match="needs {tone}"):
        load_config(file)


def test_documents_are_found_and_excluded(tmp_path):
    file = project(
        tmp_path, MINIMAL.replace("[agent]", 'exclude = ["old/*"]\n[agent]'), a="# A", b=" \n"
    )
    for name in ("old/deep/c.md", ".git/d.md", "node_modules/e.md", "sub/f.txt", "sub/g.png"):
        path = tmp_path / "docs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("text")
    assert list(load_documents(load_config(file))) == ["a.md", "sub/f.txt"]


def test_unusable_folders_are_explained(tmp_path):
    file = project(tmp_path)
    (tmp_path / "docs" / "a.md").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(SystemExit, match="not UTF-8"):
        load_documents(load_config(file))
    (tmp_path / "docs" / "a.md").unlink()
    with pytest.raises(SystemExit, match="No documents"):
        load_documents(load_config(file))
    (tmp_path / "docs").rmdir()
    with pytest.raises(SystemExit, match="No folder"):
        load_documents(load_config(file))


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ({"type": "direct", "accepted": []}, "needs accepted"),
        ({"type": "free_text"}, "needs facts"),
        ({"type": "other"}, "type must be"),
        ({"type": "direct", "accepted": ["x"], "facts": ["y"]}, "facts belongs only"),
        ({"type": "direct", "accepted": ["x"], "sources": ["a.md#B"]}, "no section a.md#B"),
        ({"type": "not_in_documents", "sources": ["a.md#A"]}, "has no sources"),
        ({"type": "not_in_documents", "language": "fr"}, "language can be"),
        ({"type": "not_in_documents", "acepted": []}, "unknown key acepted"),
        ({"type": "not_in_documents", "history": [{"question": "x"}]}, "every turn"),
        ({"type": "not_in_documents", "more_detail": True}, "needs a history"),
        ({"type": "not_in_documents", "id": 1}, "used twice"),
    ],
)
def test_mistakes_in_questions_are_found(tmp_path, case, message):
    config = load_config(project(tmp_path, MINIMAL + '[questions]\nmain = "q.jsonl"\n'))
    good = {"id": 1, "type": "not_in_documents", "question": "?"}
    rows = [good, {"id": 2, "question": "?", **case}]
    (tmp_path / "q.jsonl").write_text("\n".join(map(json.dumps, rows)))
    mistakes = find_mistakes(config, load_documents(config))
    assert len(mistakes) == 1 and message in mistakes[0]


def test_prices():
    haiku = load_prices("claude-haiku-5-5")
    assert cost_usd(Usage(50_000, 1_000_000), haiku) == pytest.approx(0.505)
    assert cost_usd(Usage(0, 0, 10_000, 10_000), haiku) == pytest.approx(0.00135)
    assert cost_usd(Usage(1, 0, 0, 100_000), haiku) == pytest.approx(0.0050005)
    with pytest.raises(SystemExit, match="No price"):
        load_prices("unknown")
    own = {"input": 1, "output": 2, "cache_write": 3, "cache_read": 4}
    assert load_prices("own", {"own": own}) == own
    with pytest.raises(SystemExit, match="cache_read"):
        load_prices("own", {"own": {"input": 1, "output": 2, "cache_write": 3}})


def test_init_creates_a_project_that_passes_the_check(tmp_path, monkeypatch, capsys):
    shutil.copytree(EXAMPLE / "docs", tmp_path / "my docs")
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--docs", "my docs"]) == 0
    assert 'folder = "my docs"' in (tmp_path / "docs-agent.toml").read_text()
    assert main(["check"]) == 0
    assert "5 documents" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="nothing changed"):
        main(["init", "--docs", "my docs"])
