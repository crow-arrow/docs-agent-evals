"""The judge's second check: does an answer have the tone that the settings ask for?

It has its own score. A mark for the tone never changes whether an answer counts as correct. Each
run is judged against the tone that it was asked with, which is saved in its summary.
"""

import hashlib
import json
from pathlib import Path

from docs_agent.questions import read_jsonl

TONE_FILE = "tone.jsonl"

SCHEMA = {
    "type": "object",
    "properties": {
        "quote": {
            "type": "string",
            "description": "The words that go against the description. Empty when there are none.",
        },
        "reason": {"type": "string"},
        "fits": {"type": "boolean"},
    },
    "required": ["quote", "reason", "fits"],
    "additionalProperties": False,
}


def content(tone: str, question: str, answer: str) -> str:
    return (
        f"<tone>\n{tone}\n</tone>\n\n<question>\n{question}\n</question>\n\n"
        f"<answer>\n{answer}\n</answer>"
    )


def version(judge_version: str, tone: str) -> str:
    """Changes with the judge or the tone, so old marks are not reused."""
    return hashlib.sha256(f"{judge_version} {tone}".encode()).hexdigest()[:12]


def tone_of(run_dir: Path) -> str:
    """The tone that this run was asked with. Empty when it had none."""
    file = run_dir / "summary.json"
    if not file.exists():
        return ""
    return json.loads(file.read_text(encoding="utf-8")).get("tone_setting", "")


def open_answers(run_dir: Path, judge_version: str, tone: str) -> list[dict]:
    wanted = version(judge_version, tone)
    done = {
        mark["id"]
        for mark in read_jsonl(run_dir / TONE_FILE)
        if "fits" in mark and mark["judge"] == wanted
    }
    return [row for row in read_jsonl(run_dir / "results.jsonl") if row["id"] not in done]
