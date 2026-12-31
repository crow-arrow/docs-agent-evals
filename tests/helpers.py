import json
from types import SimpleNamespace


def reply(
    short_answer="8480",
    found=True,
    stop_reason="end_turn",
    text=None,
    tokens=(1000, 100),
    cached=(None, 0),
):
    fields = {"answer": "A full answer.", "short_answer": short_answer, "found_in_documents": found}
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=json.dumps(fields) if text is None else text),
        ],
        usage=SimpleNamespace(
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            cache_creation_input_tokens=cached[0],
            cache_read_input_tokens=cached[1],
        ),
    )


def tool_reply(*calls, tokens=(500, 50)):
    message = reply(stop_reason="tool_use", tokens=tokens)
    message.content = [message.content[0]] + [
        SimpleNamespace(type="tool_use", id=f"call_{number}", name=name, input=arguments)
        for number, (name, arguments) in enumerate(calls)
    ]
    return message


class FakeClient:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request):
        self.requests.append(request)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
