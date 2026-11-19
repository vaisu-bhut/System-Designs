"""
fake_opensearch: a STAND-IN server that speaks a small part of the OpenSearch REST API, in memory.

WHAT IT IS FOR: running the scripts end to end here, to catch coding mistakes (wrong paths, wrong JSON, wrong NDJSON, a crash on an unexpected
response shape). It implements MY UNDERSTANDING of the API, taken from the documentation.
WHAT IT PROVES: nothing about OpenSearch. It is not OpenSearch, scores come from the teaching engine, and the heavy query only SLEEPS. If the real
cluster disagrees with it, the real cluster is right. That is what tests/it_opensearch.py against Docker is for.
"""
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lib.mini_search import MiniIndex, analyze   # noqa: E402

HEAVY_RATE = float(os.environ.get("FAKE_HEAVY_RATE", "2e7"))     # loop steps per second the pretend heavy query manages


def flatten_paths(source, prefix=""):
    """Dotted field paths a source document would add: an object counts as a field, and so does each leaf."""
    paths = []
    for key, value in source.items():
        path = prefix + key
        paths.append(path)
        if isinstance(value, dict):
            paths.extend(flatten_paths(value, path + "."))
    return paths


class Index:
    def __init__(self, body):
        settings = (body or {}).get("settings", {})
        idx = settings.get("index", settings)
        self.refresh_interval = str(idx.get("refresh_interval", "1s"))
        limit = idx.get("mapping", {}).get("total_fields", {}).get("limit") if isinstance(idx.get("mapping"), dict) else None
        self.limit = int(limit or idx.get("mapping.total_fields.limit", 1000))
        mappings = (body or {}).get("mappings", {})
        self.dynamic = str(mappings.get("dynamic", "true"))
        self.declared = dict(mappings.get("properties", {}))
        self.dynamic_paths = set()
        self.docs, self.visible, self.deleted = {}, {}, 0
        self.warmed = False                  # the first heavy query on an index can cost extra (FAKE_COLD_MS), as it did on the AWS domain

    def field_count(self):
        return len(self.declared) + len(self.dynamic_paths)

    def check_and_map(self, source):
        """Returns an error dict or None. Mutates the mapping when the document is accepted."""
        new = []
        for key, value in source.items():
            if key in self.declared:
                if isinstance(value, dict) and self.declared[key].get("type") not in ("flat_object", "object"):
                    pass
                continue
            if self.dynamic == "strict":
                return {"type": "strict_dynamic_mapping_exception",
                        "reason": f"mapping set to strict, dynamic introduction of [{key}] within [_doc] is not allowed"}
            new.extend(p for p in flatten_paths({key: value}) if p not in self.dynamic_paths)
        if self.field_count() + len(new) > self.limit:
            return {"type": "illegal_argument_exception", "reason": f"Limit of total fields [{self.limit}] has been exceeded"}
        self.dynamic_paths.update(new)
        return None

    def put(self, doc_id, source):
        err = self.check_and_map(source)
        if err:
            return None, err
        existed = doc_id in self.docs
        if existed and doc_id in self.visible:
            self.deleted += 1
        self.docs[doc_id] = source
        if self.refresh_interval != "-1":
            self.visible = dict(self.docs)
        return ("updated" if existed else "created"), None

    def refresh(self):
        self.visible = dict(self.docs)

    def mapping(self):
        props = json.loads(json.dumps(self.declared))
        for path in sorted(self.dynamic_paths):
            node, parts = props, path.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {}).setdefault("properties", {})
            node.setdefault(parts[-1], {"type": "long"})
        return {"properties": props}


class State:
    def __init__(self):
        self.indices, self.requests, self.lock = {}, [], threading.Lock()


