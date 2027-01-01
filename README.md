# docs-agent-evals

Point it at a folder of documentation and get two things:

- **an agent** that answers questions from these documents, and says so when they do not have the
  answer,
- **a test suite** that measures how often it is right, what an answer costs and how long it takes,
  so that you can compare models and settings with numbers. A second model also checks the tone.

Everything about your documentation is in one file, `docs-agent.toml`. There is no code to change. The
agent and the judge run on Claude models.

## Try the example

You need [uv](https://docs.astral.sh/uv/) and access to the Claude API.

```bash
git clone https://github.com/crow-arrow/docs-agent-evals
cd docs-agent-evals/examples/lanternfish
uv run docs-agent check           # free: lists the documents, finds mistakes in the questions
uv run docs-agent run --dry-run   # free: the highest possible cost of a run

ant auth login                    # or set ANTHROPIC_API_KEY
uv run docs-agent ask "How do I back up the server?"
uv run docs-agent run
```

`ant` is the [Claude CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart).
Lanternfish is a made-up product with five short documents and 18 questions. Without a question,
`docs-agent ask` starts a conversation.

### Results of the example

One run on 2026-12-31 with Claude Haiku 5.5 in the mode `full`, marked by Claude Sonnet 5.6:

| Measure | Result |
|---|---|
| Correct answers | 14 of 14 |
| Answers in the right tone | 14 of 14 |
| Made-up answers | 0 of 3 questions that the documents cannot answer |
| Answers longer than the 80 words of `max_words` | 2 of 14 |
| Median time of an answer | 1.2 s, slowest 4.4 s |
| Cost | $0.003 for the 14 answers, $0.058 for the judge with its prepared answers |
| Prepared answers that the judge marked right | 10 of 10 for the facts, 11 of 11 for the tone |

An earlier run without the tone setting had 13 of 14. One question more or less can be chance, so this
does not show that the tone made the answers better. With 14 easy questions, the table only shows that
the example works. It says little about your documentation.

## Use your own documentation

```bash
uv tool install git+https://github.com/crow-arrow/docs-agent-evals
cd your-project
docs-agent init --docs docs
docs-agent check
docs-agent ask "Your first question"
```

`init` creates `docs-agent.toml` and `questions.jsonl` and never replaces a file. Then describe your
documentation in the config:

```toml
[documents]
folder = "docs"
include = ["**/*.md", "**/*.mdx", "**/*.txt"]
exclude = ["archive/*"]

[agent]
subject = "Lanternfish, a small status page server"
audience = "administrators who run it"
model = "claude-haiku-5-5"
mode = "full"
max_words = 80
tone = "Clear, friendly and calm. Plain, everyday words and no marketing."
extra_rules = ["When an answer contains a command, put it in a code block."]
```

The documents are text files in UTF-8. Convert PDF or HTML files first. Hidden folders and
`node_modules` are left out. The text of the documents goes to the Claude API, so exclude everything
that must not leave your computer. `docs-agent check` lists the files that are used.

| Setting | Meaning |
|---|---|
| `[agent] effort` | How much the model thinks: `low`, `medium` (default), `high`, `xhigh`, `max` |
| `[agent] tone` | How the answers should sound, see [below](#set-the-tone) |
| `[agent] rules_file` | Your own file in place of the general rules. It needs `{tone}` where the tone belongs |
| `[agent] extra_rules` | Your rules for the answers, added to [the general ones](docs_agent/rules.md) |
| `[questions]` | Question sets: a name and a file for each |
| `[judge] model`, `rules_file`, `controls` | The model that marks free-text answers, its rules, and prepared answers that test it |
| `[judge] check_tone`, `tone_rules_file`, `tone_controls` | The same for the tone. `check_tone = false` switches this check off |
| `[limits] run_usd`, `judge_usd` | The highest cost of one run and of one batch of the judge, 2 US dollars each by default |
| `[results] folder` | Where the runs are saved, `results` by default |
| `[prices."MODEL"]` | `input`, `output`, `cache_write` and `cache_read` in US dollars per million tokens, for a model that is not in [prices.toml](docs_agent/prices.toml) |

## Set the tone

Describe in your own words how the answers should sound:

```toml
[agent]
tone = "Formal and brief, as in a bank. Addresses the reader politely and never jokes."
```

Without this setting, the agent uses the default: clear, friendly and calm, like a helpful colleague,
in plain words, without marketing, and open about what the documents do not say. The full text is in
the config that `init` creates. An empty text, `tone = ""`, leaves the tone out of the prompt and out
of the check.

The tone changes only how something is said. The agent is told never to change a fact, a limit or a
command for it. The judge gives the tone [its own score](#the-tone), so a run shows whether a new tone
made the answers less accurate.

## Two modes

- `full`: every document is in the prompt, and one request gives the answer. The API keeps the prompt
  in its cache for 5 minutes, so the next questions are cheaper. This is the better start for
  documentation of up to about 100,000 tokens. `docs-agent check` shows an estimate.
- `search`: the prompt has only the list of the documents. The model searches for sections and reads
  them until it can answer. Use it for larger documentation. The search matches words, with BM25
  ranking and without a vector database. It splits words at spaces, so it does not work well for
  languages without them, such as Chinese or Japanese.

The tests show which mode is better for your documents:

```bash
docs-agent run --mode full --mode search --model claude-haiku-5-5 --model claude-sonnet-5-6
docs-agent judge --all
docs-agent compare
```

This asks all questions four times, once for each pair of a mode and a model. The cost limit holds for
each of the four runs.

## Write questions

One JSON object on each line. A question has one of three types:

```json
{"id": 1, "type": "direct", "question": "On which port does the page listen?", "accepted": ["8480", "port 8480"], "sources": ["configuration.md#Server settings"]}
{"id": 2, "type": "free_text", "question": "Why do messages arrive during quiet hours?", "facts": ["quiet hours work for email only"], "sources": ["alerts.md#Quiet hours"]}
{"id": 3, "type": "not_in_documents", "question": "How much does a licence cost?"}
```

| Type | How the answer is marked |
|---|---|
| `direct` | By code: the short answer must equal one of the `accepted` forms |
| `free_text` | By you (`docs-agent mark`) or a second model (`docs-agent judge`): every fact must be there, and nothing may contradict one |
| `not_in_documents` | By code: the agent must say that the documents do not have the answer |

These keys are optional:

- `sources`: the sections that hold the answer, as `file.md#Heading` with a level 2 heading, or with
  the title of the document for the text before the first one. In the mode `search`, code checks that
  the agent opened one of them.
- `history`: earlier turns, `[{"question": "...", "answer": "..."}]`, to test follow-up questions.
- `max_words`: the longest answer that you accept. `more_detail` also asks for more words than the
  answer before had.
- `language`: `en` or `de`. Code checks that no sentence of the answer is in the other one or in
  another script.

Good questions need facts from two places, touch a limit such as "only for email", or ask for
something that sounds likely but is not in the documents. Write some from real questions of your
users, not only from the text.

## The judge

`docs-agent judge` sends the free-text answers of the newest run to a second model as one batch,
which costs half the normal price. A batch often takes less than an hour, but it can take up to a
day. If you stop the command, the next call collects the same batch and does not pay twice.

A judge makes mistakes too. Mark at least 20 answers by hand with `docs-agent mark`, before you look at
its marks. The judge then prints how often it agrees with you. Do not trust its scores below 90%
agreement. `--controls` also sends prepared good and bad answers whose right mark is known, such as
[these](examples/lanternfish/judge-controls.jsonl). A mark by hand always wins.

### The tone

The judge also reads every answer of the run, not only the free-text ones, and decides whether it fits
the tone that the run was asked with. This is a separate request, and the score stands on its own: an
answer in the wrong tone still counts as correct, and a wrong answer can have the right tone. For each
answer that does not fit, the judge prints a reason.

Tone is a matter of taste, and there are no marks by hand for it. Read the reasons in `tone.jsonl`
before you trust the score, and use `--controls` with
[answers in a good and a bad tone](examples/lanternfish/tone-controls.jsonl). When you change the
default tone, change these answers too, or give each one its own `tone`.

## Results

Each run has its own folder with `results.jsonl` (every answer with its tokens, cost and time),
`summary.json` and, if needed, `errors.jsonl`, `marks.jsonl`, `judge.jsonl` and `tone.jsonl`.
Errors, such as a network failure or a cut-off reply, are counted apart from wrong answers.

A run stops before the next question could pass the cost limit. It counts with the longest possible
answer, so it can stop while the real cost is still far below the limit. Raise the limit then.

When a correct answer was marked wrong because its form was missing, add the form to `accepted`. The
next `mark` or `judge` counts the run again, and the summary keeps the first score next to the new
one.

## Limits

- With few questions, small differences mean nothing: in a set of 20, one question is 5 points.
- Made-up answers are counted only for the `not_in_documents` questions. The judge does not look for
  extra claims in the other answers.
- A direct "No, only Linux" counts as "No". This rule exists only for English.
- The prices are a copy from the date in [prices.toml](docs_agent/prices.toml). Check them before you
  rely on the costs.

## Development

```bash
uv run pytest        # calls no model
uv run ruff check .
```

[MIT license](LICENSE)
