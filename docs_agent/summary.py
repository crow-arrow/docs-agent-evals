"""Counts the results of one run."""

import json
from pathlib import Path
from statistics import median

from docs_agent.grade import DIRECT, FREE_TEXT, NOT_IN_DOCUMENTS, grade
from docs_agent.questions import read_jsonl
from docs_agent.tone import TONE_FILE


def latest(marks: list[dict]) -> dict:
    return {mark["id"]: mark for mark in marks if "correct" in mark}


def same_facts(mark: dict, case: dict | None) -> bool:
    return case is not None and [fact["fact"] for fact in mark["facts"]] == case.get("facts")


def with_marks(rows: list[dict], by_hand: list[dict], by_judge: list[dict]) -> list[dict]:
    """Fill in the marks for free-text answers. The results file itself never changes."""
    marks = {
        **{key: {**mark, "marked_by": "judge"} for key, mark in latest(by_judge).items()},
        **{key: {**mark, "marked_by": "hand"} for key, mark in latest(by_hand).items()},
    }
    return [
        {**row, "correct": marks[row["id"]]["correct"], "marked_by": marks[row["id"]]["marked_by"]}
        if row["correct"] is None and row["id"] in marks
        else row
        for row in rows
    ]


def regrade(rows: list[dict], cases: dict) -> list[dict]:
    """Mark direct answers again, because the accepted forms can grow after a run."""
    return [
        {
            **row,
            "correct": grade(cases[row["id"]], row["short_answer"], row["found_in_documents"]),
        }
        if row["type"] == DIRECT and "accepted" in cases.get(row["id"], {})
        else row
        for row in rows
    ]


def refresh_summary(run_dir: Path, cases: dict) -> dict:
    """Count one run again with all marks and accepted forms that there are now."""
    file = run_dir / "summary.json"
    by_judge = read_jsonl(run_dir / "judge.jsonl")
    by_tone = read_jsonl(run_dir / TONE_FILE)
    judge_cost = sum(mark["cost_usd"] for mark in by_judge + by_tone)
    by_judge = [m for m in by_judge if "facts" in m and same_facts(m, cases.get(m["id"]))]
    first = read_jsonl(run_dir / "results.jsonl")
    regraded = regrade(first, cases)
    rows = with_marks(regraded, read_jsonl(run_dir / "marks.jsonl"), by_judge)
    summary = json.loads(file.read_text(encoding="utf-8"))
    summary.update(summarize(rows, read_jsonl(run_dir / "errors.jsonl")))
    changed = [new["id"] for old, new in zip(first, regraded, strict=True) if old != new]
    summary["regraded"] = changed
    summary["direct_score_in_the_run"] = count([row for row in first if row["type"] == DIRECT])
    fits = {mark["id"]: mark["fits"] for mark in by_tone if "fits" in mark}
    if fits:
        summary["right_tone"] = {"count": sum(fits.values()), "of": len(fits)}
    summary["judge_cost_usd"] = round(judge_cost, 6)
    file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def count(rows: list[dict]) -> dict:
    return {"correct": sum(row["correct"] for row in rows), "of": len(rows)}


def cached_share(rows: list[dict]) -> float:
    read = sum(row["cache_read_tokens"] for row in rows)
    total = read + sum(row["input_tokens"] + row["cache_write_tokens"] for row in rows)
    return read / total if total else 0.0


def summarize(rows: list[dict], errors: list[dict]) -> dict:
    marked = [row for row in rows if row["correct"] is not None]
    answerable = [row for row in rows if row["type"] != NOT_IN_DOCUMENTS]
    unanswerable = [row for row in rows if row["type"] == NOT_IN_DOCUMENTS]
    seconds = [row["seconds"] for row in rows]
    languages = [row["right_language"] for row in rows if "right_language" in row]
    lengths = [row["right_length"] for row in rows if "right_length" in row]
    tool_marks = [row["tool_calls_correct"] for row in rows if "tool_calls_correct" in row]
    tool_marks = [value for value in tool_marks if value is not None]
    return {
        "accuracy": count(marked),
        "accuracy_by_type": {
            kind: count([row for row in marked if row["type"] == kind])
            for kind in (DIRECT, FREE_TEXT, NOT_IN_DOCUMENTS)
        },
        "to_mark_by_hand": len(rows) - len(marked),
        "marked_by_judge": sum(row.get("marked_by") == "judge" for row in rows),
        "false_refusals": {
            "count": sum(not row["found_in_documents"] for row in answerable),
            "of": len(answerable),
        },
        "made_up_answers": {
            "count": sum(row["found_in_documents"] for row in unanswerable),
            "of": len(unanswerable),
        },
        "correct_tool_calls": {"count": sum(tool_marks), "of": len(tool_marks)},
        "right_length": {"count": sum(lengths), "of": len(lengths)},
        "right_language": {"count": sum(languages), "of": len(languages)},
        "errors": len(errors),
        "agent_cost_usd": round(sum(row["cost_usd"] for row in rows + errors), 6),
        "cached_share": round(cached_share(rows), 3),
        "seconds_median": round(median(seconds), 2) if seconds else None,
        "seconds_max": round(max(seconds), 2) if seconds else None,
    }


def format_summary(summary: dict) -> str:
    accuracy = summary["accuracy"]
    lines = [f"Score: {accuracy['correct']} of {accuracy['of']} marked answers are correct"]
    for kind, part in summary["accuracy_by_type"].items():
        if part["of"]:
            lines.append(f"  {kind}: {part['correct']} of {part['of']}")
    if summary.get("regraded"):
        first = summary["direct_score_in_the_run"]
        lines.append(
            f"  In the run itself, direct: {first['correct']} of {first['of']}. Marked again with "
            f"new accepted forms: {', '.join(map(str, summary['regraded']))}"
        )
    if summary["to_mark_by_hand"]:
        lines.append(f"Not in the score yet, no mark: {summary['to_mark_by_hand']}")
    if summary.get("marked_by_judge"):
        lines.append(f"Marked by the judge, not by hand: {summary['marked_by_judge']}")
    refusals, made_up = summary["false_refusals"], summary["made_up_answers"]
    lines.append(f"False refusals: {refusals['count']} of {refusals['of']}")
    lines.append(
        f"Made-up answers to questions the documents cannot answer: "
        f"{made_up['count']} of {made_up['of']}"
    )
    tool_calls = summary["correct_tool_calls"]
    if tool_calls["of"]:
        lines.append(f"Opened the right section: {tool_calls['count']} of {tool_calls['of']}")
    languages = summary["right_language"]
    if languages["of"]:
        lines.append(
            f"Whole answer in the right language: {languages['count']} of {languages['of']}"
        )
    lengths = summary["right_length"]
    if lengths["of"]:
        lines.append(f"Right length: {lengths['count']} of {lengths['of']}")
    tone = summary.get("right_tone", {"of": 0})
    if tone["of"]:
        lines.append(f"Right tone, its own score: {tone['count']} of {tone['of']}")
    lines.append(f"Errors, not in the score: {summary['errors']}")
    if summary["seconds_median"] is not None:
        lines.append(
            f"Response time: median {summary['seconds_median']} s, "
            f"slowest {summary['seconds_max']} s"
        )
    if summary["cached_share"]:
        lines.append(f"Prompt tokens read from the cache: {summary['cached_share']:.0%}")
    lines.append(f"Cost of the answers: ${summary['agent_cost_usd']:.4f}")
    if summary.get("judge_cost_usd"):
        lines.append(f"Cost of the judge: ${summary['judge_cost_usd']:.4f}")
    return "\n".join(lines)
