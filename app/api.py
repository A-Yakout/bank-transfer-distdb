"""
REST API for the bank transfer system.

Usage:  python app/api.py        (listens on http://localhost:8000)
"""
import uuid
from decimal import Decimal, InvalidOperation

from flask import Flask, jsonify, request
from psycopg import errors

import db

app = Flask(__name__)


# ---------------------------------------------------------------- errors ----

class ApiError(Exception):
    """A problem caused by the request itself. Never retried."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


@app.errorhandler(ApiError)
def handle_api_error(e):
    return jsonify(error=e.message), e.status


@app.errorhandler(Exception)
def handle_unexpected_error(e):
    # Reached when run_transaction gave up after all its retries.
    return jsonify(error=f"{type(e).__name__}: {e}"), 503


# --------------------------------------------------------------- helpers ----

def parse_uuid(value, field):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise ApiError(400, f"{field} must be a valid UUID")


def parse_amount(value, field, allow_zero=False):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ApiError(400, f"{field} must be a number")
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero):
        raise ApiError(400, f"{field} must be positive")
    if amount != amount.quantize(Decimal("0.01")):
        raise ApiError(400, f"{field} can have at most 2 decimal places")
    return amount


def json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "request body must be a JSON object")
    return body


def to_json(row):
    """UUID, Decimal and datetime are not JSON types. Send them as strings."""
    return {key: str(value) for key, value in row.items()}


def current_node(conn):
    """Which CockroachDB node is serving this connection (the gateway node)."""
    return conn.execute("SELECT crdb_internal.node_id() AS node").fetchone()["node"]


# ---------------------------------------------------------------- routes ----

@app.get("/health")
def health():
    node = db.run_transaction(current_node)
    return jsonify(status="ok", node=node)


@app.post("/customers")
def create_customer():
    body = json_body()
    name = str(body.get("name", "")).strip()
    email = str(body.get("email", "")).strip().lower()
    if not name or "@" not in email:
        raise ApiError(400, "name and a valid email are required")

    # The id is generated ONCE, outside the retried function. Every retry
    # reuses it, so a retry after a lost connection cannot insert a second row.
    customer_id = uuid.uuid4()

    def tx(conn):
        conn.execute(
            "INSERT INTO customers (id, name, email) VALUES (%s, %s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (customer_id, name, email),
        )
        row = conn.execute("SELECT * FROM customers WHERE id = %s", (customer_id,)).fetchone()
        return row, current_node(conn)

    try:
        row, node = db.run_transaction(tx)
    except errors.UniqueViolation:
        raise ApiError(409, "email already registered")
    return jsonify(to_json(row) | {"node": node}), 201


@app.post("/accounts")
def create_account():
    body = json_body()
    customer_id = parse_uuid(body.get("customer_id"), "customer_id")
    balance = parse_amount(body.get("initial_balance", 0), "initial_balance", allow_zero=True)
    account_id = uuid.uuid4()  # generated once, reused by every retry

    def tx(conn):
        conn.execute(
            "INSERT INTO accounts (id, customer_id, balance) VALUES (%s, %s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (account_id, customer_id, balance),
        )
        row = conn.execute("SELECT * FROM accounts WHERE id = %s", (account_id,)).fetchone()
        return row, current_node(conn)

    try:
        row, node = db.run_transaction(tx)
    except errors.ForeignKeyViolation:
        raise ApiError(404, "customer not found")
    return jsonify(to_json(row) | {"node": node}), 201


@app.get("/accounts")
def list_accounts():
    rows = db.run_transaction(
        lambda conn: conn.execute(
            "SELECT * FROM accounts ORDER BY created_at, id LIMIT 1000"
        ).fetchall()
    )
    return jsonify([to_json(row) for row in rows])


@app.get("/accounts/<account_id>")
def get_account(account_id):
    account_id = parse_uuid(account_id, "account id")
    row = db.run_transaction(
        lambda conn: conn.execute(
            "SELECT * FROM accounts WHERE id = %s", (account_id,)
        ).fetchone()
    )
    if row is None:
        raise ApiError(404, "account not found")
    return jsonify(to_json(row))


@app.post("/transfers")
def create_transfer():
    # The client chooses the transfer id and sends it in a header. If the
    # client is not sure its request arrived, it sends it again with the SAME
    # key, and the money still moves only once.
    key = request.headers.get("Idempotency-Key")
    if not key:
        raise ApiError(400, "Idempotency-Key header is required")
    transfer_id = parse_uuid(key, "Idempotency-Key")

    body = json_body()
    from_account = parse_uuid(body.get("from_account"), "from_account")
    to_account = parse_uuid(body.get("to_account"), "to_account")
    amount = parse_amount(body.get("amount"), "amount")
    if from_account == to_account:
        raise ApiError(400, "from_account and to_account must be different")

    def tx(conn):
        node = current_node(conn)

        # Step 1: claim the transfer id. If it already exists, nothing is
        # inserted and RETURNING gives back no row.
        inserted = conn.execute(
            "INSERT INTO transfers (id, from_account, to_account, amount) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
            (transfer_id, from_account, to_account, amount),
        ).fetchone()

        if inserted is None:
            # This key was already processed: return the stored result and
            # do NOT touch the balances again.
            existing = conn.execute(
                "SELECT * FROM transfers WHERE id = %s", (transfer_id,)
            ).fetchone()
            same_request = (
                existing["from_account"] == from_account
                and existing["to_account"] == to_account
                and existing["amount"] == amount
            )
            if not same_request:
                raise ApiError(422, "Idempotency-Key was already used for a different transfer")
            return existing, node, True

        # Step 2: take the money out, only if there is enough of it.
        debited = conn.execute(
            "UPDATE accounts SET balance = balance - %s "
            "WHERE id = %s AND balance >= %s RETURNING balance",
            (amount, from_account, amount),
        ).fetchone()
        if debited is None:
            # Raising inside the transaction rolls back step 1 as well.
            raise ApiError(409, "insufficient funds")

        # Step 3: put the money in the destination account.
        conn.execute(
            "UPDATE accounts SET balance = balance + %s WHERE id = %s",
            (amount, to_account),
        )

        transfer = conn.execute(
            "SELECT * FROM transfers WHERE id = %s", (transfer_id,)
        ).fetchone()
        return transfer, node, False

    try:
        transfer, node, replayed = db.run_transaction(tx)
    except errors.ForeignKeyViolation:
        raise ApiError(404, "from_account or to_account does not exist")

    status = 200 if replayed else 201
    return jsonify(to_json(transfer) | {"node": node, "replayed": replayed}), status


@app.get("/transfers/<transfer_id>")
def get_transfer(transfer_id):
    transfer_id = parse_uuid(transfer_id, "transfer id")
    row = db.run_transaction(
        lambda conn: conn.execute(
            "SELECT * FROM transfers WHERE id = %s", (transfer_id,)
        ).fetchone()
    )
    if row is None:
        raise ApiError(404, "transfer not found")
    return jsonify(to_json(row))


@app.get("/stats")
def stats():
    """Totals used by the tests to prove that no money was created or lost."""

    def tx(conn):
        accounts = conn.execute(
            "SELECT count(*) AS accounts, COALESCE(sum(balance), 0) AS total_balance FROM accounts"
        ).fetchone()
        transfers = conn.execute("SELECT count(*) AS transfers FROM transfers").fetchone()
        return accounts | transfers

    return jsonify(to_json(db.run_transaction(tx)))


if __name__ == "__main__":
    db.open_pool()
    # threaded=True: each HTTP request gets its own thread, so many requests
    # run at the same time and really do compete inside the database.
    app.run(host="0.0.0.0", port=8000, threaded=True)
