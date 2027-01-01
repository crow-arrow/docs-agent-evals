"""A documentation website as a source: finds its pages and keeps a local copy as Markdown.

The copy changes only when it is fetched again, so that all questions of a test run are asked
about the same text. Only pages below the given address are read.
"""

import hashlib
import html
import ipaddress
import json
import re
import shutil
import socket
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx2
from bs4 import BeautifulSoup, Comment
from markdownify import MarkdownConverter

USER_AGENT = "docs-agent"
PREFIX = "website/"
INDEX_NAME = "pages.json"
MAX_BYTES = 5_000_000
MAX_REDIRECTS = 5
MAX_SITEMAPS = 50
MAX_NAME = 80
PAUSE_SECONDS = 0.2
LONGEST_PAUSE_SECONDS = 5.0
TIMEOUT_SECONDS = 15.0

OTHER_FILES = re.compile(
    r"\.(7z|avi|bmp|css|csv|docx?|eot|exe|gif|gz|ico|jar|jpe?g|js|json|map|mp[34]|pdf|png|pptx?"
    r"|rar|svg|tar|tgz|ttf|wasm|web[mp]|woff2?|xlsx?|xml|ya?ml|zip)$",
    re.IGNORECASE,
)
NOT_CONTENT = (
    "script, style, noscript, template, svg, iframe, form, button, nav, header, footer, aside, "
    "[role=navigation], [role=search], [role=banner], [role=contentinfo], [hidden], .headerlink"
)
MAIN_PARTS = ("main", "[role=main]", "article", "body")
TRANSLATED_ADDRESSES = [ipaddress.ip_network(net) for net in ("64:ff9b::/96", "2002::/16")]


class WebsiteError(Exception):
    """The website could not be read. The copy from before stays as it is."""


class PageError(Exception):
    """One page could not be read."""

    def __init__(self, reason: str, is_gone: bool = False):
        super().__init__(reason)
        self.is_gone = is_gone


@dataclass(frozen=True)
class Website:
    address: str
    copy: Path
    max_pages: int = 300
    internal_network: bool = False


@dataclass
class Report:
    pages: int = 0
    kept: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    is_cut_off: bool = False


@dataclass(frozen=True)
class Page:
    address: str
    title: str
    text: str


