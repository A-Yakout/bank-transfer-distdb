# Distributed Bank Transfer System

Final project for the Distributed Database Systems course (Fall 2026).
A simple banking transfer REST API on top of a 3-node CockroachDB v23.1 cluster behind HAProxy.

## Architecture

```
load test / curl  ->  Flask API (port 8000)  ->  HAProxy (port 26257)  ->  roach1 | roach2 | roach3
```

- **CockroachDB**: 3 nodes, default replication factor 3, so every range has a copy on each node and the cluster survives the loss of one node.
- **HAProxy**: spreads SQL connections over the nodes (round robin) and removes a node from rotation when its health check fails.
- **API**: Python, Flask, psycopg 3 with a connection pool.

## Schema

```mermaid
erDiagram
    CUSTOMERS ||--o{ ACCOUNTS : owns
    ACCOUNTS ||--o{ TRANSFERS : "sends (from_account)"
    ACCOUNTS ||--o{ TRANSFERS : "receives (to_account)"

    CUSTOMERS {
        UUID id PK
        VARCHAR name
        VARCHAR email UK
        TIMESTAMPTZ created_at
    }
    ACCOUNTS {
        UUID id PK
        UUID customer_id FK
        DECIMAL balance "CHECK balance >= 0"
        TIMESTAMPTZ created_at
    }
    TRANSFERS {
        UUID id PK "sent by the client (Idempotency-Key)"
        UUID from_account FK
        UUID to_account FK
        DECIMAL amount "CHECK amount > 0"
        TIMESTAMPTZ created_at
    }
```

Why it suits a distributed database:

- **UUID primary keys** instead of sequential integers, so new rows do not all land at the end of the key space. A small table still fits in one range with one leaseholder, so `db/split.sql` splits the tables by hand and scatters the ranges over the nodes.
- **Constraints in the database** (`balance >= 0`, `amount > 0`, foreign keys). They hold no matter which node receives the query.
- **The transfer id is supplied by the client**, which makes the write idempotent.

## How failed transactions are handled

| Requirement | Where | How |
|---|---|---|
| Retry on failed serialization | `app/db.py` `run_transaction` | SQLSTATE 40001 is caught and the whole transaction runs again, with exponential backoff and jitter, up to 8 times |
| Idempotent sends | `app/api.py` `create_transfer` | `Idempotency-Key` header becomes the transfer primary key, inserted with `ON CONFLICT (id) DO NOTHING`. A repeated key returns the stored transfer and does not touch balances |
| Connection failover | `haproxy/haproxy.cfg` + `app/db.py` | HAProxy health checks drop a dead node. The pool discards broken connections, and connection errors are retried on a new connection that lands on a live node |

## Run it

Requirements: Docker Desktop and Python 3.10+.

```bash
docker compose up -d                 # 3 CockroachDB nodes + HAProxy
pip install -r app/requirements.txt
python app/init_db.py                # tables + sample data
docker compose exec -T roach1 ./cockroach sql --insecure < db/split.sql   # spread ranges over the nodes
python app/api.py                    # API on http://localhost:8000
```

- CockroachDB admin UI: http://localhost:8080
- HAProxy stats: http://localhost:8404

## API

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/health` | | shows the node that answered |
| POST | `/customers` | `{"name", "email"}` | |
| POST | `/accounts` | `{"customer_id", "initial_balance"}` | |
| GET | `/accounts` | | |
| GET | `/accounts/<id>` | | |
| POST | `/transfers` | `{"from_account", "to_account", "amount"}` | header `Idempotency-Key: <uuid>` is required |
| GET | `/transfers/<id>` | | |
| GET | `/stats` | | account count, total balance, transfer count |

## Tests

Run in a second terminal while the API is running.

```bash
python loadtest/idempotency_test.py                      # same transfer sent 20 times, money moves once
python loadtest/concurrent_inserts.py --count 300        # many insertions at the same time
python loadtest/load_test.py --workers 16 --duration 60  # load test, shows transfers per node
```

Node failure test: start the load test, then in a third terminal:

```bash
docker compose kill roach2      # kill a node while the app is running
docker compose start roach2     # bring it back
```

The load test keeps running, the stopped node disappears from the per-node line, and the final checks still pass (total balance unchanged, no duplicated transfers).

Measured results are in `docs/REPORT.pdf` and `docs/results/`.
