"""
load_test.py
Standalone load test against the live deployed API Gateway endpoint.
No dependency on any other project file.
"""

import json
import time
import random
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

API_URL = "https://ek7exnlzl9.execute-api.us-east-1.amazonaws.com/estimate"


def send_single_request(i):
    # 10% chance of sending a deliberate 400 error ("teleport" speed tier)
    if random.random() < 0.10:
        payload = {
            "weight_kg": round(random.uniform(1.0, 15.0), 2),
            "destination_zone": "local",
            "speed_tier": "teleport",
        }
    else:
        tier = random.choice(["standard", "express", "overnight"])
        zone = random.choice(["local", "regional", "international"])
        weight = round(random.uniform(0.5, 20.0), 2)
        payload = {"weight_kg": weight, "destination_zone": zone, "speed_tier": tier}

    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    start = time.time()
    try:
        with urllib.request.urlopen(req) as resp:
            latency = round((time.time() - start) * 1000, 2)
            return resp.status, latency
    except urllib.error.HTTPError as e:
        latency = round((time.time() - start) * 1000, 2)
        return e.code, latency
    except Exception:
        return 500, 0


def run_load_test(total_requests=120, max_workers=12):
    print("=" * 70)
    print(f"LOAD TEST ({total_requests} requests across {max_workers} threads)")
    print(f"Target URL: {API_URL}")
    print("=" * 70)

    start_time = time.time()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(send_single_request, range(total_requests)))
    total_time = time.time() - start_time

    status_success = sum(1 for status, _ in results if status in (200, 201))
    status_400 = sum(1 for status, _ in results if status == 400)
    status_500 = sum(1 for status, _ in results if status >= 500)
    latencies = [lat for _, lat in results if lat > 0]
    avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else 0

    print(f"Total Requests:      {total_requests}")
    print(f"Total Duration:      {total_time:.2f}s")
    print(f"Successful (200/201): {status_success}")
    print(f"Client Errors (400): {status_400}")
    print(f"Server Errors (500): {status_500}")
    print(f"Average Latency:     {avg_latency} ms")
    if latencies:
        print(f"Min Latency:         {min(latencies)} ms")
        print(f"Max Latency:         {max(latencies)} ms")
    print("=" * 70)


if __name__ == "__main__":
    run_load_test(total_requests=120, max_workers=12)
