"""A tiny, opinionated SQLite wrapper. Bots own their schema."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path


class SqliteStore:
    """One connection, explicit migrations, and a transaction helper."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout = 5000")

    @property
    def connection(self) -> sqlite3.Connection:
        return self._db

    def migrate(self, schema: str) -> None:
        self._db.executescript(schema)
        self._db.commit()

    def execute(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Cursor:
        return self._db.execute(sql, params)

    def executemany(self, sql: str, rows: Iterable[Sequence[object]]) -> sqlite3.Cursor:
        return self._db.executemany(sql, rows)

    def query(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        return self._db.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Row | None:
        return self._db.execute(sql, params).fetchone()

    def commit(self) -> None:
        self._db.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._db
        except Exception:
            self._db.rollback()
            raise
        else:
            self._db.commit()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> SqliteStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
