"""One mail table item -> one search document. THE SAME FUNCTION serves the live path (the indexer, fed by the DynamoDB stream) and the batch
path (scripts/reindex.py, fed by a table scan): both must produce byte-identical documents, so that rebuilding the index from the table gives the
index the stream built. That is the claim of the Dataflow model that this slice exists to test.

The mail table also holds one "#stats" item per mailbox (counters). Those are NOT mail and are never indexed (is_mail_item says so).
"""
BODY_LIMIT = 2000                       # characters of the body kept in the index; body_chars keeps the true length
REQUIRED = ("mailbox", "sk", "message_id", "event_time", "folder")


class BadItem(ValueError):
    """An item that cannot become a document (a required field is missing). Never retried: retrying cannot fix it."""


def is_mail_item(item):
    sk = item.get("sk")
    return isinstance(sk, str) and not sk.startswith("#")


def doc_id(item):
    """The document id: the item's own key, so one table item is one document and a redelivery overwrites instead of duplicating."""
    return f'{item["mailbox"]}|{item["sk"]}'


def mail_to_doc(item):
    missing = [name for name in REQUIRED if not item.get(name)]
    if missing:
        raise BadItem(f"missing {', '.join(missing)}")
    body = str(item.get("body") or "")
    doc = {
        "mailbox": str(item["mailbox"]),
        "sk": str(item["sk"]),
        "message_id": str(item["message_id"]),
        "from": str(item.get("from") or ""),
        "subject": str(item.get("subject") or ""),
        "body": body[:BODY_LIMIT],
        "body_chars": int(item.get("body_chars", len(body))),
        "event_time": str(item["event_time"]),
        "received_at": str(item.get("received_at") or ""),
        "window_start": str(item.get("window_start") or ""),
        "folder": str(item["folder"]),
        "folders": sorted(item.get("folders") or []),
    }
    if "lateness_seconds" in item:
        doc["lateness_seconds"] = float(item["lateness_seconds"])           # a Decimal in the table, a plain number in the document
    return doc
