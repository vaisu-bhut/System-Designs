"""
Reader Lambda - the mail server's read API (the OUTPUT CONTRACT)
=================================================================
Triggered by: API Gateway GET routes. It only reads; it never writes.

  GET /mailboxes/{mailbox}/inbox?day=YYYY-MM-DD   delivered on time, oldest SENT first; day is optional
  GET /mailboxes/{mailbox}/late                   delivered late (the LATE folder)
  GET /mailboxes/{mailbox}/folders/{name}         every delivered email (inbox or late) whose subject contains the rule word:
                                                  invoice, meeting or newsletter (case-insensitive); other names -> 404
  GET /quarantine?reason=...                      every email that was quarantined, with the reason; reason is optional
  GET /search?mailbox=&q=&from=&to=&engine=       delivered mail in one mailbox whose subject matches q, sent between from and to
                                                  (an ISO date or datetime, both inclusive); mailbox and q required.
                                                  TWO ENGINES, two meanings of "matches":
                                                    dynamodb    the subject CONTAINS q as a substring, case-insensitive (the original)
                                                    opensearch  the subject has EVERY WORD of q as a WHOLE WORD, case-insensitive, best match first
                                                  engine= picks one; without it the answer comes from OpenSearch when OPENSEARCH_URL is set, else DynamoDB.
                                                  There is NO silent fallback from one to the other: they do not mean the same thing.
  GET /stats                                      counts per mailbox and totals, for checking that nothing was lost or doubled

Every list answers   {"count": N, "messages": [ {message_id, from, subject, event_time, received_at, folder, folders, body_chars,
                      [lateness_seconds]} ]}.  The BODY is never returned: bodies can be hundreds of KB. body_chars is its length.
An OPENSEARCH search adds "engine": "opensearch", "total" (the true number of matches), a "score" on each message, and "truncated": true when
total is more than the MAX_HITS returned (a search result window is capped; DynamoDB returns every match).
event_time and received_at are UTC. Unknown mailbox -> an empty list (200).

Why expression placeholders everywhere (#names and :values): attribute names such as "from" are DynamoDB reserved words. With placeholders
no name can ever collide with one.
Why it pages: one Query or Scan returns at most 1 MB of data READ (before the projection drops the bodies), so a mailbox holding a few large
emails comes back in several pages. PAGE_LIMIT (optional) forces small pages, so tests can prove the paging loop works.
Cost note: /stats scans the whole mail table once. That is fine for grading and wasteful for a dashboard.
"""
import json
import logging
import os
import re
from decimal import Decimal

import boto3

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource("dynamodb")
mail_table = dynamodb.Table(os.environ["MAIL_TABLE"])
quarantine_table = dynamodb.Table(os.environ["QUARANTINE_TABLE"])
PAGE_LIMIT = int(os.environ["PAGE_LIMIT"]) if os.getenv("PAGE_LIMIT") else None
MAX_HITS = 10_000                                        # OpenSearch's default search window: no more than this many hits in one answer
OPENSEARCH_INDEX = os.getenv("OPENSEARCH_INDEX", "week8-mail")
_search_client = None

FOLDER_RULES = ("invoice", "meeting", "newsletter")     # the same rule words as the delivery agent
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NAMES = {"#mb": "mailbox", "#sk": "sk", "#mid": "message_id", "#from": "from", "#subj": "subject", "#et": "event_time", "#ra": "received_at",
         "#fo": "folder", "#fos": "folders", "#bc": "body_chars", "#ls": "lateness_seconds", "#slc": "subject_lc", "#dup": "duplicates",
         "#ml": "max_lateness_seconds", "#rs": "reason", "#to": "to", "#dr": "date_raw"}
MAIL_PROJECTION = ["#mb", "#sk", "#mid", "#from", "#subj", "#et", "#ra", "#fo", "#fos", "#bc", "#ls"]
QUARANTINE_PROJECTION = ["#mid", "#rs", "#to", "#from", "#subj", "#dr", "#ra", "#bc"]