def read_index(website: Website) -> dict | None:
    """What the copy holds, or None if there is no copy of this address yet."""
    try:
        index = json.loads((website.copy / INDEX_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return index if index["website"] == website.address else None


def load_copy(website: Website) -> dict[str, str]:
    index = read_index(website) or {"pages": {}}
    return {
        PREFIX + name: (website.copy / name).read_text(encoding="utf-8")
        for name in sorted(index["pages"])
    }


def page_links(website: Website | None) -> dict[str, dict]:
    """The address and the title of every page, by the name of its document."""
    index = (read_index(website) if website else None) or {"pages": {}}
    return {PREFIX + name: page for name, page in index["pages"].items()}


def fetch_website(
    website: Website, progress: Callable[[int, str], None] = lambda count, address: None
) -> Report:
    """Read the website again and replace the copy. A page that only fails now keeps its text."""
    with _client(website.internal_network) as client:
        crawler = Crawler(website, client, progress)
        pages = crawler.run()
    report = Report(failed=[f"{address}: {error}" for address, error in crawler.failed.items()])
    report.is_cut_off = crawler.is_cut_off

    index = read_index(website) or {"pages": {}}
    texts = {}
    for name, page in index["pages"].items():
        error = crawler.failed.get(page["url"])
        if error and not error.is_gone:
            texts[name] = (page, (website.copy / name).read_text(encoding="utf-8"))
            report.kept.append(page["url"])
    seen = set()
    for page in pages:
        digest = hashlib.sha256(page.text.encode()).digest()
        if digest not in seen:
            seen.add(digest)
            name = _file_name(page.address, crawler.scope, texts)
            texts[name] = ({"url": page.address, "title": page.title}, page.text)
    if not texts:
        raise WebsiteError(
            f"No text found at {website.address}. "
            "A site that builds its pages with JavaScript cannot be read."
        )
    _replace_copy(website, texts)
    report.pages = len(texts)
    return report


def _replace_copy(website: Website, texts: dict[str, tuple[dict, str]]) -> None:
    new = website.copy.with_name(website.copy.name + ".new")
    old = website.copy.with_name(website.copy.name + ".old")
    for folder in (new, old):
        shutil.rmtree(folder, ignore_errors=True)
    for name, (_, text) in texts.items():
        file = new / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    index = {
        "website": website.address,
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "pages": {name: page for name, (page, _) in texts.items()},
    }
    content = json.dumps(index, ensure_ascii=False, indent=1)
    (new / INDEX_NAME).write_text(content, encoding="utf-8")
    if website.copy.exists():
        website.copy.rename(old)
    new.rename(website.copy)
    shutil.rmtree(old, ignore_errors=True)


class Crawler:
    def __init__(self, website: Website, client: httpx2.Client, progress):
        self.website = website
        self.client = client
        self.progress = progress
        self.start = _clean(website.address)
        parts = urlsplit(self.start)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        last = parts.path.rpartition("/")[2]
        folder = parts.path.rpartition("/")[0] if "." in last else parts.path
        self.scope = folder.rstrip("/") + "/"
        self.pause = PAUSE_SECONDS
        self.robots = RobotFileParser()
        self.failed: dict[str, PageError] = {}
        self.is_cut_off = False

    def run(self) -> list[Page]:
        self._read_robots()
        try:
            first = self._read_page(self.start)
        except PageError as error:
            raise WebsiteError(f"{self.start}: {error}") from None
        pages = {}
        seen = {_key(self.start)}
        waiting = deque()

        def add(addresses) -> None:
            for address in addresses:
                if self._is_inside(address) and _key(address) not in seen:
                    seen.add(_key(address))
                    waiting.append(address)

        def keep(page: Page, links: list[str]) -> None:
            seen.add(_key(page.address))
            if page.text:
                pages[_key(page.address)] = page
                self.progress(len(pages), page.address)
            add(links)

        add(self._sitemap_pages())
        keep(*first)
        while waiting:
            if len(pages) >= self.website.max_pages:
                self.is_cut_off = True
                break
            address = waiting.popleft()
            if not self.robots.can_fetch(USER_AGENT, address):
                continue
            try:
                keep(*self._read_page(address))
            except PageError as error:
                self.failed[address] = error
        return list(pages.values())

    def _read_page(self, address: str) -> tuple[Page, list[str]]:
        if not self.robots.can_fetch(USER_AGENT, address):
            raise PageError("robots.txt does not allow it")
        address, kind, content = self._get(address)
        if kind in ("text/markdown", "text/plain"):
            text = _safe(content.decode("utf-8", errors="replace").strip())
            return Page(address, unquote(address.rpartition("/")[2]), text), []
        if kind not in ("text/html", "application/xhtml+xml"):
            return Page(address, "", ""), []
        return read_html(address, content)

    def _get(self, address: str) -> tuple[str, str, bytes]:
        for _ in range(MAX_REDIRECTS + 1):
            time.sleep(self.pause)
            try:
                with self.client.stream("GET", address) as response:
                    if response.is_redirect:
                        target = _clean(urljoin(address, response.headers["location"]))
                        if not self._is_inside(target):
                            raise PageError(f"leads to {target}, outside of the given address")
                        address = target
                        continue
                    if response.status_code != 200:
                        status = response.status_code
                        raise PageError(f"status {status}", is_gone=status in (404, 410))
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content += chunk
                        if len(content) > MAX_BYTES:
                            raise PageError("too large")
                    kind = response.headers.get("content-type", "").partition(";")[0]
                    return address, kind.strip().lower(), bytes(content)
            except (httpx2.HTTPError, httpx2.InvalidURL) as error:
                raise PageError(str(error) or type(error).__name__) from None
        raise PageError("too many redirects")

    def _read_robots(self) -> None:
        try:
            response = self._get_file(f"{self.origin}/robots.txt")
        except PageError as error:
            raise WebsiteError(f"{self.origin}: {error}") from None
        self.robots.parse((response or "").splitlines())
        wanted = self.robots.crawl_delay(USER_AGENT)
        if wanted:
            self.pause = min(float(wanted), LONGEST_PAUSE_SECONDS)

    def _get_file(self, address: str) -> str | None:
        """The text of a robots.txt or a sitemap, or None when the website has none."""
        scope, self.scope = self.scope, "/"
        try:
            return self._get(address)[2].decode("utf-8", errors="replace")
        except PageError as error:
            if error.args[0].startswith(("status 4", "leads to")):
                return None
            raise
        finally:
            self.scope = scope

    def _sitemap_pages(self) -> list[str]:
        waiting = deque(self.robots.site_maps() or [])
        waiting += [f"{self.origin}{self.scope}sitemap.xml", f"{self.origin}/sitemap.xml"]
        seen, found = set(), []
        while waiting and len(seen) < MAX_SITEMAPS:
            address = _clean(waiting.popleft())
            if address in seen or not address.startswith(f"{self.origin}/"):
                continue
            seen.add(address)
            try:
                text = self._get_file(address) or ""
            except PageError:
                continue
            listed = [html.unescape(item) for item in re.findall(r"<loc>\s*([^<\s]+)", text)]
            if "<sitemapindex" in text:
                waiting += listed
            else:
                found += [_clean(item) for item in listed]
        return found

    def _is_inside(self, address: str) -> bool:
        parts = urlsplit(address)
        return (
            f"{parts.scheme}://{parts.netloc}" == self.origin
            and f"{parts.path.rstrip('/')}/".startswith(self.scope)
            and not parts.query
            and not OTHER_FILES.search(parts.path)
        )


class _Markdown(MarkdownConverter):
    def convert_img(self, element, text, parent_tags):
        return element.get("alt") or ""


def read_html(address: str, content: bytes) -> tuple[Page, list[str]]:
    """The text of a page without its menus, and the links on it."""
    soup = BeautifulSoup(content, "html.parser")
    base = soup.find("base", href=True)
    root = urljoin(address, base["href"]) if base else address
    for link in soup.find_all("a", string=lambda text: text and text.strip() in ("#", "¶")):
        link.decompose()
    links = []
    for link in soup.find_all("a", href=True):
        try:
            target = urljoin(root, link["href"].strip())
        except ValueError:
            continue
        if not target.startswith(("http://", "https://")):
            link.unwrap()
            continue
        links.append(_clean(target))
        is_on_site = urlsplit(target).netloc == urlsplit(address).netloc
        if is_on_site:
            link.unwrap()
        else:
            link["href"] = target

    part = next(filter(None, map(soup.select_one, MAIN_PARTS)), soup)
    title = _title(soup, part)
    for comment in part.find_all(string=lambda item: isinstance(item, Comment)):
        comment.extract()
    for element in part.select(NOT_CONTENT):
        if not element.decomposed and not (element.name == "header" and element.find("h1")):
            element.decompose()
    options = {"heading_style": "ATX", "bullets": "-", "code_language_callback": _code_language}
    text = _Markdown(**options, escape_misc=False, escape_underscores=False).convert_soup(part)
    text = re.sub(r"[ \t]+\n", "\n", text.replace("¶", ""))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if text and title and f"# {title}" not in text.splitlines():
        text = f"# {title}\n\n{text}"
    return Page(address, title or address, _safe(text)), links


def _title(soup: BeautifulSoup, part) -> str:
    """The heading of the content. Outside of it, a heading is often the name of the website."""
    heading = part.find("h1") if part.name != "body" else None
    in_head = soup.find("title")
    found = heading or in_head or soup.find("h1")
    text = " ".join(found.get_text(" ").split()).strip("¶# ") if found else ""
    if found is in_head:
        text = re.split(r" [|·–—-] ", text)[0]
    return text


def _code_language(element) -> str:
    names = [*element.get("class", [])]
    names += [name for code in element.find_all("code") for name in code.get("class", [])]
    return next((name[9:] for name in names if name.startswith("language-")), "")


def _safe(text: str) -> str:
    """A page must not be able to end the <document> that holds it in the prompt."""
    return re.sub(r"<(?=/?documents?\b)", "&lt;", text, flags=re.IGNORECASE)


def _clean(address: str) -> str:
    parts = urlsplit(address.strip())
    netloc = parts.netloc.lower()
    default_port = {"http": ":80", "https": ":443"}.get(parts.scheme, "")
    if default_port and netloc.endswith(default_port):
        netloc = netloc.removesuffix(default_port)
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def _key(address: str) -> str:
    """The same page with and without a slash or index.html at the end."""
    return re.sub(r"(/index\.html?|/)$", "", address)


def _file_name(address: str, scope: str, used: dict) -> str:
    path = unquote(urlsplit(address).path)
    path = path[len(scope) :] if path.startswith(scope) else ""
    path = re.sub(r"(\.html?|\.mdx?|/)$", "", path) or "index"
    parts = [re.sub(r"[^\w.-]+", "-", part).strip(".-")[:MAX_NAME] for part in path.split("/")]
    name = "/".join(part or "page" for part in parts)
    taken = {item.casefold() for item in used}
    candidate, number = f"{name}.md", 1
    while candidate.casefold() in taken:
        number += 1
        candidate = f"{name}-{number}.md"
    return candidate


def _client(internal_network: bool) -> httpx2.Client:
    options = {"headers": {"User-Agent": USER_AGENT}, "timeout": TIMEOUT_SECONDS}
    if internal_network:
        return httpx2.Client(**options)
    return httpx2.Client(**options, transport=PublicTransport(), trust_env=False)


class PublicTransport(httpx2.HTTPTransport):
    """Connects only to public addresses.

    An address that someone types in, or a redirect, could otherwise lead to a router or to the
    metadata of a cloud server. The name is looked up once, and the connection goes to exactly
    the address that was checked.
    """

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        name = request.url.host
        address = public_address(name, request.url.port or 443)
        request.extensions["sni_hostname"] = name
        request.url = request.url.copy_with(host=address)
        return super().handle_request(request)


def public_address(name: str, port: int) -> str:
    try:
        found = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise httpx2.ConnectError(f"no address found for {name}") from None
    addresses = [ipaddress.ip_address(item[4][0].partition("%")[0]) for item in found]
    for address in addresses:
        address = getattr(address, "ipv4_mapped", None) or address
        is_translated = any(address in network for network in TRANSLATED_ADDRESSES)
        if not address.is_global or address.is_multicast or is_translated:
            raise httpx2.ConnectError(f"{name} is in an internal network")
    return str(addresses[0])
