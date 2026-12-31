"""The agent: a question goes in, an answer and a trace of the work come out.

There are two modes with the same rules. "full" has every document in the prompt and makes one
request. "search" has only the names of the documents, and searches and reads them in a loop.
"""

import html
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

import anthropic

from docs_agent.config import FULL, SEARCH, Config
from docs_agent.cost import Usage
from docs_agent.tools import DEFINITIONS, DocumentTools, ToolError, title_of

MAX_TOKENS = 8000
MAX_REQUESTS = 6
MAX_TOOL_CALLS = 10
MAX_LISTED_DOCUMENTS = 200

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "short_answer": {"type": "string"},
        "found_in_documents": {"type": "boolean"},
    },
    "required": ["answer", "short_answer", "found_in_documents"],
    "additionalProperties": False,
}

SOURCE_RULES = """
A fourth field, `sources`: the names of the documents that the answer comes from, at most 3, the \
most important first, exactly as the documents are named. Empty when the documents do not have \
the answer."""


@dataclass
class Trace:
    """What one question took. It is filled while the agent works, so an error keeps it too."""

    requests: list[Usage] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    seconds: float = 0.0


@dataclass(frozen=True)
class AgentResult:
    answer: str
    short_answer: str
    found_in_documents: bool
    trace: Trace
    sources: tuple[str, ...] = ()


TONE_RULES = """
Tone:

- {tone}
- The tone is only about how you say something. It never changes a fact, a limit, a command or a \
setting, and it never adds a promise.
- `short_answer` has no tone. It stays plain.
"""


class UnusableResponse(Exception):
    """There is no complete answer, but tokens were used, and they are billed all the same."""

    def __init__(self, reason: str, trace: Trace):
        super().__init__(reason)
        self.trace = trace


def build_rules(config: Config) -> str:
    extra = "".join(f"- {rule}\n" for rule in config.extra_rules)
    values = {
        "subject": config.subject,
        "audience": config.audience,
        "max_words": str(config.max_words),
        "tone": TONE_RULES.replace("{tone}", config.tone) if config.tone else "",
        "extra_rules": f"\nMore rules:\n\n{extra}" if extra else "",
    }
    rules = config.rules_file.read_text(encoding="utf-8").strip()
    for name, value in values.items():
        rules = rules.replace(f"{{{name}}}", value)
    return rules


def build_system_prompt(rules: str, documents: dict[str, str], mode: str) -> str:
    if mode == FULL:
        content = "\n\n".join(
            f'<document name="{html.escape(name)}">\n{text}\n</document>'
            for name, text in documents.items()
        )
    else:
        listed = list(documents.items())[:MAX_LISTED_DOCUMENTS]
        titles = [f"- {name}: {title_of(name, text)}" for name, text in listed]
        if len(documents) > len(listed):
            titles.append(f"- and {len(documents) - len(listed)} more, which the search finds")
        content = (
            "This is only the list of the documents. Find the facts with search_docs and read "
            "them with read_section before you answer. You can make several calls at once, at "
            f"most {MAX_TOOL_CALLS} for one question. Say that the documents do not contain the "
            "answer only after you have searched for it.\n\n" + "\n".join(titles)
        )
    return f"{rules}\n\n<documents>\n{content}\n</documents>"


def most_tokens(text: str) -> int:
    """More tokens than the text has: 2 bytes each, which also holds outside the Latin alphabet."""
    return len(text.encode()) // 2 + 1


