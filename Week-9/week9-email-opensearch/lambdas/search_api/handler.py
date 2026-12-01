"""
SearchAndRecsApi Lambda (Week 9 Email Server + OpenSearch UI & API)
====================================================================
Serves the interactive Web UI (GET /) and instruments Amazon OpenSearch Service:
  - GET /search?q=...&kind=...&mailbox=...   BM25 multi_match + bool.filter + facets
  - GET /recommend?message_id=...&items=... more_like_this + significant_terms + cold-start fallback
  - GET /emails?mailbox=...                 DynamoDB Source-of-Truth inbox read
  - POST /seed-readers                      Seeds 400 synthetic readers into OpenSearch
  - GET /stats                              Cluster health + OpenSearch/DynamoDB counts
"""
import json
import os
import random
import urllib.error
import urllib.request
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

dynamodb = boto3.resource("dynamodb")
_session = boto3.session.Session()

OPENSEARCH_URL = os.environ.get("OPENSEARCH_URL", "").rstrip("/")
OPENSEARCH_REGION = os.environ.get("OPENSEARCH_REGION") or os.environ.get("AWS_REGION", "us-east-1")
EMAIL_INBOX_TABLE = os.environ.get("EMAIL_INBOX_TABLE", "week9-emails-inbox")

inbox_table = dynamodb.Table(EMAIL_INBOX_TABLE)
UI_HTML = (Path(__file__).parent / "index.html").read_text(encoding="utf-8")

TOPICS = ["finance", "sports", "tech", "travel"]


def _os_request(method: str, path: str, body: dict | None = None, raw: bytes | None = None, content_type: str = "application/json"):
    if not OPENSEARCH_URL:
        return 503, {"error": "OPENSEARCH_URL is not configured"}
    url = f"{OPENSEARCH_URL}{path}"
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    headers = {"Content-Type": content_type, "Accept": "application/json"}
    creds = _session.get_credentials().get_frozen_credentials()
    req = AWSRequest(method=method, url=url, data=data, headers=dict(headers))
    SigV4Auth(creds, "es", OPENSEARCH_REGION).add_auth(req)
    http_req = urllib.request.Request(url, data=data, method=method, headers=dict(req.headers.items()))
    try:
        with urllib.request.urlopen(http_req, timeout=20) as resp:
            txt = resp.read().decode("utf-8")
            return resp.status, (json.loads(txt) if txt[:1] in ("{", "[") else txt)
    except urllib.error.HTTPError as err:
        txt = err.read().decode("utf-8", "replace")
        return err.code, (json.loads(txt) if txt[:1] in ("{", "[") else txt)


def build_search_query(q: str, kind: str = "", mailbox: str = "", size: int = 15) -> dict:
    """Build OpenSearch bool query with BM25 multi_match, exact filters, and facet aggregations."""
    filters = []
    if kind:
        filters.append({"term": {"kind": kind}})
    if mailbox:
        filters.append({"term": {"mailbox": mailbox}})

    must = {"multi_match": {"query": q, "fields": ["subject^2", "body"]}} if q.strip() else {"match_all": {}}
    query = {"bool": {"must": must, "filter": filters}} if filters else must

    return {
        "size": max(1, min(size, 50)),
        "_source": ["message_id", "mailbox", "kind", "folder", "subject", "body", "received_at"],
        "query": query,
        "aggs": {
            "by_kind": {"terms": {"field": "kind", "size": 10}},
            "by_mailbox": {"terms": {"field": "mailbox", "size": 8}},
        },
    }


def _make_readers_world(seed=7, n_users=400, per_topic=10):
    rng = random.Random(seed)
    items = [f"{t}-digest-{i}" for t in TOPICS for i in range(per_topic)]
    topic_of = {it: it.split("-")[0] for it in items}
    weight = {it: 1 / (1 + int(it.rsplit("-", 1)[1])) for it in items}
    users = {}
    for n in range(n_users):
        topics = [rng.choice(TOPICS)] + ([rng.choice(TOPICS)] if rng.random() < 0.3 else [])
        picks = set()
        for _ in range(rng.randint(4, 12)):
            pool = [it for it in items if topic_of[it] in topics] if rng.random() < 0.85 else items
            picks.add(rng.choices(pool, weights=[weight[it] for it in pool])[0])
        users[f"u{n:03d}"] = sorted(picks)
    return users


def _handle_search(params: dict):
    q = params.get("q", "")
    kind = params.get("kind", "")
    mailbox = params.get("mailbox", "")
    size = int(params.get("size", "15") or "15")
    dsl = build_search_query(q, kind, mailbox, size)
    status, resp = _os_request("POST", "/emails/_search", body=dsl)
    if status == 404:
        return _json(200, {"took": 0, "total": 0, "hits": [], "facets": {"by_kind": [], "by_mailbox": []}, "note": "emails index not created yet"})
    if status >= 400:
        return _json(status, {"error": resp})

    hits = [
        {"_id": h["_id"], "_score": h.get("_score"), **h.get("_source", {})}
        for h in resp.get("hits", {}).get("hits", [])
    ]
    aggs = resp.get("aggregations", {})
    return _json(200, {
        "took": resp.get("took", 0),
        "total": resp.get("hits", {}).get("total", {}).get("value", 0),
        "hits": hits,
        "facets": {
            "by_kind": aggs.get("by_kind", {}).get("buckets", []),
            "by_mailbox": aggs.get("by_mailbox", {}).get("buckets", []),
        },
        "query_dsl": dsl,
    })


