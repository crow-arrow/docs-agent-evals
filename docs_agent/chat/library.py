"""The documents behind a running chat. They can change without a restart."""

import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from docs_agent.agent import Agent, build_rules
from docs_agent.config import (
    CHARACTERS_PER_TOKEN,
    FULL_MODE_TOKENS,
    SEARCH,
    UPLOADS,
    Config,
    load_config,
    load_documents,
    save_website_choice,
)
from docs_agent.tools import title_of
from docs_agent.website import PREFIX, WebsiteError, fetch_website, page_links, read_index

CHECK_SECONDS = 60
SYNC_SECONDS = 10
WAIT_SECONDS = 5
RETRY_HOURS = 1

log = logging.getLogger("uvicorn.error")


class Busy(Exception):
    """The website is being read, so the documents cannot change now."""


class Library:
    def __init__(self, config_file: Path, client, store=None):
        self.config_file = config_file
        self.client = client
        self.store = store
        self.synced_at = 0.0
        self.agent: Agent | None = None
        self.links: dict[str, dict] = {}
        self.documents: dict[str, str] = {}
        self.pages_read = 0
        self.problem = ""
        self.report = None
        self.last_try: datetime | None = None
        self.is_reading = False
        self._changes = threading.Lock()
        self._closed = threading.Event()
        if store:
            store.start()
        self.config: Config = load_config(config_file)
        self._load()

    @contextmanager
    def change(self):
        """Hold every other change back, and use the new documents at the end."""
        self._take()
        try:
            self._pull()
            yield self.config
            if self.store:
                self.store.push()
            self._reload()
        finally:
            self._changes.release()

    def sync(self, wait_seconds: float = SYNC_SECONDS) -> None:
        """Use what another container has saved. Without a store there is only this one."""
        if self.store is None or time.monotonic() - self.synced_at < wait_seconds:
            return
        if not self._changes.acquire(blocking=False):
            return
        try:
            self._pull()
        except Exception as error:
            log.warning("The saved documents could not be checked: %r", error)
        finally:
            self._changes.release()

    def _take(self) -> None:
        if self.is_reading or not self._changes.acquire(timeout=WAIT_SECONDS):
            raise Busy

    def _pull(self) -> None:
        if self.store is None:
            return
        self.synced_at = time.monotonic()
        if self.store.pull():
            self._reload()

    def _reload(self) -> None:
        try:
            self.config = load_config(self.config_file)
        except SystemExit as error:
            raise RuntimeError(str(error)) from None
        self._load()

    def set_website(self, address: str) -> None:
        with self.change() as config:
            save_website_choice(config, address)
            self.report = None
            self.problem = ""
        if address:
            self.start_refresh()

    def start_refresh(self, wait: bool = False) -> None:
        """Read the website. A host with a store can stop a container that has no open request,
        so there the caller waits for the end."""
        if self.config.website is None:
            return
        self._take()
        self.is_reading = True
        self.pages_read = 0
        if wait or self.store:
            self._refresh()
        else:
            threading.Thread(target=self._refresh, daemon=True).start()

    def close(self) -> None:
        self._closed.set()

    def watch(self) -> None:
        """From now on, read the website whenever its copy is missing or too old."""

        def loop() -> None:
            while not self._closed.is_set():
                self.sync()
                if self._is_refresh_due(datetime.now(UTC)):
                    try:
                        self.start_refresh()
                    except Busy:
                        pass
                self._closed.wait(CHECK_SECONDS)

        threading.Thread(target=loop, daemon=True).start()

    def _is_refresh_due(self, now: datetime) -> bool:
        website = self.config.website
        if website is None:
            return False
        if self.last_try and now - self.last_try < timedelta(hours=RETRY_HOURS):
            return False
        index = read_index(website)
        if index is None:
            return True
        age = now - datetime.fromisoformat(index["fetched_at"])
        hours = self.config.refresh_hours
        return hours > 0 and age >= timedelta(hours=hours)

    def _refresh(self) -> None:
        def progress(count: int, address: str) -> None:
            self.pages_read = count

        self.last_try = datetime.now(UTC)
        try:
            self._pull()
            if self.config.website is None:
                return
            self.report = fetch_website(self.config.website, progress)
            if self.store:
                self.store.push(whole_website=True)
            self.problem = ""
            log.info("Website read: %d pages", self.report.pages)
            self._load()
        except WebsiteError as error:
            self.problem = str(error)
            log.warning("Website not read: %s", error)
        except Exception as error:
            self.problem = type(error).__name__
            log.exception("Website not read")
        finally:
            self.is_reading = False
            self._changes.release()

    def _load(self) -> None:
        config = self.config
        if config.website and read_index(config.website) is None:
            config = replace(config, website=None)
        try:
            documents = load_documents(config)
        except SystemExit as error:
            log.warning("%s", error)
            self.agent, self.documents, self.links = None, {}, {}
            return
        mode = config.mode
        if self.tokens(documents) > FULL_MODE_TOKENS and mode != SEARCH:
            log.warning("More than %d tokens, so the chat uses the mode search", FULL_MODE_TOKENS)
            mode = SEARCH
        rules = build_rules(config)
        with_sources = config.website is not None
        self.agent = Agent(
            self.client,
            documents,
            rules,
            config.model,
            mode,
            config.effort,
            with_sources=with_sources,
        )
        self.documents = documents
        self.links = page_links(config.website)

    @staticmethod
    def tokens(documents: dict[str, str]) -> int:
        return sum(len(text) for text in documents.values()) // CHARACTERS_PER_TOKEN

    def state(self) -> dict:
        self.sync(0)
        website = self.config.website
        index = read_index(website) if website else None
        report = self.report
        return {
            "documents": [
                {
                    "name": name,
                    "title": self.links.get(name, {}).get("title") or title_of(name, text),
                    "url": self.links.get(name, {}).get("url"),
                    "words": len(text.split()),
                    "source": _source(name, self.links),
                }
                for name, text in self.documents.items()
            ],
            "website": {
                "address": website.address if website else "",
                "fetched_at": index["fetched_at"] if index else None,
                "refresh_hours": self.config.refresh_hours,
                "is_reading": self.is_reading,
                "pages_read": self.pages_read,
                "problem": self.problem,
                "failed": report.failed if report else [],
                "is_cut_off": bool(report and report.is_cut_off),
            },
        }


def _source(name: str, links: dict) -> str:
    if name in links:
        return PREFIX.rstrip("/")
    return UPLOADS if name.startswith(f"{UPLOADS}/") else "folder"
