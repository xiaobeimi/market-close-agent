"""SQLite helpers for official-data tables and Chinese column comments."""

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path

COMMENT_TABLE = "schema_column_comment"


class ExchangeDatabase:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as connection:
            connection.execute(f"""
                CREATE TABLE IF NOT EXISTS {COMMENT_TABLE} (
                    table_name TEXT NOT NULL,
                    column_name TEXT NOT NULL,
                    comment TEXT NOT NULL,
                    PRIMARY KEY (table_name, column_name)
                )
            """)
            connection.execute(
                f"""
                INSERT INTO {COMMENT_TABLE} (table_name, column_name, comment)
                VALUES (?, ?, ?)
                ON CONFLICT (table_name, column_name) DO UPDATE SET comment = excluded.comment
                """,
                (COMMENT_TABLE, "table_name", "表名"),
            )
            connection.execute(
                f"""
                INSERT INTO {COMMENT_TABLE} (table_name, column_name, comment)
                VALUES (?, ?, ?)
                ON CONFLICT (table_name, column_name) DO UPDATE SET comment = excluded.comment
                """,
                (COMMENT_TABLE, "column_name", "字段名"),
            )
            connection.execute(
                f"""
                INSERT INTO {COMMENT_TABLE} (table_name, column_name, comment)
                VALUES (?, ?, ?)
                ON CONFLICT (table_name, column_name) DO UPDATE SET comment = excluded.comment
                """,
                (COMMENT_TABLE, "comment", "字段中文注释"),
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection

    def ensure_table(
        self,
        table: str,
        columns: Sequence[tuple[str, str, str]],
        constraints: Sequence[str] = (),
    ) -> None:
        """Ensure the table exists and matches the configured columns/comments."""
        body = []
        for index, (name, declaration, comment) in enumerate(columns):
            comma = "," if index < len(columns) - 1 or constraints else ""
            body.append(f"{name} {declaration}{comma} -- {comment}")
        body.extend(constraints)
        create_sql = "CREATE TABLE {name} (\n    " + "\n    ".join(body) + "\n)"
        wanted = [name for name, _declaration, _comment in columns]
        with self.connect() as connection:
            current = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table,),
            ).fetchone()
            if current is None:
                connection.execute(create_sql.format(name=table))
            else:
                existing = [
                    row[1] for row in connection.execute(f"PRAGMA table_info({table})")
                ]
                current_sql = current["sql"] or ""
                comments_stale = any(
                    f"-- {comment}" not in current_sql
                    for _name, _declaration, comment in columns
                )
                if existing != wanted or comments_stale:
                    temporary = f"{table}__new"
                    connection.execute(f"DROP TABLE IF EXISTS {temporary}")
                    connection.execute(create_sql.format(name=temporary))
                    shared = [name for name in wanted if name in existing]
                    if shared:
                        names = ", ".join(shared)
                        connection.execute(
                            f"INSERT INTO {temporary} ({names}) "
                            f"SELECT {names} FROM {table} ORDER BY rowid"
                        )
                    connection.execute(f"DROP TABLE {table}")
                    connection.execute(f"ALTER TABLE {temporary} RENAME TO {table}")
            connection.executemany(
                f"""
                INSERT INTO {COMMENT_TABLE} (table_name, column_name, comment)
                VALUES (?, ?, ?)
                ON CONFLICT (table_name, column_name) DO UPDATE SET comment = excluded.comment
                """,
                [(table, name, comment) for name, _declaration, comment in columns],
            )
            connection.execute(
                f"""
                DELETE FROM {COMMENT_TABLE}
                WHERE table_name = ? AND column_name NOT IN ({", ".join("?" for _ in columns)})
                """,
                (table, *wanted),
            )

    def comments(self, table: str) -> dict[str, str]:
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT column_name, comment FROM {COMMENT_TABLE}
                WHERE table_name = ? ORDER BY column_name
                """,
                (table,),
            )
            return {row["column_name"]: row["comment"] for row in rows}

    def upsert(
        self,
        table: str,
        rows: Sequence[Mapping[str, object]],
        key_columns: Sequence[str],
    ) -> int:
        if not rows:
            return 0
        columns = list(rows[0])
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(
            f"{column} = excluded.{column}"
            for column in columns
            if column not in key_columns
        )
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT ({', '.join(key_columns)}) DO UPDATE SET {updates}"
        )
        with self.connect() as connection:
            connection.executemany(sql, [tuple(row[column] for column in columns) for row in rows])
        return len(rows)
