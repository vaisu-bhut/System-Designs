"""
os_client: a tiny OpenSearch client using only the Python standard library.

It is deliberately small so students can read all of it. It speaks plain HTTP/JSON to the cluster named by the environment:

    OPENSEARCH_URL        default http://localhost:9200        (the Docker container from the README; for AWS, the DomainUrl output of the stack)
    OPENSEARCH_USER, OPENSEARCH_PASSWORD     optional HTTP basic auth (a cluster with the security plugin on)
    OPENSEARCH_INSECURE=1                    accept a self-signed certificate (the demo certificates of a secured container)
    OPENSEARCH_AUTH       sigv4 | basic | none   (default: decided from the address, see below)
    OPENSEARCH_AWS_REGION                    the region used for signing (default: AWS_REGION, AWS_DEFAULT_REGION, or read from the address)

HOW IT DECIDES TO AUTHENTICATE (when OPENSEARCH_AUTH is not set):
    a user name is given                 -> HTTP basic auth
    the host ends in .amazonaws.com      -> SigV4: every request is SIGNED with your AWS credentials (service name "es")
    anything else (localhost)            -> no authentication
Signing uses botocore (pip install boto3), AWS's own implementation, and finds credentials the way the AWS CLI does (environment, profile, SSO).
It is imported only when signing is needed, so the local Docker use still needs nothing but the standard library.
"""
import base64
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request


class OpenSearchUnavailable(Exception):
    """The cluster could not be reached at all (nothing is listening, wrong URL, timeout)."""


class OpenSearchAuthError(Exception):
    """Signing was needed but could not be done: botocore is missing, or there are no AWS credentials."""


class OpenSearchError(Exception):
    """The cluster answered with an HTTP error (status 400 and up)."""

    def __init__(self, status, body, method="", path=""):
        super().__init__(f"{method} {path} -> HTTP {status}: {json.dumps(body)[:600] if not isinstance(body, str) else body[:600]}")
        self.status, self.body = status, body


class BulkResult:
    """What a _bulk call answered. THE LESSON: the HTTP status says the request arrived; only `errors` and the items say what happened to each document."""

    def __init__(self, status, response):
        self.status = status
        self.response = response if isinstance(response, dict) else {}
        self.errors = bool(self.response.get("errors"))
        self.took = self.response.get("took")
        self.items = self.response.get("items", [])
        self.failures = []
        for item in self.items:
            for action, detail in item.items():
                if isinstance(detail, dict) and "error" in detail:
                    err = detail["error"]
                    self.failures.append({"action": action, "id": detail.get("_id"), "status": detail.get("status"),
                                          "type": err.get("type") if isinstance(err, dict) else str(err),
                                          "reason": err.get("reason") if isinstance(err, dict) else ""})

    @property
    def succeeded(self):
        return len(self.items) - len(self.failures)

    @property
    def first_failure(self):
        return self.failures[0] if self.failures else None


