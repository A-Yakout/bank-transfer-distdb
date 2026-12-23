"""
Idempotency test: the SAME transfer is sent many times at the same moment.
The money must move exactly once.

Usage:  python loadtest/idempotency_test.py --copies 20
"""
import argparse
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from common import call

parser = argparse.ArgumentParser()
parser.add_argument("--copies", type=int, default=20)
args = parser.parse_args()

accounts = call("GET", "/accounts").json()
source = max(accounts, key=lambda a: Decimal(a["balance"]))   # richest account
target = next(a for a in accounts if a["id"] != source["id"])
amount = Decimal("10.00")
key = str(uuid.uuid4())
payload = {"from_account": source["id"], "to_account": target["id"], "amount": str(amount)}


def send(_):
    response = call("POST", "/transfers", json=payload, headers={"Idempotency-Key": key})
    return response.status_code


with ThreadPoolExecutor(max_workers=args.copies) as executor:
    statuses = Counter(executor.map(send, range(args.copies)))

source_after = Decimal(call("GET", f"/accounts/{source['id']}").json()["balance"])
target_after = Decimal(call("GET", f"/accounts/{target['id']}").json()["balance"])

print(f"sent {args.copies} copies of one transfer of {amount}")
print(f"answers: {dict(statuses)}   (201 = executed, 200 = replayed)")
print(f"source balance: {source['balance']} -> {source_after}")
print(f"target balance: {target['balance']} -> {target_after}")
passed = (statuses[201] == 1 and statuses[200] == args.copies - 1
          and source_after == Decimal(source["balance"]) - amount
          and target_after == Decimal(target["balance"]) + amount)
print("RESULT:", "PASS" if passed else "FAIL")
