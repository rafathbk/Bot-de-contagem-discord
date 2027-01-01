"""SQLite is the source of truth; an attempt's original verdict never changes."""
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .engine import Contagem


@dataclass(frozen=True)
class Attempt:
    message_id: int
    author_id: int
    number: int | None
    reason: str | None
    result: str
    expected: int
    deleted: bool
    edited: bool
    dismissed: bool
    notified: bool


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS counting_attempts (
                guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL, author_id INTEGER NOT NULL,
                number INTEGER, reason TEXT, result TEXT NOT NULL,
                expected INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0,
                edited INTEGER NOT NULL DEFAULT 0, dismissed INTEGER NOT NULL DEFAULT 0,
                notified INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(guild_id, channel_id, message_id)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS accepted_numbers
                ON counting_attempts(guild_id, channel_id, number) WHERE result='certo';
            CREATE TABLE IF NOT EXISTS counting_state (
                guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
                key TEXT NOT NULL, value INTEGER NOT NULL,
                PRIMARY KEY(guild_id, channel_id, key)
            );
        """)

    def close(self):
        self.db.close()

    def ping(self):
        self.db.execute("SELECT 1").fetchone()

    @staticmethod
    def _attempt(row):
        return Attempt(**{k: row[k] for k in Attempt.__dataclass_fields__}) if row else None

    def get(self, scope, message_id):
        return self._attempt(self.db.execute(
            "SELECT * FROM counting_attempts WHERE guild_id=? AND channel_id=? AND message_id=?",
            (*scope, message_id)).fetchone())

    def state(self, scope, key, default=None):
        row = self.db.execute(
            "SELECT value FROM counting_state WHERE guild_id=? AND channel_id=? AND key=?",
            (*scope, key)).fetchone()
        return row[0] if row else default

    def set_state(self, scope, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO counting_state VALUES (?,?,?,?)", (*scope, key, value))

    def cursor(self, scope):
        return self.db.execute(
            "SELECT COALESCE(MAX(message_id), 0) FROM counting_attempts WHERE guild_id=? AND channel_id=?",
            scope).fetchone()[0]

    def count(self, scope, meta):
        row = self.db.execute(
            """SELECT number, author_id FROM counting_attempts
               WHERE guild_id=? AND channel_id=? AND result='certo'
               ORDER BY number DESC LIMIT 1""", scope).fetchone()
        return Contagem(meta, row[0], row[1]) if row else Contagem(meta)

    def record(self, scope, message_id, author_id, number, reason, meta, historical=False):
        if self.get(scope, message_id):
            return None
        # Older unrecorded gateway events must not be evaluated out of order.
        if message_id <= self.cursor(scope):
            return None
        count = self.count(scope, meta)
        result, expected = count.adicionar(number, author_id)
        with self.db:
            self.db.execute(
                """INSERT INTO counting_attempts
                   (guild_id,channel_id,message_id,author_id,number,reason,result,expected,notified)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (*scope, message_id, author_id, number, reason, result, expected,
                 int(historical or result == "certo")))
        return self.get(scope, message_id)

    def flag(self, scope, message_id, field):
        if field not in {"deleted", "edited", "dismissed", "notified"}:
            raise ValueError(field)
        with self.db:
            self.db.execute(
                f"UPDATE counting_attempts SET {field}=1 WHERE guild_id=? AND channel_id=? AND message_id=?",
                (*scope, message_id))

    def attempts(self, scope):
        return [self._attempt(row) for row in self.db.execute(
            "SELECT * FROM counting_attempts WHERE guild_id=? AND channel_id=? ORDER BY message_id", scope)]

    def pending(self, scope):
        return [self._attempt(row) for row in self.db.execute(
            """SELECT * FROM counting_attempts WHERE guild_id=? AND channel_id=?
               AND result!='certo' AND deleted=0 AND dismissed=0 AND notified=0
               ORDER BY message_id""", scope)]

    def legacy_state(self, key):
        # The previous single-channel database supplied an optional cursor and role holder.
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='estado'").fetchone():
            return None
        row = self.db.execute("SELECT valor FROM estado WHERE chave=?", (key,)).fetchone()
        return row[0] if row else None

    def import_legacy(self, scope):
        """Keep old deleted-error statistics without evaluating them as live attempts."""
        with self.db:
            if self.db.execute(
                "SELECT 1 FROM counting_state WHERE key='legacy_imported' LIMIT 1"
            ).fetchone():
                return
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='erros_apagados'").fetchone():
                self.db.execute(
                    """INSERT OR IGNORE INTO counting_attempts
                       (guild_id,channel_id,message_id,author_id,result,expected,deleted,notified)
                       SELECT ?,?,id,autor,'errado',0,1,1 FROM erros_apagados""", scope)
            role = self.legacy_state("vergonha")
            if role:
                self.db.execute("INSERT OR IGNORE INTO counting_state VALUES (?,?,?,?)", (*scope,"vergonha",role))
            self.db.execute("INSERT OR IGNORE INTO counting_state VALUES (?,?,?,?)", (*scope,"legacy_imported",1))