class OpenSearch:
    def __init__(self, url=None, user=None, password=None, insecure=None, timeout=300, auth=None):
        self.url = (url or os.environ.get("OPENSEARCH_URL", "http://localhost:9200")).rstrip("/")
        user = user or os.environ.get("OPENSEARCH_USER")
        password = password or os.environ.get("OPENSEARCH_PASSWORD")
        mode = (auth or os.environ.get("OPENSEARCH_AUTH") or "").lower()
        host = urllib.parse.urlparse(self.url).hostname or ""
        if not mode:
            mode = "basic" if user else ("sigv4" if host.endswith(".amazonaws.com") else "none")
        if mode not in ("sigv4", "basic", "none"):
            raise ValueError(f"OPENSEARCH_AUTH must be sigv4, basic or none, not {mode!r}")
        self.signing = mode == "sigv4"
        self.region = None
        self._credentials_cache = None
        if self.signing:
            from_host = re.search(r"\.([a-z0-9-]+)\.es\.amazonaws\.com$", host)
            self.region = (os.environ.get("OPENSEARCH_AWS_REGION") or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
                           or (from_host.group(1) if from_host else None))
            if not self.region:
                raise OpenSearchAuthError("cannot tell the AWS region from the address; set OPENSEARCH_AWS_REGION (for example us-east-1)")
        self.auth = ("Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()) if mode == "basic" else None
        insecure = os.environ.get("OPENSEARCH_INSECURE") == "1" if insecure is None else insecure
        self.context = None
        if self.url.startswith("https") and insecure:
            self.context = ssl.create_default_context()
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE
        self.timeout = timeout

    def describe_auth(self):
        if self.signing:
            return f"SigV4: every request is signed with your AWS credentials (service es, region {self.region})"
        return "HTTP basic auth" if self.auth else "none (no authentication)"

    def _credentials(self):
        if self._credentials_cache is None:
            try:
                import botocore.session
            except ImportError as err:
                raise OpenSearchAuthError("signing requests for an AWS endpoint needs botocore: pip install boto3") from err
            found = botocore.session.Session().get_credentials()
            if found is None:
                raise OpenSearchAuthError("no AWS credentials found: run aws configure, set AWS_PROFILE, or log in with aws sso login")
            self._credentials_cache = found
        return self._credentials_cache.get_frozen_credentials()      # asked again for every request, so refreshed credentials are picked up

    def _sign(self, method, url, data, headers):
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        request = AWSRequest(method=method, url=url, data=data, headers=dict(headers))
        SigV4Auth(self._credentials(), "es", self.region).add_auth(request)
        return dict(request.headers.items())

    def request(self, method, path, body=None, params=None, raw=None, content_type="application/json", check=True):
        """Returns (status, parsed_body). With check=False an HTTP error is returned, not raised: useful when the error IS the demonstration."""
        url = self.url + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        headers = {"Content-Type": content_type, "Accept": "application/json"}
        if self.auth:
            headers["Authorization"] = self.auth
        if self.signing:
            headers = self._sign(method, url, data, headers)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.context) as response:
                status, text = response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            status, text = err.code, err.read().decode("utf-8", "replace")
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as err:
            raise OpenSearchUnavailable(f"cannot reach OpenSearch at {self.url} ({err}). Is the Docker container running? See the README.") from err
        parsed = json.loads(text) if text[:1] in ("{", "[") else text
        if check and status >= 400:
            raise OpenSearchError(status, parsed, method, path)
        return status, parsed

    # --- thin conveniences -------------------------------------------------------------------------------------------
    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def put(self, path, body=None, **kw):
        return self.request("PUT", path, body, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def info(self):
        return self.get("/")[1]

    def recreate_index(self, index, body=None):
        self.delete(f"/{index}", check=False)                # a missing index is fine: that is why check=False
        return self.put(f"/{index}", body or {})[1]

    def refresh(self, index):
        return self.post(f"/{index}/_refresh")[1]

    def count(self, index):
        return self.get(f"/{index}/_count")[1]["count"]

    def search(self, index, body=None, check=True, **params):
        return self.request("POST", f"/{index}/_search", body or {}, params=params or None, check=check)

    def bulk(self, actions, refresh=False):
        """actions: a list of (metadata, source) pairs, for example ({"index": {"_index": "emails", "_id": "m1"}}, {"subject": "..."}).
        The body is NDJSON: one JSON object per line, and the LAST line must end with a newline."""
        lines = []
        for meta, source in actions:
            lines.append(json.dumps(meta))
            if source is not None:
                lines.append(json.dumps(source))
        raw = ("\n".join(lines) + "\n").encode("utf-8")
        status, response = self.request("POST", "/_bulk", raw=raw, content_type="application/x-ndjson",
                                        params={"refresh": "true"} if refresh else None)
        return BulkResult(status, response)

    def index_docs(self, index, docs, id_key=None, batch=500, refresh=True):
        """Bulk-index dicts. Returns the list of BulkResult, one per batch."""
        results = []
        for start in range(0, len(docs), batch):
            chunk = docs[start:start + batch]
            actions = [({"index": {"_index": index, **({"_id": str(d[id_key])} if id_key else {})}}, d) for d in chunk]
            results.append(self.bulk(actions))
        if refresh:
            self.refresh(index)
        return results
