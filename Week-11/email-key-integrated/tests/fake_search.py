"""A fake OpenSearch domain, for the tests. It behaves like an IAM-only domain: a request that is not SIGNED is refused with 403.

It understands exactly what the mail server sends and nothing else: create an index (with a strict mapping), the bulk API (index and delete
actions), count, refresh, and a bool search (term and range filters, a match on a text field with operator and/or, sort on _score and fields, size, _source excludes). A text field is split into lowercase words, as
OpenSearch's standard analyzer does for plain words; there is no stemming. It proves our code works; it proves nothing about the real domain.

Knobs for the tests:
  fake.fail_next      answer the next N requests with 503 (the whole request fails)
  fake.item_failures  {document id: (status, error type)}: that document fails inside every bulk request, as long as the entry is there
  fake.searches       the bodies of the searches received, in order
  fake.scoring        "count" (the default: a hit scores the number of query words it holds) or "bm25" (textbook BM25 with Lucene's idf, k1 1.2, b 0.75, over the
                      whole index: enough for the ORDER of results; real scores drift a little because Lucene stores field lengths in one byte)
  fake.lenient        True: the mapping is not strict (an unknown field is accepted): a deviation, to see that a test notices it
  fake.stemming       True: the analyzer strips a trailing "s" (plural -> singular): a deviation from whole-word matching
  fake.refuse_delete  True: DELETE of an index answers 403 and deletes nothing: a node that will not let the script clean up
  fake.ack_only       True: DELETE of an index answers 200 (acknowledged) but deletes nothing: a node that says done and is not
"""
import json
import math
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def words(text):
    return re.findall(r"[a-z0-9]+", str(text).lower())


