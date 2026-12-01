"""
Indexer Lambda - email edition: keeps the search index in step with the mail table.

Fed by the DynamoDB STREAM of the mail table (NEW_AND_OLD_IMAGES is not needed: the new image is enough). For each record:
  - an INSERT or MODIFY of a mail item  -> index the document (create or replace; the id is the item's own key, so a redelivery changes nothing);
  - a REMOVE of a mail item             -> delete the document (nothing in the lab deletes mail; this keeps the index honest if something ever does);
  - anything on a "#stats" item         -> ignored: those are counters, not mail (and they change on every duplicate).
The whole batch goes to the domain in ONE bulk request, signed with the Lambda's own IAM role (SigV4).

FAILURES, in three kinds:
  1. The request as a whole fails (the domain unreachable, refused, overloaded): the function RAISES. Lambda retries the batch, bisecting it
     if asked to, and after the configured attempts records the failure on the on-failure queue.
  2. One item is refused for a TEMPORARY reason (429 too many requests, 5xx): reported in batchItemFailures. Only those records are retried.
  3. One item is refused for a PERMANENT reason (4xx: the document does not fit the mapping): logged as index_rejected and NOT retried. Retrying cannot
     fix it, and it must not hold up the records behind it. It is a loud log line, and the batch reindex would hit the same wall: that is the signal.

THE CLOCK. Nothing here reads the wall clock. A document is a pure function of its table item (see mail_doc.py), so replaying the stream, or
rebuilding from a table scan, gives the same index.
"""
import json
import logging
import os

from boto3.dynamodb.types import TypeDeserializer

from mail_doc import BadItem, doc_id, is_mail_item, mail_to_doc
from search_client import SearchClient

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

INDEX = os.getenv("OPENSEARCH_INDEX", "week8-mail")
_deserializer = TypeDeserializer()
_client = None


def get_client():
    """One client per Lambda container (so the index is checked once per container, not once per batch)."""
    global _client
    if _client is None:
        _client = SearchClient(os.environ["OPENSEARCH_URL"], INDEX)
    return _client


def lambda_handler(event, context):
    actions, sequence_numbers, ignored, rejected = [], [], 0, 0
    for record in event.get("Records", []):
        try:
            action = _action_for(record)
        except BadItem as exc:
            rejected += 1
            logger.error("index_rejected reason=%s sequence=%s", exc, record["dynamodb"].get("SequenceNumber"),
                         extra={"reason": str(exc), "sequence": record["dynamodb"].get("SequenceNumber")})
            continue
        if action is None:
            ignored += 1
            continue
        actions.append(action)
        sequence_numbers.append(record["dynamodb"]["SequenceNumber"])

    retry, indexed, deleted = [], 0, 0
    if actions:
        client = get_client()
        client.ensure_index()
        for (op, key, _), sequence, (status, error) in zip(actions, sequence_numbers, client.bulk(actions)):
            if status in (200, 201) or (op == "delete" and status == 404):       # a delete of a document that is not there is also a success
                if op == "index":
                    indexed += 1
                else:
                    deleted += 1
            elif status == 429 or status >= 500:
                retry.append(sequence)
                logger.warning("index_retry status=%s error=%s id=%s", status, error, key, extra={"status": status, "error": error, "id": key})
            else:
                rejected += 1
                logger.error("index_rejected status=%s error=%s id=%s", status, error, key, extra={"status": status, "error": error, "id": key})

    logger.info("indexer_batch records=%d indexed=%d deleted=%d ignored=%d rejected=%d retry=%d",
                len(event.get("Records", [])), indexed, deleted, ignored, rejected, len(retry),
                extra={"records": len(event.get("Records", [])), "indexed": indexed, "deleted": deleted, "ignored": ignored, "rejected": rejected, "retry": len(retry)})
    return {"batchItemFailures": [{"itemIdentifier": s} for s in retry]}


def _action_for(record):
    """(op, document id, document or None) for one stream record, or None when the record is not about a mail item."""
    change = record["dynamodb"]
    keys = {name: _deserializer.deserialize(value) for name, value in change.get("Keys", {}).items()}
    if not is_mail_item(keys):
        return None
    name = record.get("eventName")
    if name in ("INSERT", "MODIFY"):
        item = {attr: _deserializer.deserialize(value) for attr, value in change.get("NewImage", {}).items()}
        document = mail_to_doc(item)                    # raises BadItem when a required field is missing, the key included
        return ("index", doc_id(item), document)
    if name == "REMOVE":
        return ("delete", doc_id(keys), None)
    return None
