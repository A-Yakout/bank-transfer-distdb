"""Small helpers shared by the test scripts."""
import time

import requests

API = "http://localhost:8000"


def call(method, path, retries=5, **kwargs):
    """
    HTTP call that retries when the API is unreachable or answers 5xx.

    The caller always passes the same Idempotency-Key on every retry, so
    resending a transfer here is safe.
    """
    for attempt in range(retries + 1):
        try:
            response = requests.request(method, API + path, timeout=30, **kwargs)
            if response.status_code < 500:
                return response
        except requests.RequestException:
            response = None
        if attempt < retries:
            time.sleep(0.2 * (attempt + 1))
    return response


def get_stats():
    return call("GET", "/stats").json()


def percentile(sorted_values, p):
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, int(len(sorted_values) * p / 100))
    return sorted_values[index]
