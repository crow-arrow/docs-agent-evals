"""Asks every question of one set and writes down the answers, the cost and the time."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import anthropic

from docs_agent.agent import Agent, Trace, UnusableResponse
from docs_agent.config import SEARCH
from docs_agent.cost import total_usd
from docs_agent.grade import grade, grade_tool_calls, is_in_language, right_length
from docs_agent.questions import append_jsonl, read_jsonl
from docs_agent.summary import summarize

FATAL = (
    anthropic.AuthenticationError,
    anthropic.PermissionDeniedError,
    anthropic.NotFoundError,
    anthropic.BadRequestError,
)
MARK = {True: "correct", False: "WRONG", None: "to mark"}


def trace_fields(trace: Trace, prices: dict) -> dict:
    fields = {
        name: sum(getattr(usage, name) for usage in trace.requests)
        for name in ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens")
    }
    return {
        "requests": len(trace.requests),
        "tool_calls": trace.tool_calls,
        **fields,
        "cost_usd": total_usd(trace.requests, prices),
        "seconds": round(trace.seconds, 3),
    }


def highest_cost(agent: Agent, cases: list[dict], prices: dict) -> float:
    return sum(
        total_usd(agent.worst_case(case["question"], case.get("history", [])), prices)
        for case in cases
    )


def run(
    agent: Agent, cases: list[dict], prices: dict, max_cost: float, run_dir: Path, about: dict
) -> dict:
    """Ask the questions one by one. `about` names the set and the rules in the summary."""
    run_dir.mkdir(parents=True)
    results_file, errors_file = run_dir / "results.jsonl", run_dir / "errors.jsonl"
    spent = 0.0
    stopped = None

    for case in cases:
        if spent + highest_cost(agent, [case], prices) > max_cost:
            stopped = f"the next question could pass the cost limit of ${max_cost:g}"
            break
        try:
            result = agent.answer(case["question"], case.get("history", []))
        except FATAL as error:
            append_jsonl(errors_file, {"id": case["id"], "error": str(error), "cost_usd": 0.0})
            stopped = f"{type(error).__name__}: {error}"
            break
        except anthropic.APIError as error:
            append_jsonl(errors_file, {"id": case["id"], "error": repr(error), "cost_usd": 0.0})
            print(f"{case['id']:>4}  ERROR    {error!r}")
            continue
        except UnusableResponse as error:
            fields = trace_fields(error.trace, prices)
            spent += fields["cost_usd"]
            append_jsonl(errors_file, {"id": case["id"], "error": str(error), **fields})
            print(f"{case['id']:>4}  ERROR    {error}")
            continue

        row = {
            "id": case["id"],
            "type": case["type"],
            "question": case["question"],
            "answer": result.answer,
            "short_answer": result.short_answer,
            "found_in_documents": result.found_in_documents,
            "correct": grade(case, result.short_answer, result.found_in_documents),
            **trace_fields(result.trace, prices),
        }
        if agent.mode == SEARCH:
            row["tool_calls_correct"] = grade_tool_calls(case, result.trace.tool_calls)
        if "language" in case:
            row["right_language"] = is_in_language(result.answer, case["language"])
        if "max_words" in case or case.get("more_detail"):
            row["right_length"] = right_length(case, result.answer)
        spent += row["cost_usd"]
        append_jsonl(results_file, row)
        calls = f"  {len(row['tool_calls'])} calls" if agent.mode == SEARCH else ""
        print(
            f"{case['id']:>4}  {MARK[row['correct']]:<8} {row['seconds']:5.1f} s  "
            f"${row['cost_usd']:.4f}{calls}  {case['question']}\n{'':>15}{result.short_answer}"
        )

    rows, errors = read_jsonl(results_file), read_jsonl(errors_file)
    summary = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        **about,
        "model": agent.model,
        "mode": agent.mode,
        "effort": agent.effort,
        "cache": agent.cache,
        "system_prompt_sha256": hashlib.sha256(agent.system.encode()).hexdigest(),
        "anthropic_sdk": anthropic.__version__,
        "questions": len(cases),
        "not_asked": len(cases) - len(rows) - len(errors),
        "stopped": stopped,
        **summarize(rows, errors),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
