import json

import anthropic
import httpx2
import pytest

from docs_agent.agent import (
    MAX_LISTED_DOCUMENTS,
    MAX_REQUESTS,
    MAX_TOOL_CALLS,
    Agent,
    UnusableResponse,
    build_rules,
    build_system_prompt,
)
from docs_agent.config import FULL, SEARCH, Config
from docs_agent.cost import Usage
from tests.helpers import FakeClient, reply, tool_reply

DOCUMENTS = {"a.md": "# Title\nIntro.\n## Backups\nAppend-only.\n## Roles\nText."}
READ = ("read_section", {"section": "a.md#Backups"})


def agent(*replies, mode=FULL, **options):
    return Agent(FakeClient(*replies), DOCUMENTS, "Rules.", "claude-haiku-5-5", mode, **options)


def test_the_rules_take_their_values_from_the_config(tmp_path):
    config = Config(
        tmp_path, "Subject X", audience="testers", max_words=33, extra_rules=("Be {odd}.",)
    )
    rules = build_rules(config)
    assert "about Subject X" in rules and "from testers" in rules and "at most 33 words" in rules
    assert "- Be {odd}." in rules
    assert "{" not in rules.replace("{odd}", "")
    assert "More rules" not in build_rules(Config(tmp_path, "X"))


def test_full_has_every_text_and_search_only_the_titles():
    assert "Append-only." in build_system_prompt("Rules.", DOCUMENTS, FULL)
    system = build_system_prompt("Rules.", DOCUMENTS, SEARCH)
    assert "a.md: Title" in system and "Append-only." not in system
    many = {f"{number}.md": "Text" for number in range(MAX_LISTED_DOCUMENTS + 5)}
    assert "and 5 more" in build_system_prompt("Rules.", many, SEARCH)


def test_reads_the_fields_after_a_thinking_block():
    result = agent(reply("yes")).answer("Where?")
    assert (result.short_answer, result.found_in_documents) == ("yes", True)
    assert result.trace.requests == [Usage(1000, 100)]


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_an_incomplete_reply_is_an_error_that_keeps_its_tokens(reason):
    with pytest.raises(UnusableResponse, match=reason) as caught:
        agent(reply(stop_reason=reason, text="")).answer("Where?")
    assert caught.value.trace.requests[0].output_tokens == 100


@pytest.mark.parametrize("text", ["not json", "{}", "[]"])
def test_an_unreadable_reply_is_an_error(text):
    with pytest.raises(UnusableResponse, match="unreadable"):
        agent(reply(text=text)).answer("Where?")


@pytest.mark.parametrize("cache", [False, True])
def test_the_cache_mark_is_on_the_fixed_part_only(cache):
    cached = agent(reply(), reply(), cache=cache)
    cached.answer("First?")
    cached.answer("Second?")
    first, second = cached.client.requests
    assert ("cache_control" in first["system"][0]) is cache
    assert first["system"] == second["system"]
    assert "cache_control" not in str(first["messages"])


def test_earlier_turns_come_before_the_question():
    with_history = agent(reply())
    with_history.answer("Where?", [{"question": "What?", "answer": "A server."}])
    assert with_history.client.requests[0]["messages"] == [
        {"role": "user", "content": "What?"},
        {"role": "assistant", "content": "A server."},
        {"role": "user", "content": "Where?"},
    ]


def test_the_loop_runs_tools_and_sends_the_results_back():
    calls = tool_reply(("search_docs", {"query": "append"}), READ)
    searching = agent(calls, reply("yes"), mode=SEARCH)
    result = searching.answer("How?")
    assert result.trace.requests == [Usage(500, 50), Usage(1000, 100)]
    assert [call["tool"] for call in result.trace.tool_calls] == ["search_docs", "read_section"]
    _, assistant, results = searching.client.requests[1]["messages"]
    assert assistant["content"][0].type == "thinking"
    assert [item["tool_use_id"] for item in results["content"]] == ["call_0", "call_1"]
    assert "Append-only" in results["content"][1]["content"]


def test_the_model_sees_its_mistake_and_can_go_on():
    wrong = tool_reply(("read_section", {"section": "a.md#X"}))
    searching = agent(wrong, reply("yes"), mode=SEARCH)
    result = searching.answer("How?")
    sent = searching.client.requests[1]["messages"][-1]["content"][0]
    assert sent["is_error"] and "a.md#Roles" in sent["content"]
    assert result.trace.tool_calls[0]["error"]


def test_the_limits_on_calls_and_requests_hold():
    searching = agent(tool_reply(*[READ] * (MAX_TOOL_CALLS + 1)), reply("yes"), mode=SEARCH)
    calls = searching.answer("How?").trace.tool_calls
    assert [bool(call["error"]) for call in calls] == [False] * MAX_TOOL_CALLS + [True]

    with pytest.raises(UnusableResponse, match="tool_use") as caught:
        agent(*[tool_reply(READ)] * (MAX_REQUESTS + 1), mode=SEARCH).answer("How?")
    assert len(caught.value.trace.requests) == MAX_REQUESTS


def test_a_network_error_in_the_middle_keeps_the_cost():
    network = anthropic.APIConnectionError(request=httpx2.Request("POST", "http://test"))
    with pytest.raises(UnusableResponse) as caught:
        agent(tool_reply(READ), network, mode=SEARCH).answer("How?")
    assert caught.value.trace.requests == [Usage(500, 50)]


@pytest.mark.parametrize("mode", [FULL, SEARCH])
def test_the_real_sdk_accepts_the_requests(mode):
    sent = []
    text = '{"answer": "a", "short_answer": "b", "found_in_documents": true}'
    final = ("end_turn", [{"type": "text", "text": text}])
    tool = ("tool_use", [{"type": "tool_use", "id": "t1", "name": READ[0], "input": READ[1]}])
    replies = [final] if mode == FULL else [tool, final]

    def server(request):
        sent.append(json.loads(request.content))
        stop_reason, content = replies[len(sent) - 1]
        body = {"id": "msg_1", "type": "message", "role": "assistant", "content": content}
        body |= {"model": "claude-haiku-5-5", "stop_reason": stop_reason, "stop_sequence": None}
        return httpx2.Response(200, json=body | {"usage": {"input_tokens": 5, "output_tokens": 7}})

    transport = httpx2.MockTransport(server)
    client = anthropic.Anthropic(
        api_key="test", http_client=anthropic.DefaultHttpxClient(transport=transport)
    )
    real = Agent(client, DOCUMENTS, "Rules.", "claude-haiku-5-5", mode)
    assert real.answer("How?").short_answer == "b"
    assert sent[0]["output_config"]["format"]["type"] == "json_schema"
    assert ("tools" in sent[0]) is (mode == SEARCH)
    if mode == SEARCH:
        assert sent[1]["messages"][2]["content"][0]["tool_use_id"] == "t1"


def test_the_tone_is_a_part_of_the_rules_and_can_be_empty(tmp_path):
    assert "- Like a pirate.\n" in build_rules(Config(tmp_path, "X", tone="Like a pirate."))
    assert "helpful colleague" in build_rules(Config(tmp_path, "X"))
    assert "tone" not in build_rules(Config(tmp_path, "X", tone="")).lower()
