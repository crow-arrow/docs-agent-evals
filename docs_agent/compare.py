"""Shows the runs side by side, oldest first."""

import json
from pathlib import Path
from statistics import median

from docs_agent.questions import read_jsonl
from docs_agent.summary import cached_share

HEADER = (
    *("Set", "Model", "Mode", "Effort", "Rules", "Correct", "To mark", "Tone", "Right section"),
    *("Errors", "Words", "Longest", "Cached", "Time", "Cost"),
)


def table_row(run_dir: Path) -> tuple[str, ...]:
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    rows = read_jsonl(run_dir / "results.jsonl")
    words = [len(row["answer"].split()) for row in rows]
    share = cached_share(rows)
    accuracy = summary["accuracy"]
    correct = f"{accuracy['correct']} of {accuracy['of']}"
    if summary.get("regraded"):
        correct += f" ({len(summary['regraded'])} regraded)"
    seconds = summary["seconds_median"]
    sections = summary["correct_tool_calls"]
    tone = summary.get("right_tone", {"of": 0})
    return (
        summary["set"],
        summary["model"],
        summary["mode"],
        summary["effort"],
        summary["rules"],
        correct,
        str(summary["to_mark_by_hand"]),
        f"{tone['count']} of {tone['of']}" if tone["of"] else "-",
        f"{sections['count']} of {sections['of']}" if sections["of"] else "-",
        str(summary["errors"]),
        f"{median(words):.0f}" if words else "-",
        str(max(words)) if words else "-",
        f"{share:.0%}" if share else "-",
        f"{seconds} s" if seconds is not None else "-",
        f"${summary['agent_cost_usd']:.4f}",
    )


def format_table(rows: list[tuple[str, ...]]) -> str:
    lines = [HEADER, *rows]
    widths = [max(len(line[column]) for line in lines) for column in range(len(HEADER))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in lines
    )


def compare(folder: Path) -> None:
    runs = sorted(path.parent for path in folder.glob("*/summary.json"))
    if not runs:
        raise SystemExit(f"No runs in {folder}")
    print(format_table([table_row(run_dir) for run_dir in runs]))
    print(
        "Words and time are medians per answer. Longest is the longest answer in words. "
        "Cached is the share of the prompt that came from the cache."
    )
