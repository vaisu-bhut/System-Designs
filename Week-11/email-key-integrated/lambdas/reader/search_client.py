"""A very small OpenSearch client for the Lambdas: every request is SIGNED (SigV4, service "es") with botocore, and sent with urllib.

The domain is IAM-only: an unsigned request is refused with 403. botocore is already in the Lambda runtime, so nothing is packaged.
Each Lambda is packaged alone, so this file is COPIED into every Lambda that talks to the domain (the indexer and the reader); a test
checks that the copies are byte for byte identical.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

# One shard and no replicas: the domain is one node, and a replica could never be assigned (the index would stay yellow).
# "dynamic": "strict" makes a document with a field nobody declared FAIL loudly (a 400), so the transform and the mapping cannot drift apart silently.
# subject and body are TEXT: split into lowercase words (the standard analyzer), so a search matches WHOLE WORDS, not parts of words.
MAPPING = {
    "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0}},
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "mailbox": {"type": "keyword"}, "sk": {"type": "keyword"}, "message_id": {"type": "keyword"}, "from": {"type": "keyword"},
            "subject": {"type": "text"}, "body": {"type": "text"}, "body_chars": {"type": "integer"},
            "event_time": {"type": "keyword"}, "received_at": {"type": "keyword"}, "window_start": {"type": "keyword"},
            "folder": {"type": "keyword"}, "folders": {"type": "keyword"}, "lateness_seconds": {"type": "double"},
        },
    },
}


class SearchError(Exception):
    pass


class SearchClient:
    def __init__(self, endpoint, index, region=None, timeout=15):
        self.endpoint, self.index, self.timeout = endpoint.rstrip("/"), index, timeout
        # A signature names the region of the DOMAIN, which need not be the region the Lambda runs in: OPENSEARCH_REGION says which.
        self.region = region or os.environ.get("OPENSEARCH_REGION") or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
        self._ready, self._session = False, None

    def _path(self, tail=""):
        return "/" + urllib.parse.quote(self.index, safe="") + tail

    def request(self, method, path, body=None, ndjson=None):
        """One signed request. body is a dict sent as JSON; ndjson is a string of newline-delimited JSON (for _bulk). Returns (status, answer)."""
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.session import Session
        url = self.endpoint + path
        if ndjson is not None:
            data, content_type = ndjson.encode(), "application/x-ndjson"
        elif body is not None:
            data, content_type = json.dumps(body).encode(), "application/json"
        else:
            data, content_type = None, None
        signed = AWSRequest(method=method, url=url, data=data, headers={"Content-Type": content_type} if content_type else {})
        self._session = self._session or Session()
        credentials = self._session.get_credentials()
        if credentials is None:
            raise SearchError("no AWS credentials to sign the request with")
        SigV4Auth(credentials.get_frozen_credentials(), "es", self.region).add_auth(signed)
        request = urllib.request.Request(url, data=data, method=method, headers=dict(signed.headers.items()))
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, OSError) as e:
            raise SearchError(f"cannot reach the search engine: {e}") from e
        try:
            return status, (json.loads(raw) if raw else {})
        except ValueError:
            return status, {"raw": raw[:200].decode(errors="replace")}

    def ensure_index(self):
        """Create the index if it is not there. Safe to call every time: the answer is remembered for the life of the Lambda container."""
        if self._ready:
            return
        status, body = self.request("PUT", self._path(), MAPPING)
        if status not in (200, 201) and not (status == 400 and "resource_already_exists_exception" in json.dumps(body)):
            raise SearchError(f"cannot create the index: {status} {json.dumps(body)[:200]}")
        self._ready = True

    def bulk(self, actions):
        """Send many writes in one request. actions is a list of (op, doc_id, doc): op is "index" (create or replace) or "delete" (doc is None).
        Returns a list of (status, error_type) in the SAME order, one per action: a bulk request answers 200 even when some items fail, so every
        item must be looked at. Raises SearchError when the request itself fails (the domain unreachable, refused, or overloaded as a whole)."""
        lines = []
        for op, doc_id, doc in actions:
            lines.append(json.dumps({op: {"_index": self.index, "_id": doc_id}}))
            if op == "index":
                lines.append(json.dumps(doc))
        status, answer = self.request("POST", "/_bulk", ndjson="\n".join(lines) + "\n")
        if status != 200:
            raise SearchError(f"the bulk request failed: {status} {json.dumps(answer)[:200]}")
        items = answer.get("items", [])
        if len(items) != len(actions):
            raise SearchError(f"the bulk answer has {len(items)} items for {len(actions)} actions")
        results = []
        for item in items:
            result = next(iter(item.values()))
            error = result.get("error")
            results.append((int(result.get("status", 0)), error.get("type") if isinstance(error, dict) else error))
        return results

    def refresh(self):
        status, answer = self.request("POST", self._path("/_refresh"))
        if status != 200:
            raise SearchError(f"the refresh failed: {status} {json.dumps(answer)[:200]}")

    def count(self):
        """The number of documents in the index, or None when the index does not exist yet."""
        status, answer = self.request("GET", self._path("/_count"))
        if status == 404:
            return None
        if status != 200:
            raise SearchError(f"the count failed: {status} {json.dumps(answer)[:200]}")
        return answer["count"]

    def search(self, body):
        status, answer = self.request("POST", self._path("/_search"), body)
        if status != 200:
            raise SearchError(f"the search failed: {status} {json.dumps(answer)[:200]}")
        return answer
