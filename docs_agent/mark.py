"""Marks the free-text answers of one run by hand.

The marks go to marks.jsonl next to the results, which are never changed. Mark before you look at
the marks of the judge.
"""

from pathlib import Path

from docs_agent.questions import append_jsonl, read_jsonl
from docs_agent.summary import format_summary, refresh_summary


def ask(prompt: str) -> bool:
    while True:
        reply = input(f"{prompt} [y/n] ").strip().casefold()
        if reply in ("y", "n"):
            return reply == "y"


def newest_run(folder: Path) -> Path | None:
    return max((path.parent for path in folder.glob("*/results.jsonl")), default=None)


def mark_run(run_dir: Path, cases: dict, redo: str | None = None) -> dict:
    marks_file = run_dir / "marks.jsonl"
    rows = read_jsonl(run_dir / "results.jsonl")
    done = {mark["id"] for mark in read_jsonl(marks_file) if str(mark["id"]) != redo}

    for row in rows:
        if row["correct"] is not None or row["id"] in done:
            continue
        if not cases.get(row["id"], {}).get("facts"):
            print(f"Question {row['id']} is no longer in the question sets.")
            continue
        for turn in cases[row["id"]].get("history", []):
            print(f"\nEarlier: {turn['question']}\n{turn['answer']}")
        print(f"\n{'=' * 72}\n{row['id']}. {row['question']}\n\n{row['answer']}\n")
        facts = [
            {"fact": fact, "present": ask(f"States: {fact}?")} for fact in cases[row["id"]]["facts"]
        ]
        contradicts = ask("Does it contradict any of these facts?")
        append_jsonl(
            marks_file,
            {
                "id": row["id"],
                "correct": all(fact["present"] for fact in facts) and not contradicts,
                "facts": facts,
                "contradicts": contradicts,
            },
        )

    return refresh_summary(run_dir, cases)


def mark(run_dir: Path, cases: dict, redo: str | None = None) -> None:
    rows = read_jsonl(run_dir / "results.jsonl")
    if redo is not None and redo not in {str(row["id"]) for row in rows if row["correct"] is None}:
        raise SystemExit(f"Question {redo} is not marked by hand in this run.")
    print(f"Run: {run_dir.name}")
    try:
        summary = mark_run(run_dir, cases, redo)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. The finished marks are saved; run the command again to go on.")
        return
    print("\n" + format_summary(summary))
