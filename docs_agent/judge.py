"""A second model marks the free-text answers.

It sends all checks as one batch, which costs half and can take up to an hour, in rare cases a day.
The marks go to judge.jsonl next to the results. Marks given by hand always win over the judge's.
"""

import hashlib
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import anthropic

from docs_agent.agent import most_tokens
from docs_agent.cost import BATCH_DISCOUNT, Usage, cost_usd
from docs_agent.questions import append_jsonl, read_jsonl
from docs_agent.summary import format_summary, latest, refresh_summary, same_facts

EFFORT = "medium"
MAX_TOKENS = 3000
PENDING = "judge-pending.json"
ENOUGH_ANSWERS, ENOUGH_AGREEMENT = 20, 0.9

SCHEMA = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "quote": {"type": "string"},
                    "present": {"type": "boolean"},
                },
                "required": ["number", "quote", "present"],
                "additionalProperties": False,
            },
        },
        "contradiction": {
            "type": "string",
            "description": "What contradicts which fact. Empty when nothing does.",
        },
        "contradicts": {"type": "boolean"},
    },
    "required": ["facts", "contradiction", "contradicts"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Judge:
    model: str
    rules: str
    prices: dict

    @property
    def version(self) -> str:
        """Changes with the model, effort or rules of the judge, so old marks are not reused."""
        return hashlib.sha256(f"{self.model} {EFFORT} {self.rules}".encode()).hexdigest()[:12]

    def params(self, case: dict, answer: str) -> dict:
        facts = "\n".join(f"{number}. {fact}" for number, fact in enumerate(case["facts"], 1))
        earlier = "".join(
            f"Earlier question: {turn['question']}\nEarlier answer: {turn['answer']}\n\n"
            for turn in case.get("history", [])
        )
        content = (
            f"<question>\n{earlier}{case['question']}\n</question>\n\n"
            f"<facts>\n{facts}\n</facts>\n\n<answer>\n{answer}\n</answer>"
        )
        return {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": self.rules,
            "messages": [{"role": "user", "content": content}],
            "output_config": {
                "effort": EFFORT,
                "format": {"type": "json_schema", "schema": SCHEMA},
            },
        }

    def highest_cost(self, params: dict) -> float:
        prompt = most_tokens(json.dumps(params, ensure_ascii=False))
        return cost_usd(Usage(prompt, MAX_TOKENS), self.prices) * BATCH_DISCOUNT


def marks_by(version: str, run_dir: Path, cases: dict) -> dict:
    marks = read_jsonl(run_dir / "judge.jsonl")
    found = latest([mark for mark in marks if mark["judge"] == version])
    return {key: mark for key, mark in found.items() if same_facts(mark, cases.get(key))}


def controls_file(folder: Path, model: str) -> Path:
    return folder / f"judge-controls-{model}.json"


def read_verdict(result, case: dict, prices: dict) -> dict:
    """One result of the batch as a mark, or as an error that leaves the answer unmarked."""
    if result.type != "succeeded":
        reason = result.type
        if reason == "errored":
            reason += f": {result.error.error.message}"
        return {"error": reason, "cost_usd": 0.0}
    message = result.message
    usage = Usage.from_response(message.usage)
    cost = {"cost_usd": cost_usd(usage, prices) * BATCH_DISCOUNT}
    if message.stop_reason != "end_turn":
        return {"error": f"stop_reason: {message.stop_reason}", **cost}
    texts = [block.text for block in message.content if block.type == "text"]
    try:
        fields = json.loads(texts[-1])
        verdicts = {fact["number"]: fact for fact in fields["facts"]}
        if len(fields["facts"]) != len(case["facts"]) or set(verdicts) != set(
            range(1, len(case["facts"]) + 1)
        ):
            return {"error": "the judge did not mark each fact once", **cost}
        facts = [
            {
                "fact": fact,
                "present": verdicts[number]["present"],
                "quote": verdicts[number]["quote"],
            }
            for number, fact in enumerate(case["facts"], 1)
        ]
        contradicts = fields["contradicts"]
        contradiction = fields["contradiction"]
    except (IndexError, KeyError, TypeError, json.JSONDecodeError) as error:
        return {"error": f"unreadable reply: {error!r}", **cost}
    return {
        "correct": all(fact["present"] for fact in facts) and not contradicts,
        "facts": facts,
        "contradicts": contradicts,
        "contradiction": contradiction,
        **cost,
    }


def open_answers(run_dir: Path, version: str, cases: dict) -> list[dict]:
    done = marks_by(version, run_dir, cases)
    rows = read_jsonl(run_dir / "results.jsonl")
    return [
        row
        for row in rows
        if row["correct"] is None
        and row["id"] not in done
        and cases.get(row["id"], {}).get("facts")
    ]


def wait(client, batch_id: str, seconds: float) -> None:
    print("Waiting for the batch. Ctrl+C is safe: run the command again to collect the marks.")
    while client.messages.batches.retrieve(batch_id).processing_status != "ended":
        time.sleep(seconds)


def collect(client, pending: dict, folder: Path, cases: dict, prices: dict) -> None:
    items = pending["items"]
    controls = []
    verdicts = {}
    for entry in client.messages.batches.results(pending["batch_id"]):
        item = items[entry.custom_id]
        case = cases.get(item["question_id"], {"facts": []})
        verdicts[entry.custom_id] = read_verdict(entry.result, case, prices)
    for custom_id, item in items.items():
        verdict = verdicts.get(custom_id, {"error": "no result", "cost_usd": 0.0})
        if "control" in item:
            controls.append({**item, "judge": verdict})
        else:
            append_jsonl(
                folder / item["run"] / "judge.jsonl",
                {
                    "id": item["question_id"],
                    "judge": pending["judge"],
                    "model": pending["model"],
                    **verdict,
                },
            )
    if controls:
        data = {"judge": pending["judge"], "controls": controls}
        controls_file(folder, pending["model"]).write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def compare_with_hand_marks(folder: Path, judge_version: str, cases: dict) -> tuple[int, list[str]]:
    both, differences = 0, []
    for run_dir in sorted(path.parent for path in folder.glob("*/judge.jsonl")):
        by_hand = {
            key: mark
            for key, mark in latest(read_jsonl(run_dir / "marks.jsonl")).items()
            if same_facts(mark, cases.get(key))
        }
        judge = marks_by(judge_version, run_dir, cases)
        for key in sorted(by_hand.keys() & judge.keys(), key=str):
            both += 1
            if by_hand[key]["correct"] == judge[key]["correct"]:
                continue
            missing = [fact["fact"] for fact in judge[key]["facts"] if not fact["present"]]
            reasons = [f"missing: {fact}" for fact in missing]
            if judge[key]["contradicts"]:
                reasons.append(f"contradiction: {judge[key]['contradiction']}")
            words = {True: "correct", False: "wrong"}
            differences.append(
                f"  {run_dir.name}, question {key}: by hand {words[by_hand[key]['correct']]}, "
                f"judge {words[judge[key]['correct']]} ({'; '.join(reasons) or 'all facts found'})"
            )
    return both, differences


def report(folder: Path, judge: Judge, cases: dict) -> None:
    print(f"\nJudge: {judge.model}")
    file = controls_file(folder, judge.model)
    if file.exists():
        data = json.loads(file.read_text(encoding="utf-8"))
        if data["judge"] == judge.version:
            controls = data["controls"]
            bad = [item for item in controls if item["judge"].get("correct") != item["correct"]]
            print(f"Prepared answers judged right: {len(controls) - len(bad)} of {len(controls)}")
            for item in bad:
                got = item["judge"].get("error") or f"judge said correct={item['judge']['correct']}"
                print(f"  {item['control']}: {got}")
    both, differences = compare_with_hand_marks(folder, judge.version, cases)
    if not both:
        print("No answer has a mark by hand and a mark by the judge yet.")
        return
    agreement = (both - len(differences)) / both
    print(f"Agreement with the marks by hand: {both - len(differences)} of {both}")
    print("\n".join(differences), end="\n" if differences else "")
    if both < ENOUGH_ANSWERS:
        print(f"Mark at least {ENOUGH_ANSWERS} answers by hand before you trust the judge.")
    elif agreement < ENOUGH_AGREEMENT:
        print(f"Below {ENOUGH_AGREEMENT:.0%}: improve the rules of the judge first.")


def prepare(
    judge: Judge, folder: Path, run_dirs: list[Path], controls: list[dict], cases: dict
) -> tuple[dict, list[dict]]:
    """What to judge, by custom id, and the same as requests for the batch."""
    items, requests = {}, []

    def add(item: dict, answer: str) -> None:
        custom_id = f"answer-{len(items)}"
        items[custom_id] = item
        params = judge.params(cases[item["question_id"]], answer)
        requests.append({"custom_id": custom_id, "params": params})

    for run_dir in run_dirs:
        for row in open_answers(run_dir, judge.version, cases):
            add({"run": run_dir.name, "question_id": row["id"]}, row["answer"])
    for control in controls:
        add(control, control["answer"])
    return items, requests


def judge_runs(
    judge: Judge,
    folder: Path,
    run_dirs: list[Path],
    controls: list[dict],
    cases: dict,
    max_cost: float,
    make_client,
    dry_run: bool = False,
    poll_seconds: float = 15,
) -> int:
    """Judge what has no mark yet. A batch that was sent before is collected instead."""
    pending_file = folder / PENDING
    items, requests = prepare(judge, folder, run_dirs, controls, cases)
    limit = sum(judge.highest_cost(request["params"]) for request in requests)
    if dry_run:
        print(f"{len(requests)} answers to judge with {judge.model} as a batch")
        print(f"Highest possible cost: ${limit:.2f}. A normal batch costs much less.")
        if pending_file.exists():
            print("An earlier batch is waiting. The next call collects it and sends nothing new.")
        return 0

    try:
        if pending_file.exists():
            pending = json.loads(pending_file.read_text(encoding="utf-8"))
            print(f"Collecting the batch sent before to {pending['model']}. Nothing new is sent.")
            client = make_client()
        elif not requests:
            print("Nothing new to judge.")
            report(folder, judge, cases)
            return 0
        elif limit > max_cost:
            print(
                f"Not sent: it could cost ${limit:.2f}, more than the limit of ${max_cost:g}.",
                file=sys.stderr,
            )
            return 1
        else:
            client = make_client()
            batch = client.messages.batches.create(requests=requests)
            pending = {
                "batch_id": batch.id,
                "judge": judge.version,
                "model": judge.model,
                "prices": judge.prices,
                "items": items,
            }
            folder.mkdir(parents=True, exist_ok=True)
            pending_file.write_text(json.dumps(pending, indent=2) + "\n", encoding="utf-8")
            print(f"Sent {len(requests)} answers to {judge.model}.")
        wait(client, pending["batch_id"], poll_seconds)
        collect(client, pending, folder, cases, pending["prices"])
    except KeyboardInterrupt:
        print("\nStopped. The batch goes on; run the command again to collect the marks.")
        return 0
    except anthropic.APIError as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    pending_file.unlink()

    for name in sorted({item["run"] for item in pending["items"].values() if "run" in item}):
        summary = refresh_summary(folder / name, cases)
        print(f"\n{name}\n{format_summary(summary)}")
    if pending["judge"] == judge.version:
        report(folder, judge, cases)
    return 0