class Agent:
    def __init__(
        self,
        client,
        documents: dict[str, str],
        rules: str,
        model: str,
        mode: str = FULL,
        effort: str = "medium",
        cache: bool = True,
        with_sources: bool = False,
    ):
        self.client = client
        self.model = model
        self.mode = mode
        self.effort = effort
        self.cache = cache
        self.names = frozenset(documents) if with_sources else frozenset()
        self.schema = ANSWER_SCHEMA
        if with_sources:
            rules += SOURCE_RULES
            names = {"type": "array", "items": {"type": "string"}}
            self.schema = ANSWER_SCHEMA | {
                "properties": ANSWER_SCHEMA["properties"] | {"sources": names},
                "required": [*ANSWER_SCHEMA["required"], "sources"],
            }
        self.system = build_system_prompt(rules, documents, mode)
        self.tools = DocumentTools(documents) if mode == SEARCH else None

    def answer(self, question: str, history: Sequence[dict] = ()) -> AgentResult:
        """Answer one question. `history` has the earlier turns: {"question": ..., "answer": ...}"""
        trace = Trace()
        started = time.perf_counter()
        try:
            response = self._loop(question, history, trace)
        except anthropic.APIError as error:
            if not trace.requests:
                raise
            raise UnusableResponse(repr(error), trace) from error
        finally:
            trace.seconds = time.perf_counter() - started

        if response.stop_reason != "end_turn":
            raise UnusableResponse(f"stop_reason: {response.stop_reason}", trace)
        texts = [block.text for block in response.content if block.type == "text"]
        try:
            fields = json.loads(texts[-1])
            return AgentResult(
                answer=fields["answer"],
                short_answer=fields["short_answer"],
                found_in_documents=fields["found_in_documents"],
                trace=trace,
                sources=tuple(
                    dict.fromkeys(name for name in fields.get("sources", ()) if name in self.names)
                ),
            )
        except (IndexError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise UnusableResponse(f"unreadable reply: {error!r}", trace) from error

    def worst_case(self, question: str, history: Sequence[dict] = ()) -> list[Usage]:
        """The most tokens that one question can use."""
        turns = sum(most_tokens(turn["question"] + turn["answer"]) for turn in history)
        system = most_tokens(self.system)
        write = system if self.cache else 0
        prompt = system - write + most_tokens(question) + turns
        if not self.tools:
            return [Usage(prompt, MAX_TOKENS, cache_write_tokens=write)]
        longest = max(most_tokens(section.text) for section in self.tools.sections.values())
        prompt += most_tokens(json.dumps(DEFINITIONS)) + MAX_TOOL_CALLS * longest
        return [
            Usage(prompt + MAX_TOKENS * number, MAX_TOKENS, cache_write_tokens=write)
            for number in range(MAX_REQUESTS)
        ]

    def _loop(self, question: str, history: Sequence[dict], trace: Trace):
        messages = []
        for turn in history:
            messages.append({"role": "user", "content": turn["question"]})
            messages.append({"role": "assistant", "content": turn["answer"]})
        messages.append({"role": "user", "content": question})
        while True:
            response = self._request(messages, trace)
            if response.stop_reason != "tool_use" or len(trace.requests) == MAX_REQUESTS:
                return response
            results = [
                self._run_tool(block, trace)
                for block in response.content
                if block.type == "tool_use"
            ]
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": results})

    def _request(self, messages: list[dict], trace: Trace):
        system = {"type": "text", "text": self.system}
        if self.cache:
            system["cache_control"] = {"type": "ephemeral"}
        response = self.client.messages.create(
            model=self.model,
            max_tokens=MAX_TOKENS,
            system=[system],
            messages=messages,
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": self.schema},
            },
            **({"tools": DEFINITIONS} if self.tools else {}),
        )
        trace.requests.append(Usage.from_response(response.usage))
        return response

    def _run_tool(self, block, trace: Trace) -> dict:
        error = None
        if len(trace.tool_calls) >= MAX_TOOL_CALLS:
            error = "The limit of tool calls is reached. Answer with what you have read."
        else:
            try:
                content = self.tools.run(block.name, block.input)
            except ToolError as problem:
                error = str(problem)
        trace.tool_calls.append({"tool": block.name, "input": block.input, "error": error})
        return {
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": error or content,
            "is_error": error is not None,
        }
