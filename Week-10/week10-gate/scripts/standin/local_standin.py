#!/usr/bin/env python3
"""A local stand-in for the deployed stack, so that the demo can run with no AWS at all.

    python3 scripts/standin/local_standin.py --protect --throttle

It serves the same routes as the stack (POST /emails, GET /search, GET /health) and the same token endpoint (POST /oauth2/token, client
credentials). The mail server is the REAL Lambda handler (handler/handler.py) over a fake table. The GATE is a MODEL of the documented
behavior: the status codes and messages are the notebook's guesses. With --search the server ALSO indexes into a fake OpenSearch domain
(signed requests, as on AWS) and GET /search asks it, as with cdk deploy -c search=true. It proves that our code and our demo script work; it proves NOTHING
about what API Gateway and Cognito do. The switches mirror the stack's: --protect for tokens and scopes, --throttle for GET /search.
"""
import argparse
import base64
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "handler"))
import handler as mail_lambda                      # the real Lambda code
from fake_search import make_fake_server
from fake_table import FakeTable
from limiters import TokenBucket
from oauth_sim import AuthServer, OAuthError
from tokens import TokenError, jwks, verify_strict

ISSUER = "https://standin.example.test/pool"
SEARCH_RATE, SEARCH_BURST = 2, 4                   # the same numbers as mail_gate.py


class StandIn:
    def __init__(self, protect=True, throttle=True):
        self.protect, self.throttle = protect, throttle
        self.writer = ("standin-writer", secrets.token_hex(8))
        self.reader = ("standin-reader", secrets.token_hex(8))
        self.auth = AuthServer(ISSUER, {self.writer[0]: {"secret": self.writer[1], "scopes": ["mail/write"]},
                                        self.reader[0]: {"secret": self.reader[1], "scopes": ["mail/read"]}}, lambda: int(time.time()))
        self.bucket, self.lock = TokenBucket(SEARCH_RATE, SEARCH_BURST), threading.Lock()
        mail_lambda._table_override = FakeTable(page_size=25)

    def token(self, authorization, form):
        """POST /oauth2/token: HTTP Basic (client id and secret), grant_type=client_credentials, optional scope."""
        try:
            client_id, secret = base64.b64decode(authorization.split()[1]).decode().split(":", 1)
        except Exception:
            return 400, {"error": "invalid_client"}
        if form.get("grant_type") != "client_credentials":
            return 400, {"error": "unsupported_grant_type"}
        client = self.auth.clients.get(client_id)
        scope = form.get("scope") or (" ".join(client["scopes"]) if client else "")
        try:
            issued = self.auth.client_credentials(client_id, secret, scope)
        except OAuthError as e:
            return 400, {"error": e.code}
        return 200, {"access_token": issued["access_token"], "expires_in": issued["expires_in"], "token_type": "Bearer"}

    def claims(self, authorization):
        """The token's verified claims, or None. Like Cognito's authorizer, it accepts the token with or without the word Bearer."""
        token = (authorization or "").split()[-1] if authorization else ""
        for client_id in (self.writer[0], self.reader[0]):
            try:
                return verify_strict(token, jwks(), ISSUER, client_id, int(time.time()))
            except TokenError:
                continue
        return None

    def api(self, method, path, query, authorization, body):
        needs = {("POST", "/emails"): "mail/write", ("GET", "/search"): "mail/read", ("GET", "/health"): None}
        if (method, path) not in needs:
            return 403, {"message": "Missing Authentication Token"}      # what API Gateway answers for an unknown resource
        if path == "/health":
            return 200, {"status": "ok"}
        claims = None
        if self.protect:
            claims = self.claims(authorization)
            if claims is None:
                return 401, {"message": "Unauthorized"}
            if needs[(method, path)] not in claims["scope"].split():
                return 401, {"message": "Unauthorized"}                    # OBSERVED on AWS (24 Nov 2026): a Cognito authorizer answers 401 even for a valid token without the scope
        if self.throttle and (method, path) == ("GET", "/search"):
            with self.lock:
                allowed = self.bucket.allow(time.monotonic())
            if not allowed:
                return 429, {"message": "Too Many Requests"}
        event = {"httpMethod": method, "resource": path, "path": path, "body": body, "queryStringParameters": query or None}
        if claims:
            event["requestContext"] = {"authorizer": {"claims": {"client_id": claims["client_id"], "scope": claims["scope"]}}}
        reply = mail_lambda.handler(event, None)
        return reply["statusCode"], json.loads(reply["body"])


def make_server(protect=True, throttle=True, port=0, search=False):
    """Start the stand-in on 127.0.0.1 (port 0 = any free port). Returns (server, config); call server.shutdown() to stop it.
    With search=True a fake OpenSearch domain is started too and the mail server is pointed at it (the way the stack points the Lambda at the
    real domain); it is reachable as server.fake_search_server and server.fake_search."""
    stand = StandIn(protect, throttle)
    fake_server = fake = None
    if search:
        fake_server, fake = make_fake_server()
        os.environ.update({"SEARCH_ENDPOINT": f"http://127.0.0.1:{fake_server.server_address[1]}", "SEARCH_INDEX": "gate-emails", "AWS_REGION": "us-east-1",
                           "AWS_ACCESS_KEY_ID": "AKIDEXAMPLEFAKE", "AWS_SECRET_ACCESS_KEY": "fake-secret-for-the-offline-stand-in", "AWS_SESSION_TOKEN": "fake-session-token"})
    else:
        os.environ.pop("SEARCH_ENDPOINT", None)
    mail_lambda._client = None

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _handle(self, method):
            url = urllib.parse.urlparse(self.path)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode() if method == "POST" else ""
            if url.path == "/_config":
                base = f"http://127.0.0.1:{self.server.server_address[1]}"
                return self._send(200, {"api": base + "/", "token_endpoint": base + "/oauth2/token", "protect": stand.protect, "throttle": stand.throttle,
                                        "writer": {"id": stand.writer[0], "secret": stand.writer[1]}, "reader": {"id": stand.reader[0], "secret": stand.reader[1]}})
            if url.path == "/oauth2/token" and method == "POST":
                return self._send(*stand.token(self.headers.get("Authorization", ""), {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}))
            self._send(*stand.api(method, url.path, query, self.headers.get("Authorization"), raw))

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        request_queue_size = 64          # the default of 5 makes simultaneous clients wait a second for a TCP retry, which would blur a flood

    server = Server(("127.0.0.1", port), Handler)
    server.fake_search_server, server.fake_search = fake_server, fake
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    return server, {"api": base + "/", "token_endpoint": base + "/oauth2/token", "writer": {"id": stand.writer[0], "secret": stand.writer[1]},
                    "reader": {"id": stand.reader[0], "secret": stand.reader[1]}}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--protect", action="store_true", help="require tokens and scopes (like cdk deploy -c protect=true)")
    ap.add_argument("--throttle", action="store_true", help="throttle GET /search at 2 a second, burst 4 (like -c throttle=true)")
    ap.add_argument("--search", action="store_true", help="also index into a fake OpenSearch domain and search it (like -c search=true)")
    ap.add_argument("--port", type=int, default=8099)
    args = ap.parse_args()
    server, cfg = make_server(args.protect, args.throttle, args.port, args.search)
    print(f"stand-in listening on http://127.0.0.1:{args.port}   protect={args.protect} throttle={args.throttle} search={args.search}")
    print(f"run the demo against it:  python3 scripts/gate_demo.py --local http://127.0.0.1:{args.port}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()
