"""Saves uploaded files as Markdown documents."""

import json
import re
import subprocess
import sys
import threading
from pathlib import Path

from docs_agent.chat.convert import READERS
from docs_agent.config import UPLOADS, Config, UploadLimits

MAX_NAME = 80

_one_at_a_time = threading.Lock()


class UploadError(Exception):
    """The file cannot be used. The text is one of the short names that the hub knows."""


def convert(file_name: str, content: bytes, limits: UploadLimits) -> str:
    """The text of one file. The work is done by a separate process, one file after the other."""
    suffix = _path(file_name).suffix.lower()
    if suffix not in READERS:
        raise UploadError("type")
    if len(content) > limits.max_file_bytes:
        raise UploadError("size")
    numbers = (
        limits.max_pages,
        limits.max_characters,
        limits.max_seconds,
        limits.max_memory_mb * 1_000_000,
    )
    command = [sys.executable, "-I", "-m", "docs_agent.chat.convert", suffix, *map(str, numbers)]
    try:
        with _one_at_a_time:
            done = subprocess.run(
                command,
                input=content,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=limits.max_seconds,
                env={},
            )
        result = json.loads(done.stdout)
    except subprocess.TimeoutExpired:
        raise UploadError("slow") from None
    except ValueError:
        raise UploadError("unreadable") from None
    if "error" in result:
        raise UploadError(result["error"])
    return result["text"]


def save_upload(config: Config, file_name: str, text: str) -> str:
    """Save the text of one file as a document. A file with the same name is replaced."""
    path = _path(file_name)
    folder = config.state / UPLOADS
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]+", "-", path.stem).strip(".-")[:MAX_NAME] or "document"
    ending = "" if path.suffix.lower() in (".md", ".mdx") else path.suffix.lower().replace(".", "-")
    if not re.search(r"^# ", text, re.MULTILINE):
        text = f"# {path.stem}\n\n{text}"
    (folder / f"{name}{ending}.md").write_text(text, encoding="utf-8")
    return f"{UPLOADS}/{name}{ending}.md"


def remove_upload(config: Config, name: str) -> bool:
    folder = config.state / UPLOADS
    found = {f"{UPLOADS}/{file.name}": file for file in folder.glob("*.md")}
    if name not in found:
        return False
    found[name].unlink()
    return True


def _path(file_name: str) -> Path:
    return Path(file_name.replace("\\", "/"))
