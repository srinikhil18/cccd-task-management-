"""Copy your existing SQLite data into an empty PostgreSQL database.

    python copy_to_postgres.py data/tasks.db postgresql://user:password@host:5432/dbname

Stop the app first. The SQLite file is upgraded to the new layout, so keep a backup.
"""
import sys
from pathlib import Path

import db

TABLES = ("users", "departments", "memberships", "locations", "tasks", "reports", "notes")


def copy(source_path: str, target_url: str) -> None:
    if not Path(source_path).is_file():
        raise SystemExit(f"Not found: {source_path}")
    db.init(source_path)
    db.init(target_url)
    source, target = db.Database(source_path), db.Database(target_url)
    try:
        if not target.postgres:
            raise SystemExit("The second value must be a postgresql:// address.")
        if target.one("SELECT 1 AS x FROM users"):
            raise SystemExit("The PostgreSQL database already has users. Nothing was copied.")
        for table in reversed(TABLES):
            target.execute(f"DELETE FROM {table}")
        for table in TABLES:
            rows = source.all(f"SELECT * FROM {table}")
            for row in rows:
                names = list(row.keys())
                target.execute(f"INSERT INTO {table} ({','.join(names)})"
                               f" VALUES ({','.join('?' * len(names))})",
                               [row[n] for n in names])
            if table != "memberships":
                target.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'),"
                               f" COALESCE(MAX(id), 0) + 1, false) FROM {table}")
            print(f"{table}: {len(rows)} rows")
        target.con.commit()
    finally:
        source.close()
        target.close()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    copy(sys.argv[1], sys.argv[2])
