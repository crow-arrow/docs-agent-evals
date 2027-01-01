"""The command line: docs-agent init, fetch, check, ask, run, mark, judge, compare and serve."""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import anthropic

from docs_agent.agent import Agent, UnusableResponse, build_rules
from docs_agent.compare import compare
from docs_agent.config import (
    CHARACTERS_PER_TOKEN,
    CONFIG_NAME,
    EFFORTS,
    FULL,
    FULL_MODE_TOKENS,
    MODES,
    PACKAGE_DIR,
    Config,
    load_config,
    load_documents,
)
from docs_agent.cost import load_prices, total_usd
from docs_agent.judge import Judge, judge_runs
from docs_agent.mark import mark, newest_run
from docs_agent.questions import all_cases, find_mistakes, load_set, read_jsonl
from docs_agent.run import highest_cost, run
from docs_agent.summary import format_summary
from docs_agent.website import WebsiteError, fetch_website, page_links, read_index

KEPT_TURNS = 4
CONFIG_VARIABLE = "DOCS_AGENT_CONFIG"
NO_KEY = "No access to the Claude API. Run: ant auth login, or set ANTHROPIC_API_KEY."


def init(args: argparse.Namespace) -> int:
    if not Path(args.docs).is_dir():
        raise SystemExit(f"No folder {args.docs}")
    target = args.config.parent
    files = {args.config: "docs-agent.toml", target / "questions.jsonl": "questions.jsonl"}
    existing = [str(file) for file in files if file.exists()]
    if existing:
        raise SystemExit(f"Already there, nothing changed: {', '.join(existing)}")
    folder = Path(args.docs).resolve()
    if folder.is_relative_to(target.resolve()):
        folder = folder.relative_to(target.resolve())
    target.mkdir(parents=True, exist_ok=True)
    for file, template in files.items():
        text = (PACKAGE_DIR / "template" / template).read_text(encoding="utf-8")
        text = text.replace("{folder}", json.dumps(folder.as_posix(), ensure_ascii=False)[1:-1])
        file.write_text(text, encoding="utf-8")
        print(f"Created {file}")
    print("Next: describe your documentation in docs-agent.toml, then run docs-agent check")
    return 0


def make_agent(config: Config, documents: dict[str, str], client, model: str, mode: str, args):
    effort = args.effort or config.effort
    rules = build_rules(config)
    with_sources = config.website is not None
    return Agent(client, documents, rules, model, mode, effort, args.cache, with_sources)


def fetch(args: argparse.Namespace) -> int:
    website = load_config(args.config).website
    if website is None:
        raise SystemExit("No website in [documents]")
    print(f"Reading {website.address}")
    try:
        report = fetch_website(website, lambda count, address: print(f"  {count} {address}"))
    except WebsiteError as error:
        raise SystemExit(f"Nothing changed. {error}") from None
    print(f"{report.pages} pages saved in {website.copy}")
    if report.failed:
        print("Not read:\n  " + "\n  ".join(report.failed), file=sys.stderr)
    if report.kept:
        print(f"{len(report.kept)} of them keep their text from before.", file=sys.stderr)
    if report.is_cut_off:
        print(f"Stopped at max_pages = {website.max_pages}. There are more.", file=sys.stderr)
    return 0


def serve(args: argparse.Namespace) -> int:
    if args.create and not args.config.exists():
        template = PACKAGE_DIR / "template" / "chat.toml"
        text = os.environ.get(CONFIG_VARIABLE) or template.read_text(encoding="utf-8")
        args.config.write_text(text, encoding="utf-8")
        print(f"Created {args.config}")
    try:
        import uvicorn

        from docs_agent.chat.app import create_app
    except ImportError:
        raise SystemExit('The chat needs more packages: install "docs-agent-evals[chat]"') from None
    uvicorn.run(create_app(args.config), host=args.host, port=args.port)
    return 0


