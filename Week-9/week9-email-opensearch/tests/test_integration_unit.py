"""
Offline unit tests for Week 9 Email Server + OpenSearch + UI (no AWS required).

    python tests/test_integration_unit.py
"""
import importlib.util
import json
import os
import sys
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Mock AWS environment & boto3 before importing Lambda handlers
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("CLICKSTREAM_NAME", "week9-email-stream")
os.environ.setdefault("WINDOW_TABLE", "week9-window-aggregates")
os.environ.setdefault("LATE_TABLE", "week9-late-aggregates")
os.environ.setdefault("WATERMARK_TABLE", "week9-watermarks")
os.environ.setdefault("LATE_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123456789012/week9-late-events")
os.environ.setdefault("WINDOW_SIZE_SECONDS", "60")
os.environ.setdefault("GRACE_PERIOD_SECONDS", "30")
os.environ.setdefault("OPENSEARCH_URL", "https://search-test.us-east-1.es.amazonaws.com")

with patch("boto3.resource", return_value=MagicMock()), patch("boto3.client", return_value=MagicMock()):
    search_api = load_module("search_api", os.path.join(ROOT, "lambdas", "search_api", "handler.py"))
    aggregator = load_module("window_aggregator", os.path.join(ROOT, "lambdas", "window_aggregator", "handler.py"))
    producer = load_module("event_producer", os.path.join(ROOT, "lambdas", "event_producer", "handler.py"))

print("1. SEARCH API & UI HANDLER")
ui_resp = search_api.lambda_handler({"httpMethod": "GET", "path": "/"}, None)
check("GET / serves HTML UI with search, more_like_this, and cold-start controls",
      ui_resp["statusCode"] == 200 and "text/html" in ui_resp["headers"]["Content-Type"]
      and "runSearch()" in ui_resp["body"] and "more_like_this" in ui_resp["body"] and "Cold-Start" in ui_resp["body"])

dsl = search_api.build_search_query("report", kind="invoice", mailbox="user-002", size=10)
check("build_search_query creates multi_match (subject^2, body), bool.filter, and facets",
      dsl["query"]["bool"]["must"]["multi_match"]["fields"] == ["subject^2", "body"]
      and {"term": {"kind": "invoice"}} in dsl["query"]["bool"]["filter"]
      and {"term": {"mailbox": "user-002"}} in dsl["query"]["bool"]["filter"]
      and "by_kind" in dsl["aggs"] and "by_mailbox" in dsl["aggs"])

with patch.object(search_api, "_os_request", return_value=(200, {
    "took": 14, "hits": {"total": {"value": 1}, "hits": [{"_id": "m1", "_score": 2.5, "_source": {"subject": "report", "mailbox": "user-002", "kind": "invoice"}}]},
    "aggregations": {"by_kind": {"buckets": [{"key": "invoice", "doc_count": 1}]}, "by_mailbox": {"buckets": [{"key": "user-002", "doc_count": 1}]}},
})):
    sr = search_api.lambda_handler({"httpMethod": "GET", "path": "/search", "queryStringParameters": {"q": "report"}}, None)
    sbody = json.loads(sr["body"])
    check("GET /search returns OpenSearch hits, took ms, and facets", sr["statusCode"] == 200 and sbody["took"] == 14 and len(sbody["hits"]) == 1 and sbody["facets"]["by_kind"][0]["key"] == "invoice")

with patch.object(search_api, "_os_request", return_value=(200, {
    "took": 9, "aggregations": {"most_popular": {"buckets": [{"key": "finance-digest-0", "doc_count": 143}]}}
})):
    cold = search_api.lambda_handler({"httpMethod": "GET", "path": "/recommend", "queryStringParameters": {"items": ""}}, None)
    cbody = json.loads(cold["body"])
    check("GET /recommend with empty items triggers cold-start popularity fallback",
          cold["statusCode"] == 200 and cbody["newsletter_recs"]["fallback_used"] is True and cbody["newsletter_recs"]["recommendations"][0]["item"] == "finance-digest-0")

with patch.object(search_api, "_os_request", return_value=(200, {
    "took": 11, "aggregations": {"also_subscribe": {"buckets": [{"key": "tech-digest-1", "score": 0.7656, "doc_count": 62}]}}
})):
    warm = search_api.lambda_handler({"httpMethod": "GET", "path": "/recommend", "queryStringParameters": {"items": "tech-digest-0,tech-digest-3"}}, None)
    wbody = json.loads(warm["body"])
    check("GET /recommend with items uses significant_terms CF",
          warm["statusCode"] == 200 and wbody["newsletter_recs"]["fallback_used"] is False and wbody["newsletter_recs"]["recommendations"][0]["item"] == "tech-digest-1")

print("\n2. AGGREGATOR OPENSEARCH SYNC")
check("EMAILS_MAPPING enforces dynamic: strict and explicit types",
      aggregator.EMAILS_MAPPING["mappings"]["dynamic"] == "strict"
      and aggregator.EMAILS_MAPPING["mappings"]["properties"]["body"]["type"] == "text"
      and aggregator.EMAILS_MAPPING["mappings"]["properties"]["mailbox"]["type"] == "keyword")
check("_derive_kind classifies invoice, meeting, newsletter, and other",
      aggregator._derive_kind("Invoice 1042") == "invoice" and aggregator._derive_kind("Meeting Friday") == "meeting"
      and aggregator._derive_kind("Newsletter #5") == "newsletter" and aggregator._derive_kind("Lunch?") == "other")

print("\n3. EVENT PRODUCER CORS & VALIDATION")
bad = producer.lambda_handler({"httpMethod": "POST", "path": "/emails", "body": "{bad"}, None)
check("POST /emails rejects invalid JSON with 400 and CORS headers",
      bad["statusCode"] == 400 and bad["headers"]["Access-Control-Allow-Origin"] == "*")

print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
