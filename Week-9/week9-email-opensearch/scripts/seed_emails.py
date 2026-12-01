"""
Seed emails from Week 8 emails.csv into the deployed Week 9 Email Server API (POST /emails).

    python scripts/seed_emails.py --api-url https://xxxx.execute-api.us-east-1.amazonaws.com/prod --limit 100
"""
import argparse
import csv
import json
import sys
import urllib.request

csv.field_size_limit(2**31 - 1)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--api-url", required=True, help="ApiEndpoint output from Week9EmailSearchStack")
    p.add_argument("--csv", default="../../Week-8/email-kit/emails.csv", help="Path to emails.csv")
    p.add_argument("--limit", type=int, default=100, help="Number of rows to send")
    args = p.parse_args()

    base = args.api_url.rstrip("/")
    sent = ok = fail = 0
    with open(args.csv, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if sent >= args.limit:
                break
            payload = json.dumps({
                "message_id": row["message_id"],
                "to": row["to"],
                "from": row["sender"],
                "subject": row["subject"],
                "body": row["body"][:4000],
                "date": row["date"],
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base}/emails",
                data=payload,
                method="POST",
                headers={"Content-Type": "application/json", "X-Received-At": row["received_at"]},
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    if resp.status < 300:
                        ok += 1
                    else:
                        fail += 1
            except Exception as e:
                fail += 1
                if fail <= 3:
                    print(f"Error on {row['message_id']}: {e}")
            sent += 1
    print(f"Sent {sent} emails -> {ok} accepted (HTTP 202), {fail} failed")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
