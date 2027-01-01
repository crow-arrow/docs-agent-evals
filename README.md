# docs-agent-evals

Point it at your documentation, a folder or a website, and get three things:

- **an agent** that answers questions from these documents, and says so when they do not have the
  answer,
- **a test suite** that measures how often it is right, what an answer costs and how long it takes,
  so that you can compare models and settings with numbers. A second model also checks the tone,
- **a chat** for your website, added with one line of HTML. [A hub](#the-hub), installed on its own,
  manages the documents of one or several chats.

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

The documents are text files in UTF-8. Convert PDF or HTML files first, or upload them in the
[hub](#the-hub). Hidden folders and
`node_modules` are left out. The text of the documents goes to the Claude API, so exclude everything
that must not leave your computer. `docs-agent check` lists the files that are used.

| Setting | Meaning |
|---|---|
| `[documents] website`, `max_pages`, `refresh_hours`, `internal_network` | A website as the source, see [below](#use-a-documentation-website) |
| `[agent] effort` | How much the model thinks: `low`, `medium` (default), `high`, `xhigh`, `max` |
| `[agent] tone` | How the answers should sound, see [below](#set-the-tone) |
| `[agent] rules_file` | Your own file in place of the general rules. It needs `{tone}` where the tone belongs |
| `[agent] extra_rules` | Your rules for the answers, added to [the general ones](docs_agent/rules.md) |
| `[questions]` | Question sets: a name and a file for each |
| `[judge] model`, `rules_file`, `controls` | The model that marks free-text answers, its rules, and prepared answers that test it |
| `[judge] check_tone`, `tone_rules_file`, `tone_controls` | The same for the tone. `check_tone = false` switches this check off |
| `[limits] run_usd`, `judge_usd` | The highest cost of one run and of one batch of the judge, 2 US dollars each by default |
| `[uploads]` | The limits for a file from the hub, see [below](#limits-for-files) |
| `[results] folder` | Where the runs are saved, `results` by default |
| `[prices."MODEL"]` | `input`, `output`, `cache_write` and `cache_read` in US dollars per million tokens, for a model that is not in [prices.toml](docs_agent/prices.toml) |

## Use a documentation website

Give an address in place of the folder, or both:

```toml
[documents]
website = "https://docs.example.com/guide/"
max_pages = 300
```

```bash
docs-agent fetch
docs-agent check
```

`fetch` finds the pages below this address through the sitemap and the links, turns them into Markdown
without the menus, and saves them in `.docs-agent/website`. The commands use this copy, so all questions
of a run are asked about the same text. Run `fetch` again when the website has changed. The running
[chat](#the-chat) does this by itself, every 24 hours or as `refresh_hours` says. With a website, an
answer also names the pages that it comes from.

- `fetch` follows `robots.txt` and makes at most five requests a second.
- When a page cannot be read for a moment, its text from before stays. When the page is gone, it is
  removed from the copy.
- Pages that need a sign-in, pages with `?` in the address and websites that build their text with
  JavaScript are not read.
- Addresses in an internal network are refused, so that nobody can use the hub to look into your
  network. Set `internal_network = true` for a wiki inside your own network, or when your computer
  reaches the internet only through a proxy.

Documents from the website are named `website/...`, for example in `sources` and `exclude`.

## The chat

![The chat on the example website](docs/chat.png)

```bash
cd docs-agent-evals/examples/lanternfish
export ANTHROPIC_API_KEY=...
uv run docs-agent serve                         # the chat: http://localhost:8000
python3 -m http.server 8001 -d website          # in a second terminal
```

`http://localhost:8001` is a website with the chat on it, and `http://localhost:8000` is the same chat as
a page of its own. Each answer costs the same as with `docs-agent ask`.

[Install the chat and the hub](#install-the-chat-and-the-hub) shows how to start your own.

### Put it on a website

Add this line to the pages, with the address of your service:

```html
<script src="https://chat.example.com/widget.js" async></script>
```

and allow the website in the config:

```toml
[chat]
sites = ["https://www.example.com"]
accent = "#0f8f83"
languages = ["en", "de"]
privacy_url = "https://www.example.com/privacy"

[chat.texts.en]
title = "Ask about Lanternfish"
greeting = "What would you like to know?"
questions = [{ label = "Back up", question = "How do I back up the server?" }]
```

The chat runs in an iframe, so its styles and those of the website do not touch each other. The browser
shows it only on the websites in `sites`. The texts are in English. With `languages`, the chat can also be
in German and Spanish, or in any language for which you write
[the texts](docs_agent/chat/texts.json). The hub is in English.

The chat takes the language of the page (`<html lang>`) and the light or dark theme of the visitor. A
website can set both on the script and change them at any time: `data-lang="de"`, `data-theme="dark"`. If
the website has a Content Security Policy, allow the service in `script-src` and `frame-src`. To show the
chat inside a page instead of behind a button, use `<iframe src="https://chat.example.com/">`.

| Setting in `[chat]` | Meaning |
|---|---|
| `sites` | The websites that may show the chat, such as `https://www.example.com` or `https://*.example.com` |
| `accent`, `theme`, `position` | The colour, `auto`, `light` or `dark`, and `right` or `left` |
| `languages`, `texts` | The languages, the first one is the default, and your own texts |
| `privacy_url` | A link below the question field |
| `visitor_questions`, `day_questions` | The most questions a day for one visitor (30) and for all (200) |
| `visitor_ip_header` | The header with the address of the visitor, see [below](#on-a-server) |
| `database` | The file that counts the questions, `chat-limits.sqlite` by default |

Every question costs you money. Before each one, the visitor's browser solves a small task
([ALTCHA](https://altcha.org), without a third party), and the limits count the address and the browser of
the visitor. The database keeps codes that change every day, and no IP address and no question. The
earlier chats are only in the visitor's browser. The question and the last four turns go to the Claude
API, so mention this in your privacy policy.

### The hub

The hub is a panel for the documents of one or several agents. For each agent, you can upload files
(Markdown, text, HTML, PDF and Word), set the address of the documentation website, read it again and see
which documents the chat uses. A change works at once, without a restart. Scanned PDF files have no text
and are refused. When the documents become larger than about 100,000 tokens, the chat changes to the mode
`search`.

![The hub with the documents of one agent](docs/hub.png)

| | Agent | Hub |
|---|---|---|
| Does | answers questions, serves the chat, keeps the documents, reads the website | shows and changes what the agents use |
| Needs | the key for the Claude API | a password and the token of each agent |
| When it is off | its chat does not answer | every chat works as before |

The hub sends its requests to the agents, so an agent needs no connection to the hub. Each agent has its
own token in `DOCS_AGENT_TOKEN`. Without one, an agent refuses every change from outside. When you add an
agent, the hub makes a token and shows it once. Use `https` for every address outside your own network,
because the token is in each request.

What the hub changes is saved by the agent, in the folder `.docs-agent` next to its config or in
[Postgres](#choose-a-host). The address of a website from the hub is used in place of the one in the config.
The hub itself keeps only the list of the agents with their tokens, in the file `docs-agent-hub.sqlite`.

#### Limits for files

A separate process without any key reads each file, so a damaged file cannot stop the chat. A file above
a limit is refused as a whole, and the hub says which limit it was. You can change each one in the config
of the agent:

```toml
[uploads]
max_file_mb = 4              # 100 at most
max_pages = 300              # of a PDF
max_characters = 2_000_000   # of the text in the file
max_seconds = 120            # to read the file
max_memory_mb = 150          # to read the file, only on Linux and in Docker
```

These defaults stay below the limits of [Vercel](https://vercel.com/docs/functions/limitations) (4.5 MB and
300 seconds for each request) and of the
[smallest container](https://developers.cloudflare.com/containers/platform/limits/) of Cloudflare (256 MiB
of memory). On your own server, you can raise them.

Agent and hub check the token or the sign-in before they accept a file, and they stop every request that is
larger than it may be.

## Install the chat and the hub

You can install each part on its own, on the same computer or on different ones, with Docker or as a
program.

### With Docker

```bash
git clone https://github.com/crow-arrow/docs-agent-evals
cd docs-agent-evals
cp .env.example .env    # the API key, a password, and a token from: openssl rand -hex 32
mkdir -p data/agent data/hub
docker compose up -d --build
```

The chat is at `http://localhost:8000` and the hub at `http://localhost:8100`, with this agent already in
its list. To install only one of them, add its name: `docker compose up -d --build agent` or `hub`. For a
hub without the agent next to it, write `DOCS_AGENT_HUB_AGENT=` into `.env`.

The first start creates `data/agent/docs-agent.toml`. Describe your documentation there, allow your
websites in `sites`, and restart with `docker compose restart agent`. Everything that must survive an update
is in `data`, so this folder is also the backup. On Linux, it must belong to the user with the id 1000.

The tests run in the same container, or [without Docker](#try-the-example):

```bash
docker compose exec agent docs-agent check
```

### With one command

[uv](https://docs.astral.sh/uv/) starts each part with one command and also gets Python if it is missing:

```bash
export ANTHROPIC_API_KEY=... DOCS_AGENT_TOKEN=...
uvx --from "docs-agent-evals[chat] @ git+https://github.com/crow-arrow/docs-agent-evals" docs-agent serve --create
```

```bash
export DOCS_AGENT_HUB_PASSWORD=...
uvx --from "docs-agent-hub @ git+https://github.com/crow-arrow/docs-agent-evals#subdirectory=hub" docs-agent-hub
```

Both keep their files in the current folder. `--create` writes a small `docs-agent.toml` if there is none.

To keep a part running after a restart of the computer, install it with `uv tool install` or `pipx install`
in place of `uvx --from`, and let the system start it. On Linux, as
`~/.config/systemd/user/docs-agent.service`:

```ini
[Service]
WorkingDirectory=%h/docs-agent
EnvironmentFile=%h/docs-agent/.env
ExecStart=%h/.local/bin/docs-agent serve --create
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now docs-agent
loginctl enable-linger      # also runs while you are not signed in
```

For the hub, use its own folder and `ExecStart=%h/.local/bin/docs-agent-hub`.

### On a server

Put a reverse proxy with HTTPS in front of both: without HTTPS, browsers do not let the chat solve its
task. The containers listen only on the address `127.0.0.1` of the server.

The limits need the address of the visitor. Behind a proxy, set `visitor_ip_header` in `[chat]`, and
`DOCS_AGENT_HUB_IP_HEADER` for the wrong passwords of the hub, for example to `x-forwarded-for`. The last
address in it counts, because the nearest proxy has written that one. Set it only behind a proxy, because
otherwise visitors can write the header themselves. With Docker, set `DOCS_AGENT_HUB_CHAT` in `.env` to the
public address of the chat.

Start only one process for each config, or use [Postgres](#choose-a-host).

### Choose a host

Both images run with a disk or without one. Without a disk, set `DATABASE_URL` to a Postgres database: it
then keeps the uploaded files, the copy of the website, the counts and the list of the hub. Several
containers of one agent can then run at the same time. Give each agent its own database.

| Host | Keeps the files in | Set for the agent |
|---|---|---|
| Your own server, a VPS or a computer at home | the folder `data` | [`compose.yaml`](compose.yaml) as it is |
| Vercel, with its [container runtime](https://vercel.com/docs/functions/runtimes/container) (Beta) | Postgres | `DATABASE_URL`, `DOCS_AGENT_CONFIG`, `PORT=8000`, `CRON_SECRET`, and `visitor_ip_header = "x-forwarded-for"` in the config |
| Cloudflare [Containers](https://developers.cloudflare.com/containers/) | Postgres | the same without `PORT`, and a Worker in front that starts the container, lets it use the internet and passes the requests on to port 8000. `visitor_ip_header = "cf-connecting-ip"` |

The first row is tested. For Vercel and Cloudflare, the image is tested without a disk and with Postgres,
but not yet on these hosts themselves.

| Variable of the agent | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | The key for the Claude API |
| `DOCS_AGENT_TOKEN` | At least 32 characters. Lets a hub manage the agent |
| `DATABASE_URL` | A Postgres database, in place of the disk |
| `DOCS_AGENT_CONFIG` | The whole text of `docs-agent.toml`. `serve --create` writes it to the file if there is none |
| `PORT` | The port of the service, 8000 by default |
| `CRON_SECRET` | At least 16 characters. Switches on `GET /refresh`, which reads the website again |

A host that stops the container between two questions cannot read the website again by itself. Let its
scheduler call `/refresh` of the agent once a day with the header `Authorization: Bearer <CRON_SECRET>`. Vercel sends
this header by itself when `vercel.json` has
`{"crons": [{"path": "/refresh", "schedule": "0 4 * * *"}]}`. The whole website must be read within the
time that the host allows for one request, 5 minutes on Vercel. Lower `max_pages` if it takes longer.

| Variable of the hub | Meaning |
|---|---|
| `DOCS_AGENT_HUB_PASSWORD` | At least 12 characters. The password of the panel |
| `DOCS_AGENT_HUB_AGENT`, `DOCS_AGENT_TOKEN` | The address and the token of an agent that is in the list from the start |
| `DOCS_AGENT_HUB_CHAT` | The public address of its chat, if it is a different one |
| `DOCS_AGENT_HUB_IP_HEADER` | The header with the address of the visitor, only behind a proxy |
| `DATABASE_URL`, `PORT` | As for the agent. The port is 8100 by default |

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

The tests with Postgres run when `TEST_DATABASE_URL` is set. They delete the tables of the agent
and the hub in it.

[MIT license](LICENSE). The icons of the chat are from [Lucide](https://lucide.dev)
([license](docs_agent/chat/static/icons.LICENSE)).