def lambda_handler(event, context):
    route = event.get("resource") or event.get("path") or ""
    params = event.get("pathParameters") or {}
    query = event.get("queryStringParameters") or {}
    try:
        if route == "/mailboxes/{mailbox}/inbox":
            return _inbox(params["mailbox"], query.get("day"))
        if route == "/mailboxes/{mailbox}/late":
            return _late(params["mailbox"])
        if route == "/mailboxes/{mailbox}/folders/{name}":
            return _folder(params["mailbox"], params["name"])
        if route == "/quarantine":
            return _quarantine(query.get("reason"))
        if route == "/search":
            return _search(query)
        if route == "/stats":
            return _stats()
    except _BadRequest as exc:
        return _response(exc.status, {"error": str(exc)})
    return _response(404, {"error": f"No such route: {route}"})


class _BadRequest(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _inbox(mailbox, day):
    if day is not None and not DAY.match(day):
        raise _BadRequest("day must look like 2026-11-10")
    low, high = (day, day + "~") if day else ("0", "~")       # sort keys start with the event time; "~" sorts after every digit and letter
    return _messages(_query_mailbox(mailbox, low, high, "#fo = :folder", ["#fo"], {":folder": "inbox"}))


def _late(mailbox):
    return _messages(_query_mailbox(mailbox, "0", "~", "#fo = :folder", ["#fo"], {":folder": "late"}))


def _folder(mailbox, name):
    if name not in FOLDER_RULES:
        raise _BadRequest(f"unknown folder {name!r}; the rule folders are {', '.join(FOLDER_RULES)}", status=404)
    return _messages(_query_mailbox(mailbox, "0", "~", "contains(#fos, :name)", ["#fos"], {":name": name}))


def _search(query):
    mailbox, q = (query.get("mailbox") or "").strip(), (query.get("q") or "").strip().lower()
    if not mailbox or not q:
        raise _BadRequest("mailbox and q are required")
    low, high = (query.get("from") or "0"), ((query.get("to") + "~") if query.get("to") else "~")
    if _engine(query.get("engine")) == "dynamodb":
        return _messages(_query_mailbox(mailbox, low, high, "contains(#slc, :q)", ["#slc"], {":q": q}))
    return _search_opensearch(mailbox, q, low, high)


def _engine(requested):
    """Which engine answers a search. No silent fallback: a request for an engine that is not there is an error, never a different answer."""
    configured = bool(os.getenv("OPENSEARCH_URL"))
    if not requested:
        return "opensearch" if configured else "dynamodb"
    if requested not in ("opensearch", "dynamodb"):
        raise _BadRequest("engine must be opensearch or dynamodb")
    if requested == "opensearch" and not configured:
        raise _BadRequest("this deployment has no OpenSearch domain (OPENSEARCH_URL is not set)")
    return requested


def _search_opensearch(mailbox, q, low, high):
    """Whole-word search of the subject. The date bounds are the SAME string bounds on the sort key that the DynamoDB path uses (a keyword range is
    lexicographic, exactly like a key condition), so the two engines cut the same slice of the mailbox. Every word of q must be present."""
    global _search_client
    from search_client import SearchClient, SearchError       # imported here: the DynamoDB path (and its tests) never need it
    if _search_client is None:
        _search_client = SearchClient(os.environ["OPENSEARCH_URL"], OPENSEARCH_INDEX)
    body = {
        "size": MAX_HITS, "track_total_hits": True, "_source": {"excludes": ["body"]},
        "query": {"bool": {"filter": [{"term": {"mailbox": mailbox}}, {"range": {"sk": {"gte": low, "lte": high}}}],
                           "must": [{"match": {"subject": {"query": q, "operator": "and"}}}]}},
        "sort": [{"_score": "desc"}, {"sk": "asc"}],
    }
    try:
        answer = _search_client.search(body)
    except SearchError as exc:
        if "index_not_found_exception" in str(exc):          # nothing has been indexed yet: an empty mailbox, as in the DynamoDB path
            return _response(200, {"count": 0, "total": 0, "engine": "opensearch", "messages": []})
        logger.error("search_engine_error error=%s", exc, extra={"error": str(exc)})
        raise _BadRequest("the search engine did not answer; try engine=dynamodb for the substring search", 503)
    hits = answer["hits"]["hits"]
    total = answer["hits"]["total"]["value"]
    messages = []
    for hit in hits:
        doc = hit["_source"]
        message = {"message_id": doc["message_id"], "from": doc.get("from", ""), "subject": doc.get("subject", ""), "event_time": doc["event_time"],
                   "received_at": doc.get("received_at"), "folder": doc["folder"], "folders": doc.get("folders", []), "body_chars": int(doc.get("body_chars", 0))}
        if "lateness_seconds" in doc:
            message["lateness_seconds"] = float(doc["lateness_seconds"])
        message["score"] = hit["_score"]
        messages.append(message)
    result = {"count": len(messages), "total": total, "engine": "opensearch", "messages": messages}
    if total > len(messages):
        result["truncated"] = True
    return _response(200, result)


def _quarantine(reason):
    kwargs = {"ProjectionExpression": ", ".join(QUARANTINE_PROJECTION)}
    used = list(QUARANTINE_PROJECTION)
    if reason:
        kwargs["FilterExpression"], kwargs["ExpressionAttributeValues"] = "#rs = :r", {":r": reason}
        used.append("#rs")
    kwargs["ExpressionAttributeNames"] = _names(used)
    items = sorted(_paged(quarantine_table.scan, **kwargs), key=lambda i: (i.get("received_at", ""), i["message_id"]))
    return _response(200, {"count": len(items), "messages": [
        {"message_id": i["message_id"], "reason": i["reason"], "to": i.get("to"), "from": i.get("from"), "subject": i.get("subject"),
         "date_raw": i.get("date_raw"), "received_at": i.get("received_at"), "body_chars": int(i.get("body_chars", 0))} for i in items]})


def _stats():
    mailboxes = {}
    scan = _paged(mail_table.scan, ProjectionExpression="#mb, #sk, #fo, #dup, #ml",
                  ExpressionAttributeNames=_names(["#mb", "#sk", "#fo", "#dup", "#ml"]))
    for item in scan:
        box = mailboxes.setdefault(item["mailbox"], {"inbox": 0, "late": 0, "duplicates_collapsed": 0, "max_lateness_seconds": 0})
        if item["sk"] == "#stats":
            box["duplicates_collapsed"] = int(item.get("duplicates", 0))
            box["max_lateness_seconds"] = float(item.get("max_lateness_seconds", 0))
        else:
            box[item["folder"]] += 1
    by_reason = {}
    for i in _paged(quarantine_table.scan, ProjectionExpression="#rs", ExpressionAttributeNames=_names(["#rs"])):
        by_reason[i["reason"]] = by_reason.get(i["reason"], 0) + 1
    totals = {"inbox": sum(b["inbox"] for b in mailboxes.values()), "late": sum(b["late"] for b in mailboxes.values()),
              "duplicates_collapsed": sum(b["duplicates_collapsed"] for b in mailboxes.values()),
              "quarantined": sum(by_reason.values()), "quarantined_by_reason": by_reason}
    return _response(200, {"mailboxes": mailboxes, "totals": totals})


def _query_mailbox(mailbox, low, high, filter_expression, filter_names, filter_values):
    return _paged(
        mail_table.query,
        KeyConditionExpression="#mb = :mb AND #sk BETWEEN :low AND :high",
        FilterExpression=filter_expression,
        ProjectionExpression=", ".join(MAIL_PROJECTION),
        ExpressionAttributeNames=_names(["#mb", "#sk"] + MAIL_PROJECTION[2:] + filter_names),
        ExpressionAttributeValues={":mb": mailbox.strip().lower(), ":low": low, ":high": high, **filter_values},
    )


def _names(placeholders):
    """Only the placeholders an expression really uses may be passed: DynamoDB rejects unused ones."""
    return {p: NAMES[p] for p in dict.fromkeys(placeholders)}


def _paged(call, **kwargs):
    items = []
    while True:
        if PAGE_LIMIT:
            kwargs["Limit"] = PAGE_LIMIT
        page = call(**kwargs)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _messages(items):
    messages = []
    for i in items:
        m = {"message_id": i["message_id"], "from": i.get("from", ""), "subject": i.get("subject", ""), "event_time": i["event_time"],
             "received_at": i.get("received_at"), "folder": i["folder"], "folders": sorted(i.get("folders", [])),
             "body_chars": int(i.get("body_chars", 0))}
        if "lateness_seconds" in i:
            m["lateness_seconds"] = float(i["lateness_seconds"])
        messages.append(m)
    return _response(200, {"count": len(messages), "messages": messages})


def _json_default(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"cannot serialize {type(value)}")


def _response(status_code, body):
    return {"statusCode": status_code, "headers": {"Content-Type": "application/json"}, "body": json.dumps(body, default=_json_default)}
