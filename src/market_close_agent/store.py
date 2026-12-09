import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with closing(self.connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS cache (
                    kind TEXT NOT NULL,
                    key TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (kind, key)
                )
            """)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def get(self, kind: str, key: str) -> Any:
        with closing(self.connect()) as connection:
            row = connection.execute(
                "SELECT payload FROM cache WHERE kind = ? AND key = ?", (kind, key)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, kind: str, key: str, value: object) -> None:
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False)
        with closing(self.connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO cache (kind, key, payload) VALUES (?, ?, ?)
                ON CONFLICT (kind, key) DO UPDATE SET payload = excluded.payload
            """,
                (kind, key, payload),
            )
