import json
import shutil

import anthropic
import httpx2
import pytest

from docs_agent.agent import Agent
from docs_agent.cli import main
from docs_agent.compare import HEADER, table_row
from docs_agent.config import DEFAULT_TONE, SEARCH
from docs_agent.cost import load_prices
from docs_agent.grade import grade, grade_tool_calls, is_in_language, right_length
from docs_agent.mark import mark_run, newest_run
from docs_agent.questions import read_jsonl
from docs_agent.run import highest_cost, run
from docs_agent.summary import format_summary, refresh_summary
from docs_agent.tone import tone_of
from tests.helpers import FakeClient, reply, tool_reply
from tests.test_config import EXAMPLE

DIRECT = {"id": 1, "type": "direct", "question": "Which?", "accepted": ["8480", "5–10 minutes"]}
FREE = {"id": "two", "type": "free_text", "question": "How?", "facts": ["one", "two"]}
NONE = {"id": 3, "type": "not_in_documents", "question": "Price?"}
HAIKU = load_prices("claude-haiku-5-5")
DOCUMENTS = {"a.md": "# A\nText."}
ABOUT = {"set": "main", "rules": "rules"}


def start(tmp_path, *replies, cases=(DIRECT, FREE, NONE), max_cost=1.0, mode="full"):
    client = FakeClient(*replies)
    agent = Agent(client, DOCUMENTS, "Rules.", "claude-haiku-5-5", mode)
    return run(agent, list(cases), HAIKU, max_cost, tmp_path / "run", ABOUT), client


@pytest.fixture
def example(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / "example")
    return tmp_path / "example" / "docs-agent.toml"


@pytest.mark.parametrize(
    ("short_answer", "correct"),
    [
        ("8480", True),
        (" 8480. ", True),
        ("5-10 minutes", True),
        ("8480 and 80", False),
        ("", False),
    ],
)
def test_direct_comparison(short_answer, correct):
    assert grade(DIRECT, short_answer, True) is correct


@pytest.mark.parametrize(
    ("short_answer", "correct"),
    [
        ("No, only Linux is supported.", True),
        ("No (Linux)", True),
        ("Yes", False),
        ("No, but macOS works too", False),
        ("No information", False),
    ],
)
def test_a_no_can_have_a_reason(short_answer, correct):
    assert grade({"type": "direct", "accepted": ["No"]}, short_answer, True) is correct


def test_grading_uses_found_in_documents():
    assert grade(DIRECT, "8480", False) is False
    assert grade(FREE, "x", False) is False
    assert grade(FREE, "x", True) is None
    assert grade(NONE, "not in the documents", False) is True
    assert grade(NONE, "100", True) is False


@pytest.mark.parametrize(
    ("answer", "language", "right"),
    [
        ("The server is on port 8480.", "en", True),
        ("Der Server ist auf Port 8480.", "en", False),
        ("Dazu steht nichts in den Dokumenten. It is not in the documents.", "de", False),
        ("The page listens on 8480. Ο διακομιστής είναι έτοιμος.", "en", False),
    ],
)
def test_the_language_of_every_sentence_counts(answer, language, right):
    assert is_in_language(answer, language) is right


@pytest.mark.parametrize(
    ("words", "more_detail", "right"),
    [(60, False, True), (61, False, False), (10, True, False), (11, True, True)],
)
def test_the_length_of_an_answer(words, more_detail, right):
    history = [{"question": "x", "answer": "word " * 10}]
    case = {"history": history, "max_words": 60, "more_detail": more_detail}
    assert right_length(case, "word " * words) is right


def test_marks_for_tool_calls():
    def read(section, error=None):
        return {"tool": "read_section", "input": {"section": section}, "error": error}

    case = {"sources": ["a.md#B"]}
    assert grade_tool_calls(case, [read("a.md#C"), read("a.md#B [part 2]")]) is True
    assert grade_tool_calls(case, [read("a.md#C")]) is False
    assert grade_tool_calls(case, [read("a.md#B"), read("a.md#X", "No such section")]) is False
    assert grade_tool_calls({}, [read("a.md#B")]) is None


def test_a_run_writes_rows_and_a_summary(tmp_path):
    summary, _ = start(tmp_path, reply("8480"), reply("long"), reply("none", found=False))
    assert summary["accuracy"] == {"correct": 2, "of": 2}
    assert summary["to_mark_by_hand"] == 1
    assert summary["agent_cost_usd"] == pytest.approx(3 * 0.00015)
    assert len(read_jsonl(tmp_path / "run" / "results.jsonl")) == 3
    assert json.loads((tmp_path / "run" / "summary.json").read_text()) == summary
    row = dict(zip(HEADER, table_row(tmp_path / "run"), strict=True))
    assert (row["Correct"], row["To mark"], row["Set"]) == ("2 of 2", "1", "main")


