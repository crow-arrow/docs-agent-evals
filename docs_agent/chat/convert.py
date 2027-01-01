"""Turns one file into Markdown, in a process of its own.

A damaged or hostile file can take all the memory or never end. Here that stops only this process,
which has no API key, no token and its own limits. It reads the file from the standard input and
writes JSON with the text or with the short name of a problem.
"""

import io
import json
import logging
import sys

MAX_UNPACKED_BYTES = 200_000_000


class Refused(Exception):
    """The file is readable, but it is above a limit."""


def read_text(content: bytes, max_pages: int) -> str:
    return content.decode("utf-8-sig")


def read_page(content: bytes, max_pages: int) -> str:
    from docs_agent.website import read_html

    return read_html("https://upload.invalid/", content)[0].text


def read_pdf(content: bytes, max_pages: int) -> str:
    from pypdf import PdfReader

    pages = PdfReader(io.BytesIO(content)).pages
    if len(pages) > max_pages:
        raise Refused("pages")
    texts = [page.extract_text().strip() for page in pages]
    return "\n\n".join(
        f"## Page {number}\n\n{text}" for number, text in enumerate(texts, 1) if text
    )


def read_word(content: bytes, max_pages: int) -> str:
    import zipfile

    import mammoth

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise Refused("memory")
    without_images = mammoth.images.img_element(lambda image: {"src": ""})
    page = mammoth.convert_to_html(io.BytesIO(content), convert_image=without_images).value
    return read_page(page.encode(), max_pages)


READERS = {
    ".md": read_text,
    ".mdx": read_text,
    ".txt": read_text,
    ".html": read_page,
    ".htm": read_page,
    ".pdf": read_pdf,
    ".docx": read_word,
}


def set_limits(seconds: int, memory_bytes: int) -> None:
    """macOS does not hold a process to a limit of its memory, so there only the time counts."""
    try:
        import resource
    except ImportError:
        return
    for kind, limit in ((resource.RLIMIT_CPU, seconds), (resource.RLIMIT_AS, memory_bytes)):
        try:
            resource.setrlimit(kind, (limit, limit))
        except (ValueError, OSError):
            pass


def main() -> None:
    suffix = sys.argv[1]
    max_pages, max_characters, seconds, memory_bytes = map(int, sys.argv[2:])
    logging.disable()
    set_limits(seconds, memory_bytes)
    try:
        text = READERS[suffix](sys.stdin.buffer.read(), max_pages).strip()
        if len(text) > max_characters:
            raise Refused("length")
        result = {"text": text} if text else {"error": "empty"}
    except Refused as error:
        result = {"error": str(error)}
    except MemoryError:
        result = {"error": "memory"}
    except Exception:
        result = {"error": "unreadable"}
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
