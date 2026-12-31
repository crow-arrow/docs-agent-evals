"""A second model marks the free-text answers, and the tone of every answer.

It sends all checks as one batch, which costs half and can take up to an hour, in rare cases a day.
The marks go to judge.jsonl and tone.jsonl next to the results. Marks given by hand always win over
the judge's.
"""

import hashlib
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import anthropic

from docs_agent import tone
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
    tone_rules: str = ""

    @property
    def version(self) -> str:
        """Changes with the model, effort or rules of the judge, so old marks are not reused."""
        return self._hash(self.rules)

    @property
    def tone_version(self) -> str:
        return self._hash(self.tone_rules)

    def _hash(self, rules: str) -> str:
        return hashlib.sha256(f"{self.model} {EFFORT} {rules}".encode()).hexdigest()[:12]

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
        return self._request(self.rules, content, SCHEMA)

    def tone_params(self, wanted: str, question: str, answer: str) -> dict:
        content = tone.content(wanted, question, answer)
        return self._request(self.tone_rules, content, tone.SCHEMA)

    def _request(self, rules: str, content: str, schema: dict) -> dict:
        return {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": rules,
            "messages": [{"role": "user", "content": content}],
            "output_config": {
                "effort": EFFORT,
                "format": {"type": "json_schema", "schema": schema},
            },
        }

    def highest_cost(self, params: dict) -> float:
        prompt = most_tokens(json.dumps(params, ensure_ascii=False))
        return cost_usd(Usage(prompt, MAX_TOKENS), self.prices) * BATCH_DISCOUNT


def marks_by(version: str, run_dir: Path, cases: dict) -> dict:
    marks = read_jsonl(run_dir / "judge.jsonl")
    found = latest([mark for mark in marks if mark["judge"] == version])
    return {key: mark for key, mark in found.items() if same_facts(mark, cases.get(key))}


def controls_file(folder: Path, model: str, kind: str = "judge") -> Path:
    return folder / f"{kind}-controls-{model}.json"


def read_fields(result, prices: dict) -> tuple[dict, dict]:
    """The fields of one reply and its cost. A failed reply gives an error instead."""
    if result.type != "succeeded":
        reason = result.type
        if reason == "errored":
            reason += f": {result.error.error.message}"
        return {"error": reason}, {"cost_usd": 0.0}
    message = result.message
    usage = Usage.from_response(message.usage)
    cost = {"cost_usd": cost_usd(usage, prices) * BATCH_DISCOUNT}
    if message.stop_reason != "end_turn":
        return {"error": f"stop_reason: {message.stop_reason}"}, cost
    texts = [block.text for block in message.content if block.type == "text"]
    try:
        fields = json.loads(texts[-1])
        if not isinstance(fields, dict):
            raise TypeError("not an object")
        return fields, cost
    except (IndexError, TypeError, json.JSONDecodeError) as error:
        return {"error": f"unreadable reply: {error!r}"}, cost


def read_verdict(result, case: dict, prices: dict) -> dict:
    """One result of the batch as a mark, or as an error that leaves the answer unmarked."""
    fields, cost = read_fields(result, prices)
    if "error" in fields:
        return {**fields, **cost}
    try:
        verdicts = {fact["number"]: fact for fact in fields["facts"]}
        numbers = set(range(1, len(case["facts"]) + 1))
        if len(fields["facts"]) != len(numbers) or set(verdicts) != numbers:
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
    except (KeyError, TypeError) as error:
        return {"error": f"unreadable reply: {error!r}", **cost}
    return {
        "correct": all(fact["present"] for fact in facts) and not contradicts,
        "facts": facts,
        "contradicts": contradicts,
        "contradiction": contradiction,
        **cost,
    }