def test_refusals_made_up_answers_and_errors_are_counted_apart(tmp_path):
    network = anthropic.APIConnectionError(request=httpx2.Request("POST", "http://test"))
    summary, _ = start(tmp_path, reply("x", found=False), network, reply("100"))
    assert summary["false_refusals"] == {"count": 1, "of": 1}
    assert summary["made_up_answers"] == {"count": 1, "of": 1}
    assert (summary["errors"], summary["stopped"]) == (1, None)


def test_the_run_stops_before_a_question_could_pass_the_limit(tmp_path):
    agent = Agent(None, DOCUMENTS, "Rules.", "claude-haiku-5-5")
    one_question = highest_cost(agent, [NONE], HAIKU)
    summary, client = start(tmp_path, reply("8480"), max_cost=one_question)
    assert len(client.requests) == 1
    assert summary["not_asked"] == 2 and "cost limit" in summary["stopped"]


def test_a_wrong_key_stops_the_run_at_once(tmp_path):
    response = httpx2.Response(401, request=httpx2.Request("POST", "http://test"))
    error = anthropic.AuthenticationError("invalid key", response=response, body=None)
    summary, client = start(tmp_path, error)
    assert len(client.requests) == 1 and "AuthenticationError" in summary["stopped"]


def test_a_search_run_reports_the_tool_calls(tmp_path):
    case = {**DIRECT, "sources": ["a.md#A"]}
    replies = tool_reply(("read_section", {"section": "a.md#A"})), reply("8480")
    summary, _ = start(tmp_path, *replies, cases=[case], mode=SEARCH)
    assert summary["correct_tool_calls"] == {"count": 1, "of": 1}


def test_marks_by_hand_complete_the_score_and_can_be_corrected(tmp_path, monkeypatch):
    start(tmp_path, reply("8480"), reply("long"), reply("none", found=False))
    run_dir, cases = tmp_path / "run", {"two": FREE}
    before = (run_dir / "results.jsonl").read_text()
    answers = iter(["y", "maybe", "n", "n", "y", "y", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert mark_run(run_dir, cases)["accuracy"] == {"correct": 2, "of": 3}
    assert mark_run(run_dir, cases, redo="two")["accuracy"] == {"correct": 3, "of": 3}
    assert (run_dir / "results.jsonl").read_text() == before


def test_new_accepted_forms_are_counted_and_the_first_score_stays(tmp_path):
    start(tmp_path, reply("TCP 8480"), cases=[DIRECT])
    summary = refresh_summary(tmp_path / "run", {1: {**DIRECT, "accepted": ["TCP 8480"]}})
    assert summary["accuracy"] == {"correct": 1, "of": 1}
    assert summary["regraded"] == [1]
    assert "In the run itself, direct: 0 of 1" in format_summary(summary)


def test_one_command_runs_every_model_and_mode(example, capsys):
    client = FakeClient(*[reply("x", found=False)] * 16)
    command = ["run", "--config", str(example), "--set", "followup"]
    models = ["--model", "claude-haiku-5-5", "--model", "claude-sonnet-5-6"]
    assert main([*command, *models, "--mode", "full", "--mode", "search"], client) == 0
    assert len(list((example.parent / "results").iterdir())) == 4
    assert {request["model"] for request in client.requests} == {models[1], models[3]}
    assert main(["compare", "--config", str(example)]) == 0
    assert capsys.readouterr().out.count("followup  claude-") == 4
    newest = newest_run(example.parent / "results")
    assert tone_of(newest) == DEFAULT_TONE


def test_the_dry_run_calls_nothing_and_names_a_low_limit(example, capsys):
    client = FakeClient()
    command = ["run", "--config", str(example), "--dry-run"]
    assert main(command, client) == 0
    assert "too low" not in capsys.readouterr().out
    assert main([*command, "--max-cost", "0.001"], client) == 0
    assert "too low" in capsys.readouterr().out
    assert client.requests == []


def test_a_conversation_keeps_its_earlier_turns(example, monkeypatch, capsys):
    client = FakeClient(reply(), reply())
    lines = iter(["First?", "Second?", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    assert main(["ask", "--config", str(example)], client) == 0
    assert [message["content"] for message in client.requests[1]["messages"]] == [
        "First?",
        "A full answer.",
        "Second?",
    ]
    assert main(["ask", "--config", str(example), "--max-cost", "0.0001", "Third?"], client) == 1
    assert "Not asked" in capsys.readouterr().err


@pytest.mark.parametrize("command", [["run"], ["ask", "What?"]])
def test_a_missing_key_is_explained(example, tmp_path, monkeypatch, capsys, command):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main([command[0], "--config", str(example), *command[1:]]) == 1
    assert "No access to the Claude API" in capsys.readouterr().err
    assert not list((example.parent / "results").glob("*"))
