# docs-agent-hub

One panel for the chats of [docs-agent-evals](https://github.com/crow-arrow/docs-agent-evals): upload
documents, set the address of the documentation website, read it again, and see which documents each chat
uses. The hub needs no key for the Claude API, and the chats keep working while it is off.

```bash
export DOCS_AGENT_HUB_PASSWORD=...    # at least 12 characters
uvx --from "docs-agent-hub @ git+https://github.com/crow-arrow/docs-agent-evals#subdirectory=hub" docs-agent-hub
```

The panel is at `http://localhost:8100`. Everything else is in
[the main README](https://github.com/crow-arrow/docs-agent-evals#the-hub).

[MIT license](LICENSE)
