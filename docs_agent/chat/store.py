"""Keeps the state folder in Postgres, for hosts that lose their disk at every restart.

The folder stays the place that the rest of the program reads and writes. This is a second copy of
its files, one row for each, so that every container can start from the same state.
"""

import hashlib
import shutil
from contextlib import contextmanager
from pathlib import Path

from docs_agent.config import CHOICES_NAME, UPLOADS
from docs_agent.website import PREFIX

CONNECT_SECONDS = 5
LOCK = 7_301_846_502

CREATE_TABLE = """
    CREATE TABLE IF NOT EXISTS docs_agent_files (
        name text PRIMARY KEY,
        digest text NOT NULL,
        content bytea NOT NULL
    )"""
LIST = "SELECT name, digest FROM docs_agent_files"
READ = "SELECT name, content FROM docs_agent_files WHERE name = ANY(%s)"
DELETE = "DELETE FROM docs_agent_files WHERE name = ANY(%s)"
SAVE = """
    INSERT INTO docs_agent_files (name, digest, content) VALUES (%s, %s, %s)
    ON CONFLICT (name) DO UPDATE SET digest = excluded.digest, content = excluded.content"""


class Store:
    def __init__(self, database: str, folder: Path):
        self.database = database
        self.folder = folder
        self.known: dict[str, str] | None = None
        self.table_exists = False

    def start(self) -> None:
        """Take the files from the database. An empty database gets the files from the disk."""
        with self._connect() as connection:
            is_empty = not connection.execute(LIST).fetchall()
        self.known = {} if is_empty else None
        if is_empty:
            self.push()
        else:
            self.pull()

    def pull(self) -> bool:
        """Make the folder equal to the database. Return whether something was different."""
        with self._connect() as connection:
            saved = dict(connection.execute(LIST).fetchall())
            if saved == self.known:
                return False
            local = self._digests()
            changed = [name for name, digest in saved.items() if local.get(name) != digest]
            files = connection.execute(READ, (changed,)).fetchall() if changed else []
        for name in local.keys() - saved.keys():
            (self.folder / name).unlink()
        for name, content in files:
            file = self._path(name)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
        self._remove_empty_copy()
        self.known = saved
        return True

    def push(self, whole_website: bool = False) -> None:
        """Save what changed in the folder since the last pull or push.

        Another container can have saved something in the meantime, and that stays. A website that
        was just read replaces the saved one as a whole, so that two copies are never mixed.
        """
        local = self._digests()
        known, self.known = self.known or {}, None
        with self._connect() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            saved = dict(connection.execute(LIST).fetchall())
            if whole_website:
                known = {name: digest for name, digest in known.items() if not _is_page(name)}
                known |= {name: digest for name, digest in saved.items() if _is_page(name)}
            changed = [name for name, digest in local.items() if known.get(name) != digest]
            removed = list(known.keys() - local.keys())
            if removed:
                connection.execute(DELETE, (removed,))
            for name in changed:
                content = (self.folder / name).read_bytes()
                connection.execute(SAVE, (name, local[name], content))
        merged = {name: digest for name, digest in saved.items() if name not in removed}
        merged |= {name: local[name] for name in changed}
        self.known = merged if merged == local else None

    def _digests(self) -> dict[str, str]:
        files = [self.folder / CHOICES_NAME]
        for name in (UPLOADS, PREFIX):
            files += (self.folder / name).rglob("*")
        return {
            file.relative_to(self.folder).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in files
            if file.is_file()
        }

    def _path(self, name: str) -> Path:
        path = (self.folder / name).resolve()
        if not path.is_relative_to(self.folder.resolve()):
            raise ValueError(f"{name} in docs_agent_files is outside the state folder")
        return path

    def _remove_empty_copy(self) -> None:
        copy = self.folder / PREFIX
        if copy.is_dir() and not any(file.is_file() for file in copy.rglob("*")):
            shutil.rmtree(copy)

    @contextmanager
    def _connect(self):
        import psycopg

        with psycopg.connect(
            self.database, connect_timeout=CONNECT_SECONDS, prepare_threshold=None
        ) as connection:
            if not self.table_exists:
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
                connection.execute(CREATE_TABLE)
                connection.commit()
                self.table_exists = True
            yield connection


def _is_page(name: str) -> bool:
    return name.startswith(PREFIX)
