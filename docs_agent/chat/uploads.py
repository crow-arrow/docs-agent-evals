"""Turns uploaded files into Markdown documents."""

import io
import re
from pathlib import Path

from docs_agent.config import UPLOADS, Config
from docs_agent.website import read_html

MAX_FILE_BYTES = 20_000_000
MAX_NAME = 80
MAX_UNPACKED_BYTES = 200_000_000


class UploadError(Exception):
    """The file cannot be used. The text is one of the short names that the panel knows."""


def save_upload(config: Config, file_name: str, content: bytes) -> str:
    """Save one file as a document. A file with the same name is replaced."""
    path = Path(file_name.replace("\\", "/"))
    read = READERS.get(path.suffix.lower())
    if read is None:
        raise UploadError("type")
    if len(content) > MAX_FILE_BYTES:
        raise UploadError("size")
    try:
        text = read(content).strip()
    except Exception as error:
        raise UploadError("unreadable") from error
    if not text:
        raise UploadError("empty")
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


def _read_text(content: bytes) -> str:
    return content.decode("utf-8-sig")


def _read_page(content: bytes) -> str:
    return read_html("https://upload.invalid/", content)[0].text


def _read_pdf(content: bytes) -> str:
    from pypdf import PdfReader

    pages = [page.extract_text().strip() for page in PdfReader(io.BytesIO(content)).pages]
    return "\n\n".join(
        f"## Page {number}\n\n{text}" for number, text in enumerate(pages, 1) if text
    )


def _read_word(content: bytes) -> str:
    import zipfile

    import mammoth

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise ValueError("too large when unpacked")
    without_images = mammoth.images.img_element(lambda image: {"src": ""})
    page = mammoth.convert_to_html(io.BytesIO(content), convert_image=without_images).value
    return _read_page(page.encode())


READERS = {
    ".md": _read_text,
    ".mdx": _read_text,
    ".txt": _read_text,
    ".html": _read_page,
    ".htm": _read_page,
    ".pdf": _read_pdf,
    ".docx": _read_word,
}