class FakeSearch:
    def __init__(self):
        self.indices, self.requests, self.fail_next, self.item_failures, self.searches, self.lock = {}, [], 0, {}, [], threading.Lock()
        self.scoring, self.lenient, self.stemming, self.refuse_delete, self.ack_only = "count", False, False, False, False

    def handle(self, method, path, query, headers, body, raw=b""):
        auth = headers.get("authorization", "")
        signed = auth.startswith("AWS4-HMAC-SHA256") and "/es/aws4_request" in auth and "x-amz-date" in headers and "x-amz-security-token" in headers
        with self.lock:
            self.requests.append({"method": method, "path": path, "signed": signed, "content_type": headers.get("content-type"),
                                  "region": auth.split("Credential=")[1].split("/")[2] if "Credential=" in auth else None})
            if not signed:
                return 403, {"message": "User: anonymous is not authorized to perform: es:ESHttp" + method.title()}
            if self.fail_next > 0:
                self.fail_next -= 1
                return 503, {"error": "unavailable"}
            parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/") if p]
            if parts == [] and method == "GET":
                return 200, {"name": "fake-node", "cluster_name": "fake", "version": {"distribution": "opensearch", "number": "0.0.0-fake", "lucene_version": "0.0.0"}, "tagline": "The OpenSearch Project: https://opensearch.org/"}
            if len(parts) == 2 and parts[1] in ("_mapping", "_settings") and method == "GET":
                index = self.indices.get(parts[0])
                if index is None:
                    return 404, {"error": {"type": "index_not_found_exception", "reason": f"no such index [{parts[0]}]"}, "status": 404}
                if parts[1] == "_mapping":
                    return 200, {parts[0]: {"mappings": index["mapping"]["mappings"]}}
                return 200, {parts[0]: {"settings": {"index": {k: str(v) for k, v in index["mapping"]["settings"]["index"].items()}}}}
            if len(parts) == 1 and method == "GET":
                index = self.indices.get(parts[0])
                return (200, {parts[0]: {"mappings": index["mapping"]["mappings"]}}) if index else (404, {"error": {"type": "index_not_found_exception", "reason": f"no such index [{parts[0]}]"}, "status": 404})
            if len(parts) == 3 and parts[:2] == ["_cluster", "health"] and method == "GET":
                return (200, {"status": "green", "number_of_nodes": 1}) if parts[2] in self.indices else (404, {"error": {"type": "index_not_found_exception"}, "status": 404})
            if len(parts) == 2 and parts[1] == "_analyze" and method == "POST":
                if parts[0] not in self.indices:
                    return 404, {"error": {"type": "index_not_found_exception"}, "status": 404}
                return 200, {"tokens": [{"token": t, "position": n} for n, t in enumerate(self.analyze((body or {}).get("text", "")))]}
            if len(parts) == 1 and method == "DELETE":
                if self.refuse_delete:
                    return 403, {"error": {"type": "security_exception", "reason": "no permissions for [indices:admin/delete]"}, "status": 403}
                if self.ack_only and parts[0] in self.indices:
                    return 200, {"acknowledged": True}
                if self.indices.pop(parts[0], None) is None:
                    return 404, {"error": {"type": "index_not_found_exception"}, "status": 404}
                return 200, {"acknowledged": True}
            if parts == ["_bulk"] and method == "POST":
                return self.bulk(raw.decode())
            if len(parts) == 1 and method == "PUT":
                if parts[0] in self.indices:
                    return 400, {"error": {"type": "resource_already_exists_exception", "reason": f"index [{parts[0]}] already exists"}, "status": 400}
                self.indices[parts[0]] = {"mapping": body, "docs": {}}
                return 200, {"acknowledged": True, "index": parts[0]}
            if len(parts) == 2 and parts[1] == "_refresh" and method == "POST":
                return (200, {"_shards": {"failed": 0}}) if parts[0] in self.indices else (404, {"error": {"type": "index_not_found_exception"}, "status": 404})
            if len(parts) == 2 and parts[1] == "_count":
                index = self.indices.get(parts[0])
                return (200, {"count": len(index["docs"])}) if index else (404, {"error": {"type": "index_not_found_exception"}, "status": 404})
            if len(parts) == 2 and parts[1] == "_search" and method in ("POST", "GET"):
                index = self.indices.get(parts[0])
                if index is None:
                    return 404, {"error": {"type": "index_not_found_exception"}, "status": 404}
                return self.search(index, body or {})
            return 400, {"error": {"type": "parsing_exception", "reason": f"the fake does not know {method} {path}"}, "status": 400}

    def bulk(self, text):
        lines = [line for line in text.split("\n") if line.strip()]
        items, i = [], 0
        while i < len(lines):
            op, meta = next(iter(json.loads(lines[i]).items()))
            i += 1
            doc = None
            if op == "index":
                doc, i = json.loads(lines[i]), i + 1
            doc_id, index = meta["_id"], self.indices.get(meta["_index"])
            if index is None:
                items.append({op: {"_id": doc_id, "status": 404, "error": {"type": "index_not_found_exception"}}})
            elif doc_id in self.item_failures:
                status, error_type = self.item_failures[doc_id]
                items.append({op: {"_id": doc_id, "status": status, "error": {"type": error_type, "reason": "injected by the test"}}})
            elif op == "index":
                mappings = index["mapping"]["mappings"]
                unknown = [name for name in doc if name not in mappings["properties"]] if (mappings.get("dynamic") == "strict" and not self.lenient) else []
                if unknown:
                    items.append({op: {"_id": doc_id, "status": 400, "error": {"type": "strict_dynamic_mapping_exception", "reason": f"unmapped {unknown}"}}})
                else:
                    created = doc_id not in index["docs"]
                    index["docs"][doc_id] = doc
                    items.append({op: {"_id": doc_id, "status": 201 if created else 200, "result": "created" if created else "updated"}})
            elif op == "delete":
                existed = index["docs"].pop(doc_id, None) is not None
                items.append({op: {"_id": doc_id, "status": 200 if existed else 404, "result": "deleted" if existed else "not_found"}})
        errors = False
        for item in items:
            op, result = next(iter(item.items()))
            if result["status"] >= 400 and not (op == "delete" and result["status"] == 404):      # a delete of a missing document is not an error
                errors = True
        return 200, {"took": 1, "errors": errors, "items": items}

    def analyze(self, text):
        """The standard analyzer, roughly: lowercase words; a hyphen or colon splits, an underscore or an apostrophe inside a word does not."""
        tokens = re.findall(r"[a-z0-9]+(?:[_'][a-z0-9]+)*", str(text).lower())
        return [t[:-1] if self.stemming and t.endswith("s") and len(t) > 3 else t for t in tokens]

    def bm25(self, index, field, query_terms, doc):
        """Textbook BM25 with Lucene's idf, over every document of the index that has the field."""
        lengths = {i: len(self.analyze(d.get(field, ""))) for i, d in index["docs"].items() if self.analyze(d.get(field, ""))}
        n_docs, avgdl = len(lengths), sum(lengths.values()) / max(len(lengths), 1)
        tokens = self.analyze(doc.get(field, ""))
        score = 0.0
        for term in set(query_terms):
            holding = sum(1 for i in lengths if term in self.analyze(index["docs"][i].get(field, "")))
            if not holding:
                continue
            idf = math.log(1 + (n_docs - holding + 0.5) / (holding + 0.5))
            tf = tokens.count(term)
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(tokens) / avgdl))
        return score

    def search(self, index, body):
        if int(body.get("size", 10)) > 10000:
            return 400, {"error": {"type": "illegal_argument_exception", "reason": "Result window is too large, from + size must be less than or equal to: [10000]"}, "status": 400}
        query = body.get("query") or {}
        bool_query = query.get("bool") if "bool" in query else ({"must": [{"match_all": {}}]} if "match_all" in query else None)
        if bool_query is None:
            return 400, {"error": {"type": "parsing_exception", "reason": "the fake only knows bool queries"}, "status": 400}
        self.searches.append(body)
        rows = list(index["docs"].items())
        for f in bool_query.get("filter", []):
            if "term" in f:
                field, value = next(iter(f["term"].items()))
                rows = [(i, d) for i, d in rows if d.get(field) == value]               # an exact match on a keyword field
            elif "range" in f:
                field, spec = next(iter(f["range"].items()))
                rows = [(i, d) for i, d in rows if self._inside(str(d.get(field, "")), spec)]
            else:
                return 400, {"error": {"type": "parsing_exception", "reason": "the fake knows term and range filters only"}, "status": 400}
        scored = [(i, d, 0.0) for i, d in rows]
        for must in bool_query.get("must", []):
            if "match_all" in must:
                scored = [(i, d, s + 1.0) for i, d, s in scored]
                continue
            field, spec = next(iter(must["match"].items()))
            text, operator = (spec["query"], spec.get("operator", "or")) if isinstance(spec, dict) else (spec, "or")
            query_words = set(self.analyze(text))
            kept = []
            for i, d, s in scored:
                hit = query_words & set(self.analyze(d.get(field, "")))
                if hit and (operator == "or" or hit == query_words):                     # "and": every word must be there
                    kept.append((i, d, s + (self.bm25(index, field, query_words, d) if self.scoring == "bm25" else float(len(hit)))))
            scored = kept
        for entry in reversed(body.get("sort") or [("_score", "desc"), ("sk", "asc")]):    # successive stable sorts: the last key first
            field, spec = next(iter(entry.items())) if isinstance(entry, dict) else entry
            order = spec.get("order") if isinstance(spec, dict) else spec
            scored.sort(key=(lambda r: r[2]) if field == "_score" else (lambda r, f=field: str(r[1].get(f, ""))), reverse=(order == "desc"))
        excludes = set(((body.get("_source") or {}).get("excludes")) or [])
        total, size = len(scored), int(body.get("size", 10))
        return 200, {"took": 1, "timed_out": False, "hits": {"total": {"value": total, "relation": "eq"}, "max_score": scored[0][2] if scored else None,
                                                             "hits": [{"_index": "x", "_id": i, "_score": s, "_source": {k: v for k, v in d.items() if k not in excludes}}
                                                                      for i, d, s in scored[:size]]}}

    @staticmethod
    def _inside(value, spec):
        """A range on a keyword field: lexicographic, like OpenSearch (and like a DynamoDB key condition)."""
        return all((("gte" not in spec or value >= spec["gte"]), ("lte" not in spec or value <= spec["lte"]),
                    ("gt" not in spec or value > spec["gt"]), ("lt" not in spec or value < spec["lt"])))


def make_fake_server(port=0):
    """Start the fake domain on 127.0.0.1. Returns (server, fake): fake.requests, fake.indices, fake.fail_next and fake.item_failures are there to look at and to poke."""
    fake = FakeSearch()

    class Handler(BaseHTTPRequestHandler):
        def _go(self, method):
            url = urllib.parse.urlparse(self.path)
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                body = json.loads(raw) if raw else None
            except ValueError:
                body = None
            status, answer = fake.handle(method, url.path, url.query, {k.lower(): v for k, v in self.headers.items()}, body, raw)
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = lambda self: self._go("GET")
        do_POST = lambda self: self._go("POST")
        do_PUT = lambda self: self._go("PUT")
        do_DELETE = lambda self: self._go("DELETE")

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        request_queue_size = 64

    server = Server(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, fake
