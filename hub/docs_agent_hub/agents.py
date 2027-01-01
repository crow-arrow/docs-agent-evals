"""The list of agents, in SQLite or Postgres, and the requests to them."""

import re
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx2

FILE_NAME = "docs-agent-hub.sqlite"
CONNECT_SECONDS = 5
REQUEST_SECONDS = 30
READING_SECONDS = 800
SLOW_PATHS = ("website", "refresh", "files")
ADDRESS = re.compile(r"https?://[^\s/?#@]+(/[^\s?#]*)?")

CREATE_TABLES = (
    """CREATE TABLE IF NOT EXISTS docs_agent_hub_agents (
        id text PRIMARY KEY,
        name text NOT NULL,
        address text NOT NULL UNIQUE,
        chat text NOT NULL,
        token text NOT NULL
    )""",
    "CREATE TABLE IF NOT EXISTS docs_agent_hub_key (id integer PRIMARY KEY, value text NOT NULL)",
)
COLUMNS = "id, name, address, chat, token"
SAVE = f"""
    INSERT INTO docs_agent_hub_agents ({COLUMNS}) VALUES (?, ?, ?, ?, ?)
    ON CONFLICT (address) DO UPDATE SET chat = excluded.chat, token = excluded.token"""


class AgentError(Exception):
    """The agent did not do it. The text is one of the short names that the panel knows."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    address: str
    chat: str
    token: str

    def public(self) -> dict:
        """Everything but the token, which stays on the server."""
        return {"id": self.id, "name": self.name, "address": self.address, "chat": self.chat}


def clean_address(address: str) -> str:
    """The address without a slash at the end, or ValueError."""
    address = address.strip().rstrip("/")
    if not ADDRESS.fullmatch(address):
        raise ValueError(address)
    return address


class Agents:
    def __init__(self, database: str):
        self.database = database
        self.is_postgres = database.startswith(("postgres://", "postgresql://"))
        with self._connect() as run:
            for statement in CREATE_TABLES:
                run(statement)

    def key(self) -> bytes:
        """The key that signs the sessions. It is made once and stays the same after a restart."""
        with self._connect() as run:
            run(
                "INSERT INTO docs_agent_hub_key (id, value) VALUES (1, ?) ON CONFLICT DO NOTHING",
                secrets.token_hex(),
            )
            return run("SELECT value FROM docs_agent_hub_key").fetchone()[0].encode()

    def all(self) -> list[Agent]:
        with self._connect() as run:
            rows = run(f"SELECT {COLUMNS} FROM docs_agent_hub_agents ORDER BY name, id").fetchall()
        return [Agent(*row) for row in rows]

    def find(self, agent_id: str) -> Agent | None:
        return next((agent for agent in self.all() if agent.id == agent_id), None)

    def save(self, name: str, address: str, chat: str, token: str) -> Agent:
        """Add an agent. One with the same address gets the new token and keeps its name."""
        with self._connect() as run:
            run(SAVE, secrets.token_hex(8), name, address, chat, token)
        return next(agent for agent in self.all() if agent.address == address)

    def remove(self, agent_id: str) -> None:
        with self._connect() as run:
            run("DELETE FROM docs_agent_hub_agents WHERE id = ?", agent_id)

    @contextmanager
    def _connect(self):
        if self.is_postgres:
            import psycopg

            connection = psycopg.connect(
                self.database, connect_timeout=CONNECT_SECONDS, prepare_threshold=None
            )
        else:
            Path(self.database).touch(mode=0o600)
            connection = sqlite3.connect(self.database, timeout=CONNECT_SECONDS)

        def run(statement: str, *values):
            if self.is_postgres:
                statement = statement.replace("?", "%s")
            return connection.execute(statement, values)

        try:
            yield run
            connection.commit()
        finally:
            connection.close()


def call(agent: Agent, method: str, path: str, **options) -> dict:
    """Send one request to an agent. Reading a website or a large file can take minutes."""
    wait_seconds = READING_SECONDS if path in SLOW_PATHS else REQUEST_SECONDS
    timeout = httpx2.Timeout(CONNECT_SECONDS, read=wait_seconds, write=REQUEST_SECONDS)
    try:
        response = httpx2.request(
            method,
            f"{agent.address}/manage/{path}",
            headers={"Authorization": f"Bearer {agent.token}"},
            timeout=timeout,
            follow_redirects=False,
            **options,
        )
    except (httpx2.HTTPError, httpx2.InvalidURL):
        raise AgentError(502, "unreachable") from None
    try:
        content = response.json()
    except ValueError:
        content = None
    if response.is_success and isinstance(content, dict):
        return content
    reason = content.get("error") if isinstance(content, dict) else None
    if response.status_code == 401:
        raise AgentError(502, "token")
    if response.status_code == 413 and reason != "size":
        raise AgentError(400, "size_host")
    if not isinstance(reason, str) or (response.status_code == 404 and reason != "not_found"):
        raise AgentError(502, "no_agent")
    raise AgentError(response.status_code, reason)