def check(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    documents = load_documents(config)
    characters = sum(len(text) for text in documents.values())
    print(f"{len(documents)} documents, about {characters // CHARACTERS_PER_TOKEN:,} tokens")
    if config.mode == FULL and characters // CHARACTERS_PER_TOKEN > FULL_MODE_TOKENS:
        print('That is a lot for mode = "full". Compare it with mode = "search".')
    if config.website:
        print(f"{config.website.address} was read at {read_index(config.website)['fetched_at']}")
    for name in documents:
        print(f"  {name}")
    for name, file in config.question_sets.items():
        print(f"Question set {name}: {len(read_jsonl(file))} questions")
    mistakes = find_mistakes(config, documents)
    if mistakes:
        print("\nMistakes:\n  " + "\n  ".join(mistakes), file=sys.stderr)
        return 1
    print("No mistakes found.")
    return 0


def ask(args: argparse.Namespace, make_client) -> int:
    config = load_config(args.config)
    model = args.model or config.model
    prices = load_prices(model, config.prices)
    limit = config.run_usd if args.max_cost is None else args.max_cost
    documents = load_documents(config)
    agent = make_agent(config, documents, make_client(), model, args.mode or config.mode, args)
    links = page_links(config.website)
    if args.question:
        return 0 if answer(agent, args.question, [], prices, limit, links) else 1
    print("Ask a question. An empty line ends the conversation.")
    history: list[dict] = []
    while True:
        try:
            question = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not question:
            return 0
        text = answer(agent, question, history[-KEPT_TURNS:], prices, limit, links)
        if text:
            history.append({"question": question, "answer": text})


def answer(
    agent: Agent, question: str, history: list[dict], prices: dict, limit: float, links: dict
) -> str:
    """Print one answer with its cost. Without an answer, print the reason and return nothing."""
    highest = total_usd(agent.worst_case(question, history), prices)
    if highest > limit:
        print(
            f"Not asked: it could cost ${highest:.2f}, more than the limit of ${limit:g}.",
            file=sys.stderr,
        )
        return ""
    try:
        result = agent.answer(question, history)
    except (anthropic.APIError, UnusableResponse) as error:
        print(f"No answer. {type(error).__name__}: {error}", file=sys.stderr)
        return ""
    print(result.answer)
    for name in result.sources:
        print(links[name]["url"] if name in links else name)
    cost = total_usd(result.trace.requests, prices)
    print(f"\n[{result.trace.seconds:.1f} s, ${cost:.4f}]", file=sys.stderr)
    return result.answer


def run_set(args: argparse.Namespace, make_client) -> int:
    config = load_config(args.config)
    documents = load_documents(config)
    mistakes = find_mistakes(config, documents)
    if mistakes:
        raise SystemExit("Correct these mistakes first:\n  " + "\n  ".join(mistakes))
    cases = load_set(config, args.set)
    variants = [
        (model, mode, load_prices(model, config.prices))
        for model in dict.fromkeys(args.model or [config.model])
        for mode in dict.fromkeys(args.mode or [config.mode])
    ]
    limit = config.run_usd if args.max_cost is None else args.max_cost
    client = None if args.dry_run else make_client()
    code = 0
    for model, mode, prices in variants:
        agent = make_agent(config, documents, client, model, mode, args)
        print(f"\n{len(cases)} questions, {model}, mode {mode}")
        if args.dry_run:
            highest = highest_cost(agent, cases, prices)
            one = max(highest_cost(agent, [case], prices) for case in cases)
            print(
                f"Highest possible cost: ${min(highest, limit):.2f}. A normal run costs much less."
            )
            if one > limit:
                print(f"The limit of ${limit:g} is too low: one question could cost ${one:.2f}.")
            continue
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H%M%SZ")
        run_dir = config.results / f"{now}_{args.set}_{model}_{mode}"
        about = {"set": args.set, "rules": config.rules_file.stem, "tone_setting": config.tone}
        try:
            summary = run(agent, cases, prices, limit, run_dir, about)
        except TypeError:
            if not any(run_dir.iterdir()):
                run_dir.rmdir()
            raise
        print("\n" + format_summary(summary))
        print(f"Results: {run_dir}")
        if summary["to_mark_by_hand"]:
            several = " --all" if len(variants) > 1 else ""
            print(f"Next: docs-agent mark (by hand) or docs-agent judge{several} (by a model)")
        if summary["stopped"]:
            print(f"STOPPED EARLY: {summary['stopped']}", file=sys.stderr)
            print(f"Not asked: {summary['not_asked']}", file=sys.stderr)
            code = 1
    return code


def mark_newest(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    run_dir = args.run_folder or newest_run(config.results)
    if run_dir is None or not (run_dir / "results.jsonl").exists():
        raise SystemExit(f"No results in {run_dir or config.results}")
    mark(run_dir, all_cases(config), args.redo)
    return 0


def judge(args: argparse.Namespace, make_client, poll_seconds: float) -> int:
    config = load_config(args.config)
    model = args.model or config.judge_model
    rules = config.judge_rules_file.read_text(encoding="utf-8").strip()
    if args.all:
        run_dirs = sorted(path.parent for path in config.results.glob("*/results.jsonl"))
    else:
        newest = newest_run(config.results)
        run_dirs = [newest] if newest else []
    tone_rules = ""
    if config.check_tone:
        tone_rules = config.tone_rules_file.read_text(encoding="utf-8").strip()
    controls, tone_controls = [], []
    if args.controls:
        if config.controls_file is None and config.tone_controls_file is None:
            raise SystemExit("--controls needs a file: controls or tone_controls in [judge]")
        mistakes = find_mistakes(config, load_documents(config))
        if mistakes:
            raise SystemExit("Correct these mistakes first:\n  " + "\n  ".join(mistakes))
        controls = read_jsonl(config.controls_file) if config.controls_file else []
        if tone_rules and config.tone_controls_file:
            tone_controls = [
                {**control, "tone": control.get("tone") or config.tone}
                for control in read_jsonl(config.tone_controls_file)
            ]
    return judge_runs(
        Judge(model, rules, load_prices(model, config.prices), tone_rules),
        config.results,
        run_dirs,
        controls,
        tone_controls,
        all_cases(config),
        config.judge_usd if args.max_cost is None else args.max_cost,
        make_client,
        args.dry_run,
        poll_seconds,
    )


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="docs-agent", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=text, description=text)
        added.add_argument(
            "--config", type=Path, default=Path(CONFIG_NAME), help=f"default: {CONFIG_NAME}"
        )
        return added

    def agent_options(added: argparse.ArgumentParser, **several) -> None:
        added.add_argument("--model", **several)
        added.add_argument("--mode", choices=MODES, **several)
        added.add_argument("--effort", choices=EFFORTS)
        added.add_argument("--max-cost", type=float, help="US dollars, instead of [limits]")
        added.add_argument(
            "--cache",
            action=argparse.BooleanOptionalAction,
            default=True,
            help="keep the fixed part of the prompt in the API cache (default)",
        )

    added = command("init", "create docs-agent.toml and questions.jsonl")
    added.add_argument("--docs", required=True, help="the folder with your documents")
    command("check", "list the documents and find mistakes in the questions, free of charge")
    command("fetch", "read the website in [documents] again and replace the local copy")
    added = command("ask", "answer one question, or have a conversation")
    added.add_argument("question", nargs="?")
    agent_options(added)
    added = command("run", "ask the questions of one set and score the answers")
    added.add_argument("--set", default="main", help="a name in [questions], default main")
    added.add_argument("--dry-run", action="store_true", help="show the cost limit, call nothing")
    agent_options(added, action="append", metavar="NAME")
    added = command("mark", "mark the free-text answers by hand")
    added.add_argument("run_folder", type=Path, nargs="?", help="default: the newest run")
    added.add_argument("--redo", metavar="ID", help="mark this question again")
    added = command("judge", "let a second model mark the free-text answers")
    added.add_argument("--model")
    added.add_argument("--all", action="store_true", help="every run, not only the newest")
    added.add_argument("--controls", action="store_true", help="also judge the prepared answers")
    added.add_argument("--max-cost", type=float, help="US dollars, instead of [limits]")
    added.add_argument("--dry-run", action="store_true", help="show the cost limit, send nothing")
    command("compare", "show all runs side by side")
    added = command("serve", "start the chat as a web service")
    added.add_argument("--create", action="store_true", help="create the config if there is none")
    added.add_argument("--host", default="127.0.0.1", help="default: 127.0.0.1, only this computer")
    port = os.environ.get("PORT", "8000")
    added.add_argument("--port", type=int, default=port, help="default: PORT, or 8000")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, client=None, poll_seconds: float = 15) -> int:
    args = parse_args(argv)

    def make_client():
        return client or anthropic.Anthropic()

    try:
        match args.command:
            case "init":
                return init(args)
            case "check":
                return check(args)
            case "fetch":
                return fetch(args)
            case "serve":
                return serve(args)
            case "ask":
                return ask(args, make_client)
            case "run":
                return run_set(args, make_client)
            case "mark":
                return mark_newest(args)
            case "judge":
                return judge(args, make_client, poll_seconds)
        compare(load_config(args.config).results)
        return 0
    except TypeError as error:
        if "authentication" not in str(error):
            raise
        print(NO_KEY, file=sys.stderr)
        return 1
