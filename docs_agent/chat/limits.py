"""Daily limits, counted in SQLite or Postgres without storing an IP address.

The table has one row a day for each code: "all" for every question of the day, "ip:" for an
address, "browser:" for the random number of a browser and "challenge:" for a solved task.
"""

import hashlib
import hmac
import ipaddress
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

CONNECT_SECONDS = 5

CREATE_TABLE = """
    CREATE TABLE IF NOT EXISTS docs_agent_chat (
        day text NOT NULL,
        code text NOT NULL,
        questions integer NOT NULL,
        PRIMARY KEY (day, code)
    )"""
DELETE_OLD = "DELETE FROM docs_agent_chat WHERE day < ?"
READ = "SELECT questions FROM docs_agent_chat WHERE day = ? AND code = ?"
COUNT = """
    INSERT INTO docs_agent_chat (day, code, questions) VALUES (?, ?, 1)
    ON CONFLICT (day, code) DO UPDATE SET questions = docs_agent_chat.questions + 1
    RETURNING questions"""


def network_of(ip: str) -> str:
    """One IPv6 connection has a whole /64 network, so all of its addresses count as one."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if address.version == 4:
        return ip
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network((address, 64), strict=False))


class Limits:
    def __init__(self, database: str, key: bytes, visitor_questions: int, day_questions: int):
        self.database = database
        self.key = key
        self.visitor_questions = visitor_questions
        self.day_questions = day_questions
        self.is_postgres = database.startswith(("postgres://", "postgresql://"))
        self.table_exists = False

    def count(self, ip: str, browser: str | None, challenge: str) -> str | None:
        """Count one question. Return "altcha" or "limit" if it must not be answered.

        A refused question is not counted. The row "all" comes first, so that questions at the
        same moment wait for each other and cannot pass a limit together.
        """
        day = self._today()
        most = {"all": self.day_questions, f"challenge:{challenge}": 1}
        most[self._code(day, "ip", network_of(ip))] = self.visitor_questions
        if browser:
            most[self._code(day, "browser", browser)] = self.visitor_questions

        with closing(self._connect()) as connection:
            if not self.is_postgres:
                connection.execute("BEGIN IMMEDIATE")
            for code, limit in most.items():
                if self._run(connection, COUNT, day, code).fetchone()[0] > limit:
                    connection.rollback()
                    return "altcha" if code.startswith("challenge:") else "limit"
            self._run(connection, DELETE_OLD, day)
            connection.commit()
        return None

    def asked_today(self) -> int:
        with closing(self._connect()) as connection:
            row = self._run(connection, READ, self._today(), "all").fetchone()
        return row[0] if row else 0

    def _connect(self):
        if self.is_postgres:
            import psycopg

            connection = psycopg.connect(
                self.database, connect_timeout=CONNECT_SECONDS, prepare_threshold=None
            )
        else:
            connection = sqlite3.connect(self.database, timeout=CONNECT_SECONDS)
        if not self.table_exists:
            self._run(connection, CREATE_TABLE)
            connection.commit()
            self.table_exists = True
        return connection

    def _run(self, connection, statement: str, *values):
        if self.is_postgres:
            statement = statement.replace("?", "%s")
        return connection.execute(statement, values)

    def _today(self) -> str:
        return datetime.now(UTC).date().isoformat()

    def _code(self, day: str, kind: str, value: str) -> str:
        code = hmac.new(self.key, f"{day} {kind} {value}".encode(), hashlib.sha256)
        return f"{kind}:{code.hexdigest()}"
