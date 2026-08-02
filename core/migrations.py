"""Versioned raw-SQL migration runner using SQLite ``user_version``."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = PROJECT_ROOT / "migrations"
_MIGRATION_RE = re.compile(r"^(\d{3,})_[a-z0-9_]+\.sql$")


class MigrationError(RuntimeError):
    pass


def available_migrations(directory: Path = MIGRATIONS_DIR) -> list[tuple[int, Path]]:
    migrations: list[tuple[int, Path]] = []
    for path in directory.glob("*.sql"):
        match = _MIGRATION_RE.match(path.name)
        if match:
            migrations.append((int(match.group(1)), path))
    migrations.sort()
    versions = [version for version, _ in migrations]
    if versions != sorted(set(versions)):
        raise MigrationError("Migration versions must be unique")
    return migrations


def latest_schema_version(directory: Path = MIGRATIONS_DIR) -> int:
    migrations = available_migrations(directory)
    return migrations[-1][0] if migrations else 0


def _has_user_tables(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        """SELECT EXISTS(
               SELECT 1 FROM sqlite_master
               WHERE type='table' AND name NOT LIKE 'sqlite_%'
           )"""
    ).fetchone()[0] == 1


def migrate(db_path: str | Path, directory: Path = MIGRATIONS_DIR) -> int:
    """Apply every pending migration and return the resulting schema version.

    Version-zero databases that already contain the legacy ad-hoc schema are not
    mutated in place.  They must go through the verified backup/rebuild command.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current == 0 and _has_user_tables(conn):
            raise MigrationError(
                "Legacy schema detected. Run 'make rebuild-db' to back up and rebuild safely."
            )

        migrations = available_migrations(directory)
        latest = migrations[-1][0] if migrations else 0
        if current > latest:
            raise MigrationError(
                f"Database schema {current} is newer than supported version {latest}"
            )

        pending = [item for item in migrations if item[0] > current]
        if pending:
            # sqlite3.executescript commits any open Python transaction before it
            # starts. Build one script so a multi-version upgrade is indivisible.
            # In particular, a v1 -> v3 attempt cannot strand the database at v2.
            script = ["BEGIN IMMEDIATE;"]
            for version, migration_path in pending:
                script.append(migration_path.read_text(encoding="utf-8"))
                script.append(f"PRAGMA user_version={version};")
            script.append("COMMIT;")
            try:
                conn.executescript("\n".join(script))
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                names = ", ".join(path.name for _, path in pending)
                raise MigrationError(f"Migration chain [{names}] failed: {exc}") from exc
            current = pending[-1][0]
        return current
    finally:
        conn.close()
