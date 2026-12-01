"""A fake OpenSearch domain, for tests and for the offline stand-in. It behaves like an IAM-only domain: a request that is not SIGNED is refused with 403.

It understands exactly what the mail server sends and nothing else: create an index, put a document, search with a bool query (a term filter
and either a match on a text field or match_all), sort by one field, size, track_total_hits. A text field is split into lowercase words, as
OpenSearch's standard analyzer does for plain words; there is no stemming. It proves our code works; it proves nothing about the real domain.
"""
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def words(text):
    return re.findall(r"[a-z0-9]+", str(text).lower())


class FakeSearch:
    def __init__(self):
        self.indices, self.requests, self.fail_next, self.lock = {}, [], 0, threading.Lock()      # fail_next: answer the next N requests with 503

    def handle(self, method, path, query, headers, body):
        auth = headers.get("authorization", "")
        signed = auth.startswith("AWS4-HMAC-SHA256") and "/es/aws4_request" in auth and "x-amz-date" in headers and "x-amz-security-token" in headers
        with self.lock:
            self.requests.append({"method": method, "path": path, "signed": signed, "scope": auth.split("Credential=")[1].split(",")[0] if "Credential=" in auth else None})
            if not signed:
                return 403, {"message": "User: anonymous is not authorized to perform: es:ESHttp" + method.title()}
            if self.fail_next > 0:
                self.fail_next -= 1
                return 503, {"error": "unavailable"}
            parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/") if p]
            if len(parts) == 1 and method == "PUT":
                if parts[0] in self.indices:
                    return 400, {"error": {"type": "resource_already_exists_exception", "reason": f"index [{parts[0]}] already exists"}, "status": 400}
                self.indices[parts[0]] = {"mapping": body, "docs": {}}
                return 200, {"acknowledged": True, "index": parts[0]}
            if len(parts) == 3 and parts[1] == "_doc" and method in ("PUT", "POST"):
                index = self.indices.get(parts[0])
                if index is None:
                    return 404, {"error": {"type": "index_not_found_exception"}, "status": 404}
                created = parts[2] not in index["docs"]
                index["docs"][parts[2]] = dict(body)
                return (201 if created else 200), {"_id": parts[2], "result": "created" if created else "updated"}
            if len(parts) == 2 and parts[1] == "_count":
                index = self.indices.get(parts[0])
                return (200, {"count": len(index["docs"])}) if index else (404, {"error": {"type": "index_not_found_exception"}, "status": 404})
            if len(parts) == 2 and parts[1] == "_search" and method in ("POST", "GET"):
                index = self.indices.get(parts[0])
                if index is None:
                    return 404, {"error": {"type": "index_not_found_exception"}, "status": 404}
                return self.search(index, body or {})
            return 400, {"error": {"type": "parsing_exception", "reason": f"the fake does not know {method} {path}"}, "status": 400}

    def search(self, index, body):
        bool_query = (body.get("query") or {}).get("bool")
        if bool_query is None:
            return 400, {"error": {"type": "parsing_exception", "reason": "the fake only knows bool queries"}, "status": 400}
        rows = list(index["docs"].items())
        for f in bool_query.get("filter", []):
            field, value = next(iter(f["term"].items()))
            rows = [(i, d) for i, d in rows if d.get(field) == value]               # an exact match on a keyword field
        scored = []
        for must in bool_query.get("must", []):
            if "match_all" in must:
                scored = [(i, d, 1.0) for i, d in rows]
            else:
                field, text = next(iter(must["match"].items()))
                query_words = set(words(text))
                scored = [(i, d, float(len(query_words & set(words(d.get(field, ""))))) ) for i, d in rows]
                scored = [row for row in scored if row[2] > 0]                       # OR semantics: any word matches
        scored = scored or ([(i, d, 1.0) for i, d in rows] if not bool_query.get("must") else [])
        sort = body.get("sort")
        if sort:
            field, spec = next(iter(sort[0].items()))
            scored.sort(key=lambda r: str(r[1].get(field, "")), reverse=spec.get("order") == "desc")
        else:
            scored.sort(key=lambda r: (-r[2], str(r[1].get("received_at", ""))))
        total, size = len(scored), int(body.get("size", 10))
        return 200, {"took": 1, "timed_out": False, "hits": {"total": {"value": total, "relation": "eq"}, "max_score": scored[0][2] if scored else None,
                                                             "hits": [{"_index": "x", "_id": i, "_score": s, "_source": d} for i, d, s in scored[:size]]}}


def make_fake_server(port=0):
    """Start the fake domain on 127.0.0.1. Returns (server, fake): fake.requests, fake.indices and fake.fail_next are there to look at and to poke."""
    fake = FakeSearch()

    class Handler(BaseHTTPRequestHandler):
        def _go(self, method):
            url = urllib.parse.urlparse(self.path)
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                body = json.loads(raw) if raw else None
            except ValueError:
                body = None
            status, answer = fake.handle(method, url.path, url.query, {k.lower(): v for k, v in self.headers.items()}, body)
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = lambda self: self._go("GET")
        do_POST = lambda self: self._go("POST")
        do_PUT = lambda self: self._go("PUT")

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        request_queue_size = 64

    server = Server(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, fake
