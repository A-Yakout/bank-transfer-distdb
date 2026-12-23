"""
Concurrent insertions test: create many accounts at the same moment.

Usage:  python loadtest/concurrent_inserts.py --count 300 --workers 30
"""
import argparse
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from common import call, get_stats

parser = argparse.ArgumentParser()
parser.add_argument("--count", type=int, default=300)
parser.add_argument("--workers", type=int, default=30)
args = parser.parse_args()

# One new customer owns all the accounts created by this test.
customer = call("POST", "/customers", json={
    "name": "Insert Test", "email": f"insert-{uuid.uuid4().hex[:8]}@example.com"}).json()
before = get_stats()


def create_account(_):
    response = call("POST", "/accounts",
                    json={"customer_id": customer["id"], "initial_balance": "0"})
    if response is None or response.status_code != 201:
        return None
    return response.json()


with ThreadPoolExecutor(max_workers=args.workers) as executor:
    created = [row for row in executor.map(create_account, range(args.count)) if row]

after = get_stats()
ids = {row["id"] for row in created}
nodes = Counter(row["node"] for row in created)
added = int(after["accounts"]) - int(before["accounts"])

print(f"requested={args.count} created={len(created)} unique ids={len(ids)} new rows in database={added}")
print("inserts per node:", dict(sorted(nodes.items())))
passed = len(created) == len(ids) == added == args.count
print("RESULT:", "PASS" if passed else "FAIL")