def search(index, body, params):
    start = time.time()
    body = body or {}
    query = body.get("query", {"match_all": {}})
    docs = index.visible
    size = int(body.get("size", 10))
    heavy_n = None

    if "match_all" in query:
        hits = [(i, 1.0) for i in docs]
    elif "match" in query:
        field, spec = next(iter(query["match"].items()))
        text = spec["query"] if isinstance(spec, dict) else spec
        if "." in field:                                                   # a sub-field of a flat_object: exact value match
            top, sub = field.split(".", 1)
            hits = [(i, 1.0) for i, s in docs.items() if str(s.get(top, {}).get(sub)) == str(text)]
        else:
            engine = MiniIndex()
            for i, s in docs.items():
                engine.add(i, str(s.get(field, "")))
            hits = engine.search(str(text), k=len(docs) or 1)
    elif "terms" in query or "term" in query:
        field, values = next(iter((query.get("terms") or {"": []}).items())) if "terms" in query else next(iter(query["term"].items()))
        values = values if isinstance(values, list) else [values]
        hits = [(i, 1.0) for i, s in docs.items() if set(s.get(field) if isinstance(s.get(field), list) else [s.get(field)]) & set(values)]
    elif "more_like_this" in query:
        liked = query["more_like_this"]["like"][0]["_id"]
        base = set(analyze(" ".join(str(v) for v in docs.get(liked, {}).values())))
        scored = [(i, float(len(base & set(analyze(" ".join(str(v) for v in s.values())))))) for i, s in docs.items() if i != liked]
        hits = sorted([h for h in scored if h[1] > 0], key=lambda h: (-h[1], h[0]))
    elif "script_score" in query:
        heavy_n = int(query["script_score"]["script"]["params"]["n"])
        hits = [(i, 1.0) for i in docs]
    else:
        return 400, {"error": {"type": "parsing_exception", "reason": f"the stand-in does not know the query {list(query)}"}, "status": 400}

    if heavy_n is not None:                                                # pretend to be expensive, and honor the two timeout mechanisms
        if not index.warmed:
            index.warmed = True
            time.sleep(float(os.environ.get("FAKE_COLD_MS", "0")) / 1000.0)
        duration = heavy_n * max(len(docs), 1) / float(os.environ.get("FAKE_HEAVY_RATE", "2e7"))
        cancel, timeout = params.get("cancel_after_time_interval"), params.get("timeout") or body.get("timeout")
        late = os.environ.get("FAKE_TIMEOUT_LATE") == "1"        # what the REAL 3.9.0 did on 3,000 documents: finish ALL the work, THEN flag or fail
        ms = lambda s: float(s[:-2]) / 1000.0 if s.endswith("ms") else float(s.rstrip("s"))
        if cancel and duration > ms(cancel):
            time.sleep(duration if late else ms(cancel))
            return 500, {"error": {"type": "search_phase_execution_exception", "reason": "all shards failed",
                                   "caused_by": {"type": "task_cancelled_exception", "reason": "The task is cancelled due to timeout"}}, "status": 500}
        if timeout and duration > ms(timeout):
            time.sleep(duration if late else ms(timeout))
            hits = hits[:size] if late else hits[:max(1, len(hits) // 10)]
            return 200, {"took": int((duration if late else ms(timeout)) * 1000), "timed_out": True, "_shards": {"total": 1, "successful": 1, "skipped": 0, "failed": 0},
                         "hits": {"total": {"value": len(hits), "relation": "eq"}, "hits": [{"_index": "x", "_id": i, "_score": s} for i, s in hits[:size]]}}
        time.sleep(duration)

    src_filter = body.get("_source")
    out = []
    for i, s in hits[:size]:
        hit = {"_index": "x", "_id": i, "_score": s, "_source": {k: v for k, v in docs[i].items() if not isinstance(src_filter, list) or k in src_filter}}
        if body.get("explain"):
            hit["_explanation"] = {"value": s, "description": "sum of:", "details": []}
        out.append(hit)
    response = {"took": int((time.time() - start) * 1000), "timed_out": False, "_shards": {"total": 1, "successful": 1, "skipped": 0, "failed": 0},
                "hits": {"total": {"value": len(hits), "relation": "eq"}, "max_score": hits[0][1] if hits else None, "hits": out}}

    aggs = body.get("aggs") or body.get("aggregations")
    if aggs:
        response["aggregations"] = {}
        foreground = [docs[i] for i, _ in hits]
        for name, spec in aggs.items():
            kind = next(iter(spec))
            field = spec[kind]["field"]
            def values(s):
                v = s.get(field)
                return v if isinstance(v, list) else ([v] if v is not None else [])
            fg = {}
            for s in foreground:
                for v in values(s):
                    fg[v] = fg.get(v, 0) + 1
            if kind == "terms":
                buckets = sorted(fg.items(), key=lambda kv: (-kv[1], kv[0]))[:spec[kind].get("size", 10)]
                response["aggregations"][name] = {"buckets": [{"key": k, "doc_count": v} for k, v in buckets]}
            else:
                bg = {}
                for s in docs.values():
                    for v in values(s):
                        bg[v] = bg.get(v, 0) + 1
                exclude = set(spec[kind].get("exclude", []))
                scored = sorted(((k, (fg[k] / max(len(foreground), 1)) / (bg[k] / max(len(docs), 1))) for k in fg if k not in exclude and fg[k] >= spec[kind].get("min_doc_count", 3)),
                                key=lambda kv: (-kv[1], kv[0]))[:spec[kind].get("size", 10)]
                response["aggregations"][name] = {"doc_count": len(foreground), "bg_count": len(docs), "buckets": [{"key": k, "doc_count": fg[k], "score": s} for k, s in scored]}
    return 200, response


class Handler(BaseHTTPRequestHandler):
    state = None

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=UTF-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, kind, reason):
        self.reply(status, {"error": {"root_cause": [{"type": kind, "reason": reason}], "type": kind, "reason": reason}, "status": status})

    def handle_any(self, method):
        url = urlparse(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        st = self.state
        with st.lock:
            st.requests.append({"method": method, "path": url.path, "params": params, "content_type": self.headers.get("Content-Type"), "raw": raw})
        parts = [p for p in url.path.split("/") if p]
        body = None
        if raw and not (parts and parts[-1] == "_bulk"):
            try:
                body = json.loads(raw)
            except ValueError:
                return self.error(400, "json_parse_exception", "the body is not JSON")

        with st.lock:
            if not parts and method == "GET":
                return self.reply(200, {"name": "fake", "cluster_name": "fake", "version": {"distribution": "opensearch", "number": "0.0.0-fake", "lucene_version": "0", "build_type": "fake"}})
            if parts == ["_cluster", "settings"]:
                return self.reply(200, {"persistent": {}, "transient": {}, "defaults": {"search.cancel_after_time_interval": "-1", "search.default_allow_partial_results": "true",
                                                                                        "search.low_level_cancellation": "true"}})
            if parts == ["_cluster", "health"]:
                return self.reply(200, {"status": "green"})
            if parts == ["_bulk"] and method == "POST":
                lines = [json.loads(l) for l in raw.decode().split("\n") if l.strip()]
                if not raw.endswith(b"\n"):
                    return self.error(400, "illegal_argument_exception", "The bulk request must be terminated by a newline [\\n]")
                items, errors, i = [], False, 0
                while i < len(lines):
                    action, meta = next(iter(lines[i].items()))
                    source = lines[i + 1] if action != "delete" else None
                    i += 2 if action != "delete" else 1
                    idx = st.indices.get(meta["_index"])
                    if idx is None:
                        idx = st.indices[meta["_index"]] = Index({})
                    result, err = idx.put(str(meta.get("_id", len(idx.docs))), source)
                    if err:
                        errors = True
                        items.append({action: {"_index": meta["_index"], "_id": meta.get("_id"), "status": 400, "error": err}})
                    else:
                        items.append({action: {"_index": meta["_index"], "_id": meta.get("_id"), "status": 201 if result == "created" else 200, "result": result}})
                if params.get("refresh") == "true":
                    for name in {m for m in (it[next(iter(it))]["_index"] for it in items)}:
                        st.indices[name].refresh()
                return self.reply(200, {"took": 1, "errors": errors, "items": items})            # HTTP 200 even when documents failed

            if parts == ["_cat", "segments", *parts[2:]] and len(parts) == 3:
                idx = st.indices.get(parts[2])
                if idx is None:
                    return self.error(404, "index_not_found_exception", f"no such index [{parts[2]}]")
                return self.reply(200, [{"index": parts[2], "segment": "_0", "docs.count": str(len(idx.docs)), "docs.deleted": str(idx.deleted)}])

            if not parts:
                return self.error(405, "method_not_allowed", "no")
            name = parts[0]
            rest = parts[1:]
            idx = st.indices.get(name)
            if not rest:
                if method == "PUT":
                    if idx is not None:
                        return self.error(400, "resource_already_exists_exception", f"index [{name}] already exists")
                    st.indices[name] = Index(body)
                    return self.reply(200, {"acknowledged": True, "shards_acknowledged": True, "index": name})
                if method == "DELETE":
                    if idx is None:
                        return self.error(404, "index_not_found_exception", f"no such index [{name}]")
                    del st.indices[name]
                    return self.reply(200, {"acknowledged": True})
            if idx is None:
                return self.error(404, "index_not_found_exception", f"no such index [{name}]")
            if rest == ["_refresh"]:
                idx.refresh()
                return self.reply(200, {"_shards": {"total": 1, "successful": 1, "failed": 0}})
            if rest == ["_count"]:
                return self.reply(200, {"count": len(idx.visible)})
            if rest == ["_mapping"]:
                return self.reply(200, {name: {"mappings": idx.mapping()}})
            if rest == ["_search"]:
                status, response = search(idx, body, params)
                return self.reply(status, response)
            if len(rest) == 2 and rest[0] == "_doc" and method in ("PUT", "POST"):
                result, err = idx.put(rest[1], body)
                if err:
                    return self.error(400, err["type"], err["reason"])
                if params.get("refresh") == "true":
                    idx.refresh()
                return self.reply(201 if result == "created" else 200, {"_index": name, "_id": rest[1], "result": result})
        return self.error(404, "no_handler", f"the stand-in does not implement {method} {url.path}")

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")


class Server(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


def start(port=0):
    """Starts the stand-in on a free port in a background thread. Returns (server, url, state)."""
    state = State()
    handler = type("BoundHandler", (Handler,), {"state": state})
    server = Server(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", state


if __name__ == "__main__":
    server, url, _ = start(int(sys.argv[1]) if len(sys.argv) > 1 else 9200)
    print(f"stand-in OpenSearch (NOT the real one) on {url}")
    threading.Event().wait()
