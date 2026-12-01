"""A very small OpenSearch client for the Lambda: every request is SIGNED (SigV4, service "es") with botocore, and sent with urllib.

The domain is IAM-only: an unsigned request is refused with 403. botocore is already in the Lambda runtime, so nothing is packaged.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

# One shard and no replicas: the domain is one node, and a replica could never be assigned (the index would stay yellow).
MAPPING = {
    "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0}},
    "mappings": {"properties": {"mailbox": {"type": "keyword"}, "subject": {"type": "text"}, "body": {"type": "text"},
                                "received_at": {"type": "date"}, "sent_by": {"type": "keyword"}}},
}


class SearchError(Exception):
    pass


class SearchClient:
    def __init__(self, endpoint, index, region=None, timeout=8):
        self.endpoint, self.index, self.timeout = endpoint.rstrip("/"), index, timeout
        self.region = region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
        self._ready, self._session = False, None

    def request(self, method, path, body=None):
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.session import Session
        url = self.endpoint + path
        data = json.dumps(body).encode() if body is not None else None
        signed = AWSRequest(method=method, url=url, data=data, headers={"Content-Type": "application/json"} if data is not None else {})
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
        status, body = self.request("PUT", "/" + urllib.parse.quote(self.index, safe=""), MAPPING)
        if status not in (200, 201) and not (status == 400 and "resource_already_exists_exception" in json.dumps(body)):
            raise SearchError(f"cannot create the index: {status} {json.dumps(body)[:200]}")
        self._ready = True

    def index_doc(self, doc_id, doc):
        status, body = self.request("PUT", f"/{urllib.parse.quote(self.index, safe='')}/_doc/{urllib.parse.quote(doc_id, safe='')}", doc)
        if status not in (200, 201):
            raise SearchError(f"cannot index the message: {status} {json.dumps(body)[:200]}")

    def search(self, body):
        status, answer = self.request("POST", f"/{urllib.parse.quote(self.index, safe='')}/_search", body)
        if status != 200:
            raise SearchError(f"the search failed: {status} {json.dumps(answer)[:200]}")
        return answer