def read_tone_verdict(result, prices: dict) -> dict:
    fields, cost = read_fields(result, prices)
    if "error" in fields:
        return {**fields, **cost}
    if not isinstance(fields.get("fits"), bool):
        return {"error": "unreadable reply: no decision", **cost}
    return {key: fields.get(key, "") for key in ("fits", "reason", "quote")} | cost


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
    controls, tone_controls = [], []
    verdicts = {}
    for entry in client.messages.batches.results(pending["batch_id"]):
        item = items[entry.custom_id]
        if "tone" in item:
            verdicts[entry.custom_id] = read_tone_verdict(entry.result, prices)
        else:
            case = cases.get(item["question_id"], {"facts": []})
            verdicts[entry.custom_id] = read_verdict(entry.result, case, prices)
    for custom_id, item in items.items():
        verdict = verdicts.get(custom_id, {"error": "no result", "cost_usd": 0.0})
        about_tone = "tone" in item
        if "control" in item:
            (tone_controls if about_tone else controls).append({**item, "judge": verdict})
            continue
        judge = (
            tone.version(pending["tone_judge"], item["tone"]) if about_tone else pending["judge"]
        )
        append_jsonl(
            folder / item["run"] / (tone.TONE_FILE if about_tone else "judge.jsonl"),
            {"id": item["question_id"], "judge": judge, "model": pending["model"], **verdict},
        )
    for kind, version, judged in (
        ("judge", pending["judge"], controls),
        ("tone", pending.get("tone_judge"), tone_controls),
    ):
        if judged:
            data = {"judge": version, "controls": judged}
            controls_file(folder, pending["model"], kind).write_text(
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


def report_controls(file: Path, version: str, expected: str, label: str) -> None:
    if not file.exists():
        return
    data = json.loads(file.read_text(encoding="utf-8"))
    if data["judge"] != version:
        return
    controls = data["controls"]
    bad = [item for item in controls if item["judge"].get(expected) != item[expected]]
    print(f"{label}: {len(controls) - len(bad)} of {len(controls)}")
    for item in bad:
        got = item["judge"].get("error") or f"judge said {expected}={item['judge'][expected]}"
        print(f"  {item['control']}: {got}")


def report_tone(run_dir: Path) -> None:
    """The answers with the wrong tone and the judge's reason, so that a person can disagree."""
    marks = {mark["id"]: mark for mark in read_jsonl(run_dir / tone.TONE_FILE) if "fits" in mark}
    for key, mark in marks.items():
        if not mark["fits"]:
            print(f"  Tone, question {key}: {mark['reason']}")


def report(folder: Path, judge: Judge, cases: dict) -> None:
    print(f"\nJudge: {judge.model}")
    file = controls_file(folder, judge.model)
    report_controls(file, judge.version, "correct", "Prepared answers judged right")
    file = controls_file(folder, judge.model, "tone")
    report_controls(file, judge.tone_version, "fits", "Prepared answers for the tone judged right")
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
    judge: Judge, run_dirs: list[Path], controls: list[dict], tone_controls: list[dict], cases: dict
) -> tuple[dict, list[dict]]:
    """What to judge, by custom id, and the same as requests for the batch."""
    items, requests = {}, []

    def add(item: dict, params: dict) -> None:
        custom_id = f"answer-{len(items)}"
        items[custom_id] = item
        requests.append({"custom_id": custom_id, "params": params})

    for run_dir in run_dirs:
        for row in open_answers(run_dir, judge.version, cases):
            item = {"run": run_dir.name, "question_id": row["id"]}
            add(item, judge.params(cases[row["id"]], row["answer"]))
        wanted = tone.tone_of(run_dir) if judge.tone_rules else ""
        for row in tone.open_answers(run_dir, judge.tone_version, wanted) if wanted else []:
            item = {"run": run_dir.name, "question_id": row["id"], "tone": wanted}
            add(item, judge.tone_params(wanted, row["question"], row["answer"]))
    for control in controls:
        add(control, judge.params(cases[control["question_id"]], control["answer"]))
    for control in tone_controls:
        add(control, judge.tone_params(control["tone"], control["question"], control["answer"]))
    return items, requests


def judge_runs(
    judge: Judge,
    folder: Path,
    run_dirs: list[Path],
    controls: list[dict],
    tone_controls: list[dict],
    cases: dict,
    max_cost: float,
    make_client,
    dry_run: bool = False,
    poll_seconds: float = 15,
) -> int:
    """Judge what has no mark yet. A batch that was sent before is collected instead."""
    pending_file = folder / PENDING
    items, requests = prepare(judge, run_dirs, controls, tone_controls, cases)
    limit = sum(judge.highest_cost(request["params"]) for request in requests)
    if dry_run:
        print(f"{len(requests)} checks for {judge.model} as a batch")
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
                "tone_judge": judge.tone_version,
                "model": judge.model,
                "prices": judge.prices,
                "items": items,
            }
            folder.mkdir(parents=True, exist_ok=True)
            pending_file.write_text(json.dumps(pending, indent=2) + "\n", encoding="utf-8")
            print(f"Sent {len(requests)} checks to {judge.model}.")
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
        report_tone(folder / name)
    if pending["judge"] == judge.version:
        report(folder, judge, cases)
    return 0
