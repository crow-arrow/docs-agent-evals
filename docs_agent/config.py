"""Reads docs-agent.toml. Every path in it is relative to the file itself."""

import tomllib
from dataclasses import dataclass, field, replace
from fnmatch import fnmatch
from pathlib import Path

FULL = "full"
SEARCH = "search"
MODES = (FULL, SEARCH)
EFFORTS = ("low", "medium", "high", "xhigh", "max")

CONFIG_NAME = "docs-agent.toml"
PACKAGE_DIR = Path(__file__).resolve().parent
RULES_FILE = PACKAGE_DIR / "rules.md"
JUDGE_FILE = PACKAGE_DIR / "judge.md"
TONE_JUDGE_FILE = PACKAGE_DIR / "tone.md"

DEFAULT_TONE = (
    "Clear, friendly and calm, like a helpful colleague who knows the subject well. Plain, "
    "everyday words and no marketing. Never blames or lectures the reader. When the documents do "
    "not have the answer, says so openly and without a long apology."
)

KEYS = {
    "documents": {"folder", "include", "exclude"},
    "agent": {
        *("subject", "audience", "model", "mode", "effort", "max_words"),
        *("tone", "extra_rules", "rules_file"),
    },
    "questions": None,
    "judge": {"model", "rules_file", "controls", "check_tone", "tone_rules_file", "tone_controls"},
    "limits": {"run_usd", "judge_usd"},
    "results": {"folder"},
    "prices": None,
}


@dataclass(frozen=True)
class Config:
    folder: Path
    subject: str
    audience: str = "people who use it"
    include: tuple[str, ...] = ("**/*.md", "**/*.mdx", "**/*.txt")
    exclude: tuple[str, ...] = ()
    model: str = "claude-haiku-5-5"
    mode: str = FULL
    effort: str = "medium"
    max_words: int = 80
    tone: str = DEFAULT_TONE
    extra_rules: tuple[str, ...] = ()
    rules_file: Path = RULES_FILE
    question_sets: dict[str, Path] = field(default_factory=dict)
    judge_model: str = "claude-sonnet-5-6"
    judge_rules_file: Path = JUDGE_FILE
    controls_file: Path | None = None
    check_tone: bool = True
    tone_rules_file: Path = TONE_JUDGE_FILE
    tone_controls_file: Path | None = None
    run_usd: float = 2.0
    judge_usd: float = 2.0
    results: Path = Path("results")
    prices: dict = field(default_factory=dict)


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise SystemExit(f"No {path}. Create one with: docs-agent init --docs FOLDER")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise SystemExit(f"{path}: {error}") from None
    _refuse_unknown_keys(path, data)

    root = path.resolve().parent
    documents, agent, judge = (data.get(name, {}) for name in ("documents", "agent", "judge"))
    for table, key in (("documents", "folder"), ("agent", "subject")):
        if not data.get(table, {}).get(key):
            raise SystemExit(f"{path}: [{table}] needs {key}")
    limits = data.get("limits", {})
    values = {
        "folder": root / documents["folder"],
        "include": _strings(path, documents, "include"),
        "exclude": _strings(path, documents, "exclude"),
        "subject": agent["subject"],
        "extra_rules": _strings(path, agent, "extra_rules"),
        "tone": _tone(path, agent),
        **{key: agent.get(key) for key in ("audience", "model", "mode", "effort", "max_words")},
        "rules_file": _file(root, agent.get("rules_file")),
        "question_sets": {name: root / file for name, file in data.get("questions", {}).items()},
        "judge_model": judge.get("model"),
        "judge_rules_file": _file(root, judge.get("rules_file")),
        "controls_file": _file(root, judge.get("controls")),
        "check_tone": judge.get("check_tone"),
        "tone_rules_file": _file(root, judge.get("tone_rules_file")),
        "tone_controls_file": _file(root, judge.get("tone_controls")),
        "run_usd": limits.get("run_usd"),
        "judge_usd": limits.get("judge_usd"),
        "results": root / data.get("results", {}).get("folder", "results"),
        "prices": data.get("prices"),
    }
    config = Config(**{key: value for key, value in values.items() if value is not None})
    if "{tone}" not in config.rules_file.read_text(encoding="utf-8"):
        if agent.get("tone"):
            raise SystemExit(f"{config.rules_file}: needs {{tone}} where the tone belongs")
        config = replace(config, tone="")
    if config.mode not in MODES:
        raise SystemExit(f"{path}: mode must be one of {', '.join(MODES)}")
    if not isinstance(config.check_tone, bool):
        raise SystemExit(f"{path}: check_tone must be true or false")
    if config.effort not in EFFORTS:
        raise SystemExit(f"{path}: effort must be one of {', '.join(EFFORTS)}")
    return config


def load_documents(config: Config) -> dict[str, str]:
    """The text of every document by its path. Hidden folders and node_modules are left out."""
    if not config.folder.is_dir():
        raise SystemExit(f"No folder {config.folder}")
    files = {file for pattern in config.include for file in config.folder.glob(pattern)}
    documents = {}
    for file in sorted(files):
        name = file.relative_to(config.folder).as_posix()
        hidden = any(part.startswith(".") or part == "node_modules" for part in name.split("/"))
        if hidden or not file.is_file() or any(fnmatch(name, rule) for rule in config.exclude):
            continue
        try:
            text = file.read_text(encoding="utf-8-sig").strip()
        except UnicodeDecodeError:
            raise SystemExit(f"{file} is not UTF-8 text. Convert it or exclude it.") from None
        if text:
            documents[name] = text
    if not documents:
        raise SystemExit(f"No documents in {config.folder} for {', '.join(config.include)}")
    return documents


def _refuse_unknown_keys(path: Path, data: dict) -> None:
    for table, content in data.items():
        if table not in KEYS or not isinstance(content, dict):
            raise SystemExit(f"{path}: unknown setting {table}. Known: {', '.join(KEYS)}")
        unknown = set(content) - KEYS[table] if KEYS[table] else set()
        if unknown:
            raise SystemExit(f"{path}: unknown setting in [{table}]: {', '.join(sorted(unknown))}")


def _strings(path: Path, table: dict, key: str) -> tuple[str, ...] | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise SystemExit(f"{path}: {key} must be a list of strings")
    return tuple(value)


def _tone(path: Path, agent: dict) -> str | None:
    tone = agent.get("tone")
    if tone is None:
        return None
    if not isinstance(tone, str):
        raise SystemExit(f"{path}: tone must be a text. An empty one switches it off")
    return " ".join(tone.split())


def _file(root: Path, name: str | None) -> Path | None:
    if name is None:
        return None
    file = root / name
    if not file.is_file():
        raise SystemExit(f"No file {file}")
    return file