def _handle_recommend(params: dict):
    message_id = (params.get("message_id") or "").strip()
    items_raw = (params.get("items") or "").strip()
    picks = [x.strip() for x in items_raw.split(",") if x.strip()]

    result = {}
    if message_id:
        mlt_dsl = {
            "size": 5,
            "_source": ["message_id", "mailbox", "kind", "subject", "body"],
            "query": {
                "more_like_this": {
                    "fields": ["subject", "body"],
                    "like": [{"_index": "emails", "_id": message_id}],
                    "min_term_freq": 1,
                    "min_doc_freq": 1,
                }
            },
        }
        status, resp = _os_request("POST", "/emails/_search", body=mlt_dsl)
        if status == 200:
            result["content_based"] = {
                "method": "more_like_this",
                "seed_id": message_id,
                "took": resp.get("took", 0),
                "hits": [{"_id": h["_id"], "_score": h.get("_score"), **h.get("_source", {})} for h in resp.get("hits", {}).get("hits", [])],
            }
        else:
            result["content_based"] = {"method": "more_like_this", "error": resp}

    if picks:
        cf_dsl = {
            "size": 0,
            "query": {"terms": {"items": picks}},
            "aggs": {
                "also_subscribe": {
                    "significant_terms": {
                        "field": "items",
                        "size": 5,
                        "min_doc_count": 1,
                        "exclude": picks,
                    }
                }
            },
        }
        status, resp = _os_request("POST", "/readers/_search", body=cf_dsl)
        if status == 200:
            buckets = resp.get("aggregations", {}).get("also_subscribe", {}).get("buckets", [])
            result["newsletter_recs"] = {
                "method": "collaborative_filtering (significant_terms)",
                "fallback_used": False,
                "input_items": picks,
                "took": resp.get("took", 0),
                "recommendations": [{"item": b["key"], "score": round(b["score"], 4), "co_subscribers": b["doc_count"]} for b in buckets],
            }
        else:
            result["newsletter_recs"] = {"method": "significant_terms", "error": resp, "hint": "Click 'Seed 400 Readers' first"}
    else:
        pop_dsl = {"size": 0, "aggs": {"most_popular": {"terms": {"field": "items", "size": 5}}}}
        status, resp = _os_request("POST", "/readers/_search", body=pop_dsl)
        if status == 200:
            buckets = resp.get("aggregations", {}).get("most_popular", {}).get("buckets", [])
            result["newsletter_recs"] = {
                "method": "cold_start_popularity_fallback (terms agg)",
                "fallback_used": True,
                "input_items": [],
                "took": resp.get("took", 0),
                "recommendations": [{"item": b["key"], "subscribers": b["doc_count"]} for b in buckets],
            }
        else:
            result["newsletter_recs"] = {"method": "popularity_fallback", "error": resp, "hint": "Click 'Seed 400 Readers' first"}

    return _json(200, result)


def _handle_seed_readers():
    mapping = {
        "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0}},
        "mappings": {"dynamic": "strict", "properties": {"user": {"type": "keyword"}, "items": {"type": "keyword"}}},
    }
    _os_request("DELETE", "/readers")
    _os_request("PUT", "/readers", body=mapping)
    users = _make_readers_world()
    lines = []
    for u, items in users.items():
        lines.append(json.dumps({"index": {"_index": "readers", "_id": u}}))
        lines.append(json.dumps({"user": u, "items": items}))
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    status, resp = _os_request("POST", "/_bulk?refresh=true", raw=raw, content_type="application/x-ndjson")
    return _json(status if status < 500 else 500, {
        "readers_seeded": len(users),
        "errors": resp.get("errors") if isinstance(resp, dict) else True,
        "took": resp.get("took") if isinstance(resp, dict) else None,
    })


def _handle_emails_list(params: dict):
    mailbox = (params.get("mailbox") or "").strip()
    if mailbox:
        resp = inbox_table.query(KeyConditionExpression=Key("recipient").eq(mailbox), Limit=25, ScanIndexForward=False)
    else:
        resp = inbox_table.scan(Limit=25)
    return _json(200, {"count": len(resp.get("Items", [])), "items": resp.get("Items", [])})


def _handle_stats():
    _, health = _os_request("GET", "/_cluster/health")
    s_e, e_cnt = _os_request("GET", "/emails/_count")
    s_r, r_cnt = _os_request("GET", "/readers/_count")
    return _json(200, {
        "opensearch_url": OPENSEARCH_URL,
        "cluster_health": health.get("status") if isinstance(health, dict) else "unknown",
        "emails_indexed": e_cnt.get("count", 0) if s_e == 200 and isinstance(e_cnt, dict) else 0,
        "readers_indexed": r_cnt.get("count", 0) if s_r == 200 and isinstance(r_cnt, dict) else 0,
    })


def lambda_handler(event, context):
    method = (event.get("httpMethod") or "GET").upper()
    path = event.get("path") or "/"
    params = event.get("queryStringParameters") or {}

    if path in ("/", "/ui") and method == "GET":
        return {"statusCode": 200, "headers": {"Content-Type": "text/html; charset=utf-8"}, "body": UI_HTML}
    if path.endswith("/search") and method == "GET":
        return _handle_search(params)
    if path.endswith("/recommend") and method == "GET":
        return _handle_recommend(params)
    if path.endswith("/seed-readers") and method == "POST":
        return _handle_seed_readers()
    if path.endswith("/emails") and method == "GET":
        return _handle_emails_list(params)
    if path.endswith("/stats") and method == "GET":
        return _handle_stats()
    return _json(404, {"error": f"Unknown route: {method} {path}"})


def _json(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
        },
        "body": json.dumps(body, default=str),
    }
