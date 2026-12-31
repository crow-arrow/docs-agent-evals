"""Loads the test questions and finds mistakes in them before a run costs money."""

import json
from pathlib import Path

from docs_agent.config import Config
from docs_agent.grade import DIRECT, FREE_TEXT, LANGUAGES, NOT_IN_DOCUMENTS
from docs_agent.tools import DocumentTools, without_part

TYPES = (DIRECT, FREE_TEXT, NOT_IN_DOCUMENTS)
KEYS = {
    *("id", "type", "question", "accepted", "facts", "sources", "history"),
    *("language", "max_words", "more_detail"),
}


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise SystemExit(f"{path}, line {number}: {error}") from None
        if not isinstance(row, dict):
            raise SystemExit(f"{path}, line {number}: not a JSON object")
        rows.append(row)
    return rows


def append_jsonl(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_set(config: Config, name: str) -> list[dict]:
    if name not in config.question_sets:
        known = ", ".join(config.question_sets) or "none"
        raise SystemExit(f"No question set {name} in [questions]. Known: {known}")
    file = config.question_sets[name]
    cases = read_jsonl(file)
    if not cases:
        raise SystemExit(f"No questions in {file}")
    return cases


def all_cases(config: Config) -> dict:
    return {
        case["id"]: case
        for file in config.question_sets.values()
        for case in read_jsonl(file)
        if "id" in case
    }


def find_mistakes(config: Config, documents: dict[str, str]) -> list[str]:
    """Every mistake in the question sets and in the prepared answers for the judge."""
    sections = {without_part(section_id) for section_id in DocumentTools(documents).sections}
    mistakes = []
    seen = set()
    for name, file in config.question_sets.items():
        if not file.is_file():
            mistakes.append(f"{name}: no file {file}")
        for number, case in enumerate(read_jsonl(file), 1):
            where = f"{name}, question {case.get('id', f'in line {number}')}"
            mistakes += [f"{where}: {text}" for text in _case_mistakes(case, sections)]
            if case.get("id") in seen:
                mistakes.append(f"{where}: this id is used twice")
            seen.add(case.get("id"))
    if config.controls_file:
        cases = all_cases(config)
        for control in read_jsonl(config.controls_file):
            where = f"judge controls, {control.get('control', 'without a name')}"
            if not {"control", "question_id", "answer", "correct"} <= control.keys():
                mistakes.append(f"{where}: needs control, question_id, answer and correct")
            elif cases.get(control["question_id"], {}).get("type") != FREE_TEXT:
                mistakes.append(f"{where}: {control['question_id']} is not a free_text question")
    return mistakes + _tone_control_mistakes(config)


def _tone_control_mistakes(config: Config) -> list[str]:
    mistakes = []
    for control in read_jsonl(config.tone_controls_file) if config.tone_controls_file else []:
        where = f"tone controls, {control.get('control', 'without a name')}"
        if not {"control", "question", "answer", "fits"} <= control.keys():
            mistakes.append(f"{where}: needs control, question, answer and fits")
        elif not (control.get("tone") or config.tone):
            mistakes.append(f"{where}: needs a tone, because [agent] has none")
    return mistakes


def _case_mistakes(case: dict, sections: set[str]) -> list[str]:
    mistakes = []
    unknown = set(case) - KEYS
    if unknown:
        mistakes.append(f"unknown key {', '.join(sorted(unknown))}")
    if not isinstance(case.get("id"), (int, str)):
        mistakes.append("needs an id, a number or a text")
    if not case.get("question"):
        mistakes.append("needs a question")
    kind = case.get("type")
    if kind not in TYPES:
        return [*mistakes, f"type must be one of {', '.join(TYPES)}"]
    for key, owner in (("accepted", DIRECT), ("facts", FREE_TEXT)):
        if kind == owner and not _is_list_of_text(case.get(key)):
            mistakes.append(f"{owner} needs {key}, a list of texts")
        if kind != owner and key in case:
            mistakes.append(f"{key} belongs only to {owner}")
    if kind == NOT_IN_DOCUMENTS and case.get("sources"):
        mistakes.append("a question without an answer has no sources")
    for source in case.get("sources", []):
        if without_part(source) not in sections:
            mistakes.append(f"no section {source}")
    if "language" in case and case["language"] not in LANGUAGES:
        mistakes.append(f"language can be {', '.join(LANGUAGES)}")
    history = case.get("history", [])
    needed = {"question", "answer"}
    if not all(isinstance(turn, dict) and needed <= turn.keys() for turn in history):
        mistakes.append("every turn of history needs question and answer")
    if case.get("more_detail") and not history:
        mistakes.append("more_detail needs a history")
    return mistakes


def _is_list_of_text(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, str) for item in value)
