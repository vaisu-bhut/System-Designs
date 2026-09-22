"""
break_scenarios.py - Week 2 Persistence Break Scenarios

Executes the 3 Break Scenarios from sd-persistence-break.ipynb:
1. Baseline: POST /estimate (201) & GET /quotes/{valid_id} (200)
2. Break 1: GET /quotes/not-a-real-id-at-all (400 Bad Request)
3. Break 2: GET /quotes/00000000-0000-0000-0000-000000000000 (404 Not Found)
4. Break 3: GET /quotes/__trigger_500__ (500 Internal Server Error)
"""

import os
import sys
import json
import time
import urllib.request
import urllib.error

# Default endpoint from your deployed stack (can also be passed via env var API_ENDPOINT or arg)
API_ENDPOINT = os.environ.get(
    "API_ENDPOINT",
    "https://ek7exnlzl9.execute-api.us-east-1.amazonaws.com"
)

if len(sys.argv) > 1:
    API_ENDPOINT = sys.argv[1].rstrip("/")


def send_http_request(url, method="GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload else None
    headers = {"Content-Type": "application/json"} if payload else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)

    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req) as resp:
            duration = (time.perf_counter() - start) * 1000
            body = resp.read().decode("utf-8")
            return resp.status, duration, body
    except urllib.error.HTTPError as e:
        duration = (time.perf_counter() - start) * 1000
        body = e.read().decode("utf-8")
        return e.code, duration, body
    except Exception as e:
        duration = (time.perf_counter() - start) * 1000
        return 500, duration, str(e)


def main():
    print("=" * 80)
    print(f"🎯 RUNNING WEEK 2 PERSISTENCE BREAK SCENARIOS")
    print(f"🌐 Target Endpoint: {API_ENDPOINT}")
    print("=" * 80)

    # -------------------------------------------------------------
    # 1. Baseline: POST /estimate (Happy Path)
    # -------------------------------------------------------------
    print("\n[Step 1: Baseline] Creating a valid quote (POST /estimate)...")
    post_payload = {
        "weight_kg": 3.0,
        "destination_zone": "regional",
        "speed_tier": "express"
    }
    status, duration, body = send_http_request(
        f"{API_ENDPOINT}/estimate", method="POST", payload=post_payload
    )
    print(f"  HTTP Status : {status} (Expected: 201 Created)")
    print(f"  Duration    : {duration:.2f} ms")
    print(f"  Body        : {body}")

    try:
        quote_id = json.loads(body).get("quote_id")
    except Exception:
        quote_id = None

    # -------------------------------------------------------------
    # 2. Baseline: GET /quotes/{valid_id} (Happy Path)
    # -------------------------------------------------------------
    if quote_id:
        print(f"\n[Step 2: Baseline] Fetching created quote (GET /quotes/{quote_id})...")
        status, duration, body = send_http_request(f"{API_ENDPOINT}/quotes/{quote_id}")
        print(f"  HTTP Status : {status} (Expected: 200 OK)")
        print(f"  Duration    : {duration:.2f} ms")
        print(f"  Body        : {body}")
    else:
        print("  ⚠️ Could not parse quote_id, skipping Step 2.")

    # -------------------------------------------------------------
    # 3. Break Scenario 1: Malformed ID (HTTP 400)
    # -------------------------------------------------------------
    print("\n" + "-" * 80)
    print("[Break Scenario 1] Malformed Quote ID (GET /quotes/not-a-real-id-at-all)...")
    status, duration, body = send_http_request(f"{API_ENDPOINT}/quotes/not-a-real-id-at-all")
    print(f"  HTTP Status : {status} (Expected: 400 Bad Request)")
    print(f"  Duration    : {duration:.2f} ms")
    print(f"  Body        : {body}")
    print("  -> Explanation: Handled by _validate_quote_id() regex check BEFORE hitting DynamoDB.")

    # -------------------------------------------------------------
    # 4. Break Scenario 2: Non-existent Valid ID (HTTP 404)
    # -------------------------------------------------------------
    print("\n" + "-" * 80)
    print("[Break Scenario 2] Valid format but non-existent ID (GET /quotes/00000000-0000-0000-0000-000000000000)...")
    status, duration, body = send_http_request(
        f"{API_ENDPOINT}/quotes/00000000-0000-0000-0000-000000000000"
    )
    print(f"  HTTP Status : {status} (Expected: 404 Not Found)")
    print(f"  Duration    : {duration:.2f} ms")
    print(f"  Body        : {body}")
    print("  -> Explanation: Passed UUID regex, queried DynamoDB, but Item was not found.")

    # -------------------------------------------------------------
    # 5. Break Scenario 3: Uncaught Sentinel Exception (HTTP 500)
    # -------------------------------------------------------------
    print("\n" + "-" * 80)
    print("[Break Scenario 3] Simulated Uncaught Exception (GET /quotes/__trigger_500__)...")
    status, duration, body = send_http_request(f"{API_ENDPOINT}/quotes/__trigger_500__")
    print(f"  HTTP Status : {status} (Expected: 500 Internal Server Error)")
    print(f"  Duration    : {duration:.2f} ms")
    print(f"  Body        : {body}")
    print("  -> Explanation: Raised raw RuntimeError in Lambda without try/except.")
    print("     The client receives generic Lambda error. The true stack trace is in CloudWatch Logs!")

    print("\n" + "=" * 80)
    print("📋 INSTRUCTIONS TO CHECK CLOUDWATCH LOGS:")
    print("=" * 80)
    print("Run the following commands in your terminal to see the exact stack trace:")
    print(r"""
$FUNCTION_NAME = "Week2ShippingEstimatorSta-ShippingEstimatorFunctio-2SIvcKBXe0lM"
$STREAM = (aws logs describe-log-streams --log-group-name "/aws/lambda/$FUNCTION_NAME" --order-by LastEventTime --descending --limit 1 --query "logStreams[0].logStreamName" --output text)
aws logs get-log-events --log-group-name "/aws/lambda/$FUNCTION_NAME" --log-stream-name "$STREAM"
""")
    print("=" * 80 + "\n")


if __name__ == "__main__":
    main()
