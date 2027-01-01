import json
from types import SimpleNamespace

import pytest

from docs_agent import judge as judge_module
from docs_agent import tone
from docs_agent.cli import main
from docs_agent.questions import append_jsonl, read_jsonl
from tests.helpers import reply
from tests.test_config import EXAMPLE

CASES = {case["id"]: case for case in read_jsonl(EXAMPLE / "questions.jsonl")}
FACTS = CASES[7]["facts"]
RUN = "2027-01-01T000000Z_main_a_full"


def verdict(present=(True, True), contradicts=False, **kwargs):
    facts = [
        {"number": number, "quote": "words", "present": value}
        for number, value in enumerate(present, 1)
    ]
    text = json.dumps({"facts": facts, "contradiction": "", "contradicts": contradicts})
    return SimpleNamespace(type="succeeded", message=reply(text=kwargs.pop("text", text), **kwargs))


def tone_verdict(fits=True, reason="Sounds like an advert."):
    text = json.dumps({"quote": "", "reason": reason, "fits": fits})
    return SimpleNamespace(type="succeeded", message=reply(text=text))


class FakeBatches:
    def __init__(self, result=None, tone_result=None):
        self.sent = []
        self.result = result or verdict()
        self.tone_result = tone_result or tone_verdict()
        self.messages = SimpleNamespace(batches=self)

    def create(self, requests):
        self.sent.append(requests)
        return SimpleNamespace(id="batch_1")

    def retrieve(self, _):
        return SimpleNamespace(processing_status="ended")

    def results(self, _):
        for request in reversed(self.sent[-1]):
            result = self.tone_result if is_tone(request) else self.result
            yield SimpleNamespace(custom_id=request["custom_id"], result=result)


def is_tone(request):
    return "<tone>" in request["params"]["messages"][0]["content"]


@pytest.fixture
def folder(tmp_path):
    config = (EXAMPLE / "docs-agent.toml").read_text()
    names = ("docs", "questions.jsonl", "followup.jsonl")
    for name in (*names, "judge-controls.jsonl", "tone-controls.jsonl"):
        config = config.replace(f'"{name}"', json.dumps((EXAMPLE / name).as_posix()))
    (tmp_path / "docs-agent.toml").write_text(config)
    run_dir = tmp_path / "results" / RUN
    run_dir.mkdir(parents=True)
    row = {"type": "free_text", "question": "How?", "answer": "Text.", "short_answer": "x"}
    row |= {"found_in_documents": True, "cost_usd": 0.001, "seconds": 1.0, "input_tokens": 1}
    row |= {"cache_read_tokens": 0, "cache_write_tokens": 0}
    append_jsonl(run_dir / "results.jsonl", {**row, "id": 7, "correct": None})
    direct = {"id": 1, "type": "direct", "correct": True, "short_answer": "8480"}
    append_jsonl(run_dir / "results.jsonl", {**row, **direct})
    (run_dir / "summary.json").write_text("{}")
    return tmp_path


def call(folder, client, *args):
    config = str(folder / "docs-agent.toml")
    return main(["judge", "--config", config, *args], client, poll_seconds=0)


def summary_of(folder):
    return json.loads((folder / "results" / RUN / "summary.json").read_text())


def mark_by_hand(folder, correct):
    facts = [{"fact": fact, "present": correct} for fact in FACTS]
    row = {"id": 7, "correct": correct, "facts": facts, "contradicts": False}
    append_jsonl(folder / "results" / RUN / "marks.jsonl", row)


def ask_with_tone(folder, text):
    file = folder / "results" / RUN / "summary.json"
    file.write_text(json.dumps({"tone_setting": text}))


def stop(*_):
    raise KeyboardInterrupt


def test_only_free_text_answers_go_to_the_judge_and_only_once(folder):
    client = FakeBatches()
    assert call(folder, client) == 0
    assert call(folder, client) == 0
    assert [len(requests) for requests in client.sent] == [1]
    content = client.sent[0][0]["params"]["messages"][0]["content"]
    assert all(fact in content for fact in FACTS)
    summary = summary_of(folder)
    assert summary["accuracy"] == {"correct": 2, "of": 2}
    assert (summary["to_mark_by_hand"], summary["marked_by_judge"]) == (0, 1)
    assert summary["judge_cost_usd"] == pytest.approx(0.0015)
    assert not (folder / "results" / judge_module.PENDING).exists()


@pytest.mark.parametrize("result", [verdict((True, False)), verdict(contradicts=True)])
def test_a_missing_fact_or_a_contradiction_makes_the_answer_wrong(folder, result):
    call(folder, FakeBatches(result))
    assert summary_of(folder)["accuracy"] == {"correct": 1, "of": 2}


@pytest.mark.parametrize(
    "result",
    [
        verdict(stop_reason="refusal"),
        verdict(text="not json"),
        verdict((True,)),
        SimpleNamespace(type="expired"),
        SimpleNamespace(
            type="errored", error=SimpleNamespace(error=SimpleNamespace(message="overloaded"))
        ),
    ],
)
def test_a_failed_check_is_not_a_mark_and_is_sent_again(folder, result):
    client = FakeBatches(result)
    call(folder, client)
    assert summary_of(folder)["to_mark_by_hand"] == 1
    call(folder, client)
    assert len(client.sent) == 2


