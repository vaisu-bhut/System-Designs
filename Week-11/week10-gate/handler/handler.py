"""The mail server's Lambda: POST /emails stores a message, GET /search finds messages in ONE mailbox.

It knows nothing about tokens: the gate has already decided. But when the gate is on, API Gateway passes the verified claims of
the token along, and the server records WHO sent each message (the client_id of the machine) and says so in its answer.

Two engines for search. By default a message lives in DynamoDB only and GET /search is a DynamoDB query with a filter on the subject.
When the environment names an OpenSearch domain (SEARCH_ENDPOINT), every message is ALSO indexed there, and GET /search asks OpenSearch.
DynamoDB stays the place the mail is kept: if indexing fails the message is safe, and the answer says "indexed": false.
"""
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone

from search_client import SearchClient, SearchError

MAILBOX = re.compile(r"^[a-z0-9-]{1,40}$")
MESSAGE_ID = re.compile(r"^[A-Za-z0-9._@+-]{1,200}$")
MAX_HITS, MAX_PAGES, MAX_SUBJECT = 20, 10, 1000
_table_override = None          # tests put a fake table here
_client = None                  # the search client, made on first use
_table_cache = None             # the DynamoDB table, made ONCE per container (a new boto3 resource on every request cost seconds at 128 MB)


def _table():
    if _table_override is not None:
        return _table_override
    global _table_cache
    if _table_cache is None:
        import boto3
        _table_cache = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _table_cache


def _search_client():
    """The OpenSearch client, or None when the server runs without OpenSearch."""
    global _client
    endpoint = os.environ.get("SEARCH_ENDPOINT")
    if not endpoint:
        return None
    if _client is None or _client.endpoint != endpoint.rstrip("/"):
        _client = SearchClient(endpoint, os.environ.get("SEARCH_INDEX", "gate-emails"))
    return _client


def _reply(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json"}, "body": json.dumps(body)}


def _caller(event):
    claims = ((event.get("requestContext") or {}).get("authorizer") or {}).get("claims") or {}
    return claims.get("client_id") or claims.get("sub")          # None when the gate is off


def _send(event):
    try:
        message = json.loads(event.get("body") or "")
    except ValueError:
        return _reply(400, {"error": "the body must be JSON"})
    # As in Week 8: only mail we cannot even ADDRESS is refused. An empty subject is delivered as it is, and a very long one is cut, not refused.
    mailbox, subject = str(message.get("mailbox", "")), str(message.get("subject") or "").strip()[:MAX_SUBJECT]
    if not MAILBOX.match(mailbox):
        return _reply(400, {"error": "mailbox must be 1-40 characters: lowercase letters, digits, dashes"})
    message_id = message.get("message_id")
    if message_id is not None and not MESSAGE_ID.match(str(message_id)):
        return _reply(400, {"error": "message_id must be 1-200 characters: letters, digits and . _ @ + -"})
    now = time.time()                                    # ONE reading of the clock: the id and the timestamp agree
    item = {
        "mailbox": mailbox,
        # With a message_id the write is IDEMPOTENT: sending the same message again overwrites it instead of adding a copy.
        "id": str(message_id) if message_id is not None else f"{int(now * 1000):013d}-{uuid.uuid4().hex[:8]}",       # otherwise sorts by time
        "subject": subject,
        "subject_lc": subject.lower(),
        "body": str(message.get("body", ""))[:2000],
        "received_at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds"),      # to the millisecond: "newest first" needs it
        "sent_by": _caller(event) or "nobody-asked",
    }
    _table().put_item(Item=item)                      # the mail is kept first: whatever happens to the index, it is safe
    result = {"id": item["id"], "mailbox": mailbox, "sent_by": item["sent_by"]}
    client = _search_client()
    if client is not None:
        try:
            client.ensure_index()
            client.index_doc(f"{mailbox}:{item['id']}", {"mailbox": mailbox, "subject": subject, "body": item["body"],
                                                         "received_at": item["received_at"], "sent_by": item["sent_by"]})
            result["indexed"] = True
        except SearchError as e:
            print(json.dumps({"event": "index_failed", "id": item["id"], "error": str(e)[:300]}))
            result["indexed"] = False
    return _reply(201, result)


def _search(event):
    params = event.get("queryStringParameters") or {}
    mailbox, q = str(params.get("mailbox", "")), str(params.get("q", "")).strip().lower()
    if not MAILBOX.match(mailbox):
        return _reply(400, {"error": "mailbox is required"})
    client = _search_client()
    if client is not None:
        return _search_opensearch(client, mailbox, q, _caller(event))
    kwargs = {"KeyConditionExpression": "mailbox = :m", "ExpressionAttributeValues": {":m": mailbox}, "ScanIndexForward": False}
    if q:
        kwargs["FilterExpression"] = "contains(subject_lc, :q)"
        kwargs["ExpressionAttributeValues"][":q"] = q
    hits, pages = [], 0
    while len(hits) < MAX_HITS and pages < MAX_PAGES:                 # a filter is applied AFTER a page is read, so keep paging
        page = _table().query(**kwargs)
        pages += 1
        hits += [{"id": i["id"], "subject": i["subject"], "sent_by": i.get("sent_by")} for i in page.get("Items", [])]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return _reply(200, {"mailbox": mailbox, "q": q, "engine": "dynamodb", "count": min(len(hits), MAX_HITS), "hits": hits[:MAX_HITS], "caller": _caller(event)})


def _search_opensearch(client, mailbox, q, caller):
    """The messages of ONE mailbox (an exact filter on the keyword field), ranked by how well the subject matches the words of q."""
    query = {"bool": {"filter": [{"term": {"mailbox": mailbox}}], "must": [{"match": {"subject": q}}] if q else [{"match_all": {}}]}}
    body = {"size": MAX_HITS, "track_total_hits": True, "query": query}
    if not q:
        body["sort"] = [{"received_at": {"order": "desc"}}]          # no words to rank by: newest first
    try:
        client.ensure_index()
        answer = client.search(body)
    except SearchError as e:
        return _reply(502, {"error": "the search engine did not answer", "detail": str(e)[:200]})
    hits = [{"id": h["_id"].split(":", 1)[-1], "subject": h["_source"].get("subject"), "sent_by": h["_source"].get("sent_by"), "score": h.get("_score")} for h in answer["hits"]["hits"]]
    return _reply(200, {"mailbox": mailbox, "q": q, "engine": "opensearch", "total": answer["hits"]["total"]["value"], "count": len(hits), "hits": hits, "caller": caller})


def handler(event, context):
    route = (event.get("httpMethod"), event.get("resource") or event.get("path"))
    if route == ("POST", "/emails"):
        return _send(event)
    if route == ("GET", "/search"):
        return _search(event)
    return _reply(404, {"error": "no such route"})
