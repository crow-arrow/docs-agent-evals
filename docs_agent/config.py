"""Reads docs-agent.toml. Every path in it is relative to the file itself.

What a hub changes is in the folder .docs-agent next to it: the uploaded documents, and
the address of a website, which replaces the one in the file.
"""

import json
import tomllib
from dataclasses import dataclass, field, replace
from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import urlsplit

from docs_agent.website import Website, load_copy

FULL = "full"
SEARCH = "search"
MODES = (FULL, SEARCH)
EFFORTS = ("low", "medium", "high", "xhigh", "max")

CHARACTERS_PER_TOKEN = 4
FULL_MODE_TOKENS = 100_000

CONFIG_NAME = "docs-agent.toml"
STATE_FOLDER = ".docs-agent"
UPLOADS = "uploads"
CHOICES_NAME = "choices.json"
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
    "documents": {
        *("folder", "include", "exclude"),
        *("website", "max_pages", "refresh_hours", "internal_network"),
    },
    "agent": {
        *("subject", "audience", "model", "mode", "effort", "max_words"),
        *("tone", "extra_rules", "rules_file"),
    },
    "questions": None,
    "judge": {"model", "rules_file", "controls", "check_tone", "tone_rules_file", "tone_controls"},
    "limits": {"run_usd", "judge_usd"},
    "results": {"folder"},
    "prices": None,
    "chat": None,
    "uploads": {"max_file_mb", "max_seconds", "max_memory_mb", "max_pages", "max_characters"},
}
LARGEST_FILE_MB = 100


@dataclass(frozen=True)
class UploadLimits:
    """What one uploaded file may be and may need. A file above a limit is refused as a whole.

    The defaults stay below what Vercel and the smallest container of Cloudflare allow.
    """

    max_file_mb: int = 4
    max_seconds: int = 120
    max_memory_mb: int = 150
    max_pages: int = 300
    max_characters: int = 2_000_000

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1_000_000


@dataclass(frozen=True)
class Config:
    folder: Path | None
    subject: str
    audience: str = "people who use it"
    include: tuple[str, ...] = ("**/*.md", "**/*.mdx", "**/*.txt")
    exclude: tuple[str, ...] = ()
    website: Website | None = None
    refresh_hours: float = 24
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
    state: Path = Path(STATE_FOLDER)
    chat: dict = field(default_factory=dict)
    uploads: UploadLimits = UploadLimits()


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
    if not (documents.get("folder") or documents.get("website") or "chat" in data):
        raise SystemExit(f"{path}: [documents] needs folder or website")
    if not agent.get("subject"):
        raise SystemExit(f"{path}: [agent] needs subject")
    limits = data.get("limits", {})
    values = {
        "state": root / STATE_FOLDER,
        "website": _website(path, root / STATE_FOLDER, documents),
        "refresh_hours": documents.get("refresh_hours"),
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
        "chat": data.get("chat"),
        "uploads": _upload_limits(path, data.get("uploads", {})),
    }
    folder = root / documents["folder"] if documents.get("folder") else None
    config = Config(folder, **{key: value for key, value in values.items() if value is not None})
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
    documents = _read_folder(config.folder, config) if config.folder else {}
    uploads = config.state / UPLOADS
    if uploads.is_dir():
        found = _read_folder(uploads, config)
        documents |= {f"{UPLOADS}/{name}": text for name, text in found.items()}
    if config.website:
        pages = load_copy(config.website)
        if not pages:
            raise SystemExit(f"{config.website.address} is not read yet. Run: docs-agent fetch")
        documents |= {name: text for name, text in pages.items() if not _excluded(name, config)}
    if not documents:
        if not config.folder:
            raise SystemExit("No documents yet. Set folder or website in [documents]")
        raise SystemExit(f"No documents in {config.folder} for {', '.join(config.include)}")
    return documents


def save_website_choice(config: Config, address: str) -> None:
    """Use this address from now on. An empty one means no website."""
    config.state.mkdir(parents=True, exist_ok=True)
    file = config.state / CHOICES_NAME
    file.write_text(json.dumps({"website": address}, indent=1), encoding="utf-8")


def _excluded(name: str, config: Config) -> bool:
    return any(fnmatch(name, rule) for rule in config.exclude)


def _read_folder(folder: Path, config: Config) -> dict[str, str]:
    if not folder.is_dir():
        raise SystemExit(f"No folder {folder}")
    files = {file for pattern in config.include for file in folder.glob(pattern)}
    documents = {}
    for file in sorted(files):
        name = file.relative_to(folder).as_posix()
        hidden = any(part.startswith(".") or part == "node_modules" for part in name.split("/"))
        if hidden or not file.is_file() or _excluded(name, config):
            continue
        try:
            text = file.read_text(encoding="utf-8-sig").strip()
        except UnicodeDecodeError:
            raise SystemExit(f"{file} is not UTF-8 text. Convert it or exclude it.") from None
        if text:
            documents[name] = text
    return documents


def _website(path: Path, state: Path, documents: dict) -> Website | None:
    refresh = documents.get("refresh_hours", 0)
    if isinstance(refresh, bool) or not isinstance(refresh, int | float) or refresh < 0:
        raise SystemExit(f"{path}: refresh_hours must be a number, 0 switches it off")
    address = documents.get("website")
    if (state / CHOICES_NAME).is_file():
        address = json.loads((state / CHOICES_NAME).read_text(encoding="utf-8"))["website"]
    if not address:
        return None
    max_pages = documents.get("max_pages", Website.max_pages)
    if type(max_pages) is not int or max_pages < 1:
        raise SystemExit(f"{path}: max_pages must be a number from 1")
    internal_network = documents.get("internal_network", False)
    if not isinstance(internal_network, bool):
        raise SystemExit(f"{path}: internal_network must be true or false")
    try:
        return Website(check_address(address), state / "website", max_pages, internal_network)
    except ValueError as error:
        raise SystemExit(f"{path}: website {error}") from None


def check_address(address) -> str:
    """Return the address if it can be a website, otherwise raise ValueError with the reason."""
    if not isinstance(address, str):
        raise ValueError("must be a text")
    address = address.strip()
    parts = urlsplit(address)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must start with https:// or http://")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("must have no password, ? or #")
    return address


def _refuse_unknown_keys(path: Path, data: dict) -> None:
    for table, content in data.items():
        if table not in KEYS or not isinstance(content, dict):
            raise SystemExit(f"{path}: unknown setting {table}. Known: {', '.join(KEYS)}")
        unknown = set(content) - KEYS[table] if KEYS[table] else set()
        if unknown:
            raise SystemExit(f"{path}: unknown setting in [{table}]: {', '.join(sorted(unknown))}")


def _upload_limits(path: Path, uploads: dict) -> UploadLimits:
    for name, value in uploads.items():
        if type(value) is not int or value < 1:
            raise SystemExit(f"{path}: {name} in [uploads] must be a whole number from 1")
    limits = UploadLimits(**uploads)
    if limits.max_file_mb > LARGEST_FILE_MB:
        raise SystemExit(f"{path}: max_file_mb can be {LARGEST_FILE_MB} at most")
    return limits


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
