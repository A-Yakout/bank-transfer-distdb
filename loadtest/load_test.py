"""
Load test: many workers send random transfers at the same time.

Usage:  python loadtest/load_test.py --workers 16 --duration 60

While it runs, stop a node (docker compose stop roach2) and watch the
per-node line: the dead node disappears and the transfers keep going.
"""
import argparse
import random
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from common import call, get_stats, percentile

parser = argparse.ArgumentParser()
parser.add_argument("--workers", type=int, default=16)
parser.add_argument("--duration", type=int, default=30, help="seconds")
parser.add_argument("--duplicates", type=float, default=0.1,
                    help="share of transfers that are sent a second time with the same key")
args = parser.parse_args()

lock = threading.Lock()          # protects the shared counters below
results = Counter()              # ok / replayed / insufficient / failed ...
nodes_total = Counter()          # transfers served per node, whole run
nodes_window = Counter()         # same, since the last progress line
latencies = []
stop_at = time.time() + args.duration


def send_transfer(accounts):
    source, target = random.sample(accounts, 2)
    key = str(uuid.uuid4())
    payload = {"from_account": source, "to_account": target,
               "amount": f"{random.randint(1, 5000) / 100:.2f}"}

    started = time.time()
    response = call("POST", "/transfers", json=payload, headers={"Idempotency-Key": key})
    elapsed = time.time() - started

    with lock:
        latencies.append(elapsed)
        if response is None or response.status_code >= 500:
            results["failed"] += 1
            return
        if response.status_code == 409:
            results["insufficient"] += 1
            return
        if response.status_code not in (200, 201):
            results["rejected"] += 1
            return
        results["ok"] += 1
        node = response.json()["node"]
        nodes_total[node] += 1
        nodes_window[node] += 1

    # Send some transfers again with the same key, like a client that did
    # not receive the first answer. The API must answer "replayed".
    if random.random() < args.duplicates:
        again = call("POST", "/transfers", json=payload, headers={"Idempotency-Key": key})
        with lock:
            if again is not None and again.status_code == 200 and again.json()["replayed"]:
                results["duplicates_replayed"] += 1
            else:
                results["duplicates_wrong"] += 1


def worker(accounts):
    while time.time() < stop_at:
        send_transfer(accounts)


def progress():
    started = time.time()
    while time.time() < stop_at:
        time.sleep(2)
        with lock:
            window = dict(sorted(nodes_window.items()))
            nodes_window.clear()
            print(f"[{time.time() - started:5.0f}s] ok={results['ok']} "
                  f"insufficient={results['insufficient']} failed={results['failed']} "
                  f"| per node in last 2s: {window}")


# Only accounts that hold money take part (other tests create empty accounts).
accounts = [row["id"] for row in call("GET", "/accounts").json() if float(row["balance"]) > 0]
before = get_stats()
print(f"{len(accounts)} accounts, total balance before: {before['total_balance']}")

threading.Thread(target=progress, daemon=True).start()
started = time.time()
with ThreadPoolExecutor(max_workers=args.workers) as executor:
    for _ in range(args.workers):
        executor.submit(worker, accounts)
elapsed = time.time() - started

after = get_stats()
latencies.sort()
new_transfers = int(after["transfers"]) - int(before["transfers"])

print("\n================ RESULTS ================")
print(f"workers: {args.workers}, duration: {elapsed:.1f}s")
print(f"requests: {len(latencies)}  ({len(latencies) / elapsed:.1f} per second)")
for name in ("ok", "insufficient", "rejected", "failed", "duplicates_replayed", "duplicates_wrong"):
    print(f"  {name:20} {results[name]}")
print(f"latency ms: p50={percentile(latencies, 50) * 1000:.0f} "
      f"p95={percentile(latencies, 95) * 1000:.0f} p99={percentile(latencies, 99) * 1000:.0f}")
print("transfers per node:")
for node, count in sorted(nodes_total.items()):
    print(f"  node {node}: {count}  ({100 * count / max(1, results['ok']):.1f}%)")

print("\n================ CHECKS =================")
print(f"total balance before={before['total_balance']} after={after['total_balance']}  ->  "
      f"{'PASS' if before['total_balance'] == after['total_balance'] else 'FAIL'}")
print(f"transfers in database={new_transfers} successful requests={results['ok']}  ->  "
      f"{'PASS' if new_transfers == results['ok'] else 'FAIL'}")
print(f"duplicates not replayed={results['duplicates_wrong']}  ->  "
      f"{'PASS' if results['duplicates_wrong'] == 0 else 'FAIL'}")