def test_a_waiting_batch_is_collected_with_its_own_judge(folder, monkeypatch):
    client = FakeBatches()
    with monkeypatch.context() as patch:
        patch.setattr(judge_module, "wait", stop)
        assert call(folder, client, "--model", "claude-opus-5-6") == 0
    assert (folder / "results" / judge_module.PENDING).exists()
    assert call(folder, client) == 0
    assert len(client.sent) == 1
    assert summary_of(folder)["judge_cost_usd"] == pytest.approx(0.003)
    assert read_jsonl(folder / "results" / RUN / "judge.jsonl")[0]["model"] == "claude-opus-5-6"


def test_a_mark_by_hand_wins_and_the_difference_is_shown(folder, capsys):
    mark_by_hand(folder, False)
    call(folder, FakeBatches())
    summary = summary_of(folder)
    assert summary["accuracy"] == {"correct": 1, "of": 2}
    assert summary["marked_by_judge"] == 0
    output = capsys.readouterr().out
    assert "Agreement with the marks by hand: 0 of 1" in output
    assert "question 7: by hand wrong, judge correct" in output


def test_prepared_answers_are_compared_with_the_expected_marks(folder, capsys):
    client = FakeBatches()
    call(folder, client, "--controls")
    controls = read_jsonl(EXAMPLE / "judge-controls.jsonl")
    assert {control["correct"] for control in controls} == {True, False}
    assert len([item for item in client.sent[0] if not is_tone(item)]) == 1 + len(controls)
    output = capsys.readouterr().out
    assert f"of {len(controls)}" in output
    assert "empty answer: judge said correct=True" in output


def test_the_cost_limit_and_the_dry_run_send_nothing(folder, capsys):
    client = FakeBatches()
    assert call(folder, client, "--max-cost", "0.001") == 1
    assert call(folder, client, "--dry-run") == 0
    assert client.sent == []
    assert "1 checks" in capsys.readouterr().out


def test_the_judge_sees_the_earlier_turns():
    judge = judge_module.Judge("model", "Rules.", {})
    case = {**CASES[7], "history": [{"question": "First?", "answer": "One."}]}
    content = judge.params(case, "Two.")["messages"][0]["content"]
    assert "Earlier question: First?\nEarlier answer: One." in content


def test_the_tone_has_its_own_score_and_never_changes_the_accuracy(folder, capsys):
    ask_with_tone(folder, "Like a pirate.")
    client = FakeBatches(tone_result=tone_verdict(False))
    call(folder, client)
    call(folder, client)
    assert len(client.sent) == 1
    contents = [item["params"]["messages"][0]["content"] for item in client.sent[0]]
    assert len([text for text in contents if "Like a pirate." in text]) == 2
    summary = summary_of(folder)
    assert summary["accuracy"] == {"correct": 2, "of": 2}
    assert summary["right_tone"] == {"count": 0, "of": 2}
    assert summary["judge_cost_usd"] == pytest.approx(0.0045)
    output = capsys.readouterr().out
    assert "Right tone, its own score: 0 of 2" in output
    assert "Tone, question 7: Sounds like an advert." in output


def test_a_failed_tone_check_is_sent_again(folder):
    ask_with_tone(folder, "Calm.")
    client = FakeBatches(tone_result=SimpleNamespace(type="expired"))
    call(folder, client)
    assert "right_tone" not in summary_of(folder)
    client.tone_result = tone_verdict()
    call(folder, client)
    assert [is_tone(item) for item in client.sent[1]] == [True, True]
    assert summary_of(folder)["right_tone"] == {"count": 2, "of": 2}


def test_the_tone_check_can_be_switched_off(folder):
    ask_with_tone(folder, "Calm.")
    file = folder / "docs-agent.toml"
    file.write_text(file.read_text().replace("check_tone = true", "check_tone = false"))
    client = FakeBatches()
    call(folder, client, "--controls")
    assert not any(is_tone(item) for item in client.sent[0])


def test_prepared_answers_for_the_tone_use_the_config_or_their_own_tone(folder, capsys):
    client = FakeBatches()
    call(folder, client, "--controls")
    controls = read_jsonl(EXAMPLE / "tone-controls.jsonl")
    sent = [item["params"]["messages"][0]["content"] for item in client.sent[0] if is_tone(item)]
    assert len(sent) == len(controls)
    assert len([text for text in sent if "old pirate" in text]) == 2
    assert len([text for text in sent if "helpful colleague" in text]) == len(controls) - 2
    right = len([control for control in controls if control["fits"]])
    output = capsys.readouterr().out
    assert f"tone judged right: {right} of {len(controls)}" in output
    assert "marketing: judge said fits=True" in output


def test_a_changed_tone_or_judge_needs_new_marks():
    judge = judge_module.Judge("model", "Rules.", {}, "Tone rules.")
    other = judge_module.Judge("model", "Rules.", {}, "Other tone rules.")
    assert judge.version == other.version
    assert judge.tone_version != other.tone_version
    assert tone.version(judge.tone_version, "A") != tone.version(judge.tone_version, "B")
