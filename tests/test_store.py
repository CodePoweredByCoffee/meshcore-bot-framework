import pytest

from meshcore_bot.store import SqliteStore

SCHEMA = """
CREATE TABLE notes (
    id   INTEGER PRIMARY KEY,
    body TEXT NOT NULL
);
"""


def test_migrate_insert_query(tmp_path):
    with SqliteStore(tmp_path / "t.db") as store:
        store.migrate(SCHEMA)
        store.execute("INSERT INTO notes (body) VALUES (?)", ("hello",))
        store.commit()
        rows = store.query("SELECT body FROM notes")
        assert [row["body"] for row in rows] == ["hello"]
        assert store.query_one("SELECT COUNT(*) AS n FROM notes")["n"] == 1


def test_transaction_rolls_back(tmp_path):
    with SqliteStore(tmp_path / "t.db") as store:
        store.migrate(SCHEMA)
        with pytest.raises(RuntimeError):
            with store.transaction() as db:
                db.execute("INSERT INTO notes (body) VALUES (?)", ("oops",))
                raise RuntimeError("fail")
        assert store.query_one("SELECT COUNT(*) AS n FROM notes")["n"] == 0


def test_transaction_commits(tmp_path):
    with SqliteStore(tmp_path / "t.db") as store:
        store.migrate(SCHEMA)
        with store.transaction() as db:
            db.execute("INSERT INTO notes (body) VALUES (?)", ("kept",))
        assert store.query_one("SELECT COUNT(*) AS n FROM notes")["n"] == 1
