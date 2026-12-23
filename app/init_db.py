"""
Create the tables and load the sample data.

Usage:  python app/init_db.py
"""
import pathlib
import time

import psycopg

from db import DSN

DB_DIR = pathlib.Path(__file__).resolve().parent.parent / "db"


def connect_with_wait(timeout=60):
    """The cluster needs a few seconds after 'docker compose up'. Keep trying."""
    deadline = time.time() + timeout
    while True:
        try:
            # autocommit: every statement is its own transaction (best for DDL).
            return psycopg.connect(DSN, autocommit=True)
        except psycopg.OperationalError as e:
            if time.time() > deadline:
                raise
            print(f"database not ready yet ({type(e).__name__}), retrying...")
            time.sleep(2)


def run_sql_file(conn, filename):
    text = (DB_DIR / filename).read_text(encoding="utf-8")
    # Drop comment lines, then split the file into single statements on ';'.
    lines = [line for line in text.splitlines() if not line.strip().startswith("--")]
    statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
    for statement in statements:
        conn.execute(statement)
    print(f"{filename}: {len(statements)} statements executed")


if __name__ == "__main__":
    with connect_with_wait() as conn:
        run_sql_file(conn, "schema.sql")
        run_sql_file(conn, "seed.sql")
        row = conn.execute("SELECT count(*), sum(balance) FROM accounts").fetchone()
        print(f"accounts: {row[0]}, total balance: {row[1]}")
