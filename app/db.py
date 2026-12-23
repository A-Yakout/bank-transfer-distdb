"""
Database access helpers for the bank transfer project.

  - a connection pool that points at HAProxy (so node failures are survivable)
  - run_transaction(): retries on serialization conflicts and dropped connections
"""
import os
import random
import time

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

# The app never talks to a CockroachDB node directly. Port 26257 is HAProxy.
DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://root@localhost:26257/defaultdb?sslmode=disable",
)

# Short max_lifetime and a health check make the pool drop connections to a
# node that has died instead of handing them to our code.
pool = ConnectionPool(
    DSN,
    min_size=2,
    max_size=20,
    max_lifetime=60,
    check=ConnectionPool.check_connection,
    kwargs={"row_factory": dict_row},  # rows come back as dicts: row["balance"]
    open=False,
)


def open_pool():
    pool.open(wait=True, timeout=30)


def close_pool():
    pool.close()


# SQLSTATE 40001: serialization failure (CockroachDB asks us to retry).
# Connection-level errors happen when a node dies mid-request.
RETRYABLE = (
    errors.SerializationFailure,
    psycopg.OperationalError,
    psycopg.InterfaceError,
)


def run_transaction(fn, max_retries=8, base_delay=0.05, max_delay=2.0):
    """
    Run fn(conn) inside a transaction, retrying on retryable errors.

    fn must be safe to run more than once: it gets a fresh transaction each
    attempt, and nothing from a failed attempt is kept.
    """
    attempt = 0
    while True:
        try:
            with pool.connection() as conn:
                with conn.transaction():
                    return fn(conn)
        except RETRYABLE as e:
            attempt += 1
            if attempt > max_retries:
                raise
            print(f"[retry {attempt}/{max_retries}] {type(e).__name__}: {e}")
            # Exponential backoff with full jitter
            delay = min(max_delay, base_delay * (2 ** attempt))
            time.sleep(random.uniform(0, delay))
        # Any other exception (constraint violation, business rule) is not
        # retried: it propagates to the caller.


if __name__ == "__main__":
    open_pool()
    print(run_transaction(lambda c: c.execute("SELECT version()").fetchone()))
    close_pool()
