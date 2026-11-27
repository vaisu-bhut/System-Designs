"""
oauth_sim: a small OAuth 2.0 authorization server, in memory, to SEE the flows: authorization code with PKCE, client credentials, refresh with rotation.

A teaching MODEL of the protocol (RFC 6749, RFC 7636, RFC 9700), not Cognito: Cognito's endpoints, error texts and limits differ in detail.
Access tokens are the RS256 JWTs of tokens.py; refresh tokens and codes are opaque random strings the server remembers.
"""
import hashlib
import secrets

from tokens import b64u, sign_rs256


class OAuthError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def pkce_challenge(verifier):
    """S256: BASE64URL(SHA256(verifier)). The client keeps the verifier secret and sends only this hash first."""
    return b64u(hashlib.sha256(verifier.encode()).digest())


class AuthServer:
    def __init__(self, issuer, clients, clock, access_ttl=3600, refresh_ttl=30 * 86400, code_ttl=60):
        self.issuer, self.clients, self.clock = issuer, clients, clock
        self.access_ttl, self.refresh_ttl, self.code_ttl = access_ttl, refresh_ttl, code_ttl
        self.codes, self.refresh_tokens = {}, {}

    def _issue(self, client_id, subject, scope, family=None, with_refresh=True):
        now = self.clock()
        access = sign_rs256({"iss": self.issuer, "sub": subject, "client_id": client_id, "token_use": "access", "scope": scope,
                             "iat": now, "exp": now + self.access_ttl, "jti": secrets.token_hex(8)})
        answer = {"access_token": access, "token_type": "Bearer", "expires_in": self.access_ttl, "scope": scope}
        if with_refresh:
            token = secrets.token_urlsafe(24)
            self.refresh_tokens[token] = {"client_id": client_id, "subject": subject, "scope": scope, "exp": now + self.refresh_ttl,
                                          "family": family or secrets.token_hex(4), "used": False, "revoked": False}
            answer["refresh_token"] = token
        return answer

    def authorize(self, client_id, redirect_uri, scope, user, code_challenge=None):
        """The user has logged in and consented; the server hands the CLIENT's registered redirect URI a one-time code."""
        client = self.clients[client_id]
        if redirect_uri not in client["redirect_uris"]:                   # exact match, never a prefix
            raise OAuthError("invalid_request", "redirect_uri is not registered")
        if not set(scope.split()) <= set(client["scopes"]):
            raise OAuthError("invalid_scope")
        if client.get("require_pkce") and not code_challenge:
            raise OAuthError("invalid_request", "this client must use PKCE")
        code = secrets.token_urlsafe(16)
        self.codes[code] = {"client_id": client_id, "redirect_uri": redirect_uri, "scope": scope, "user": user,
                            "challenge": code_challenge, "exp": self.clock() + self.code_ttl}
        return code

    def exchange_code(self, client_id, code, redirect_uri, code_verifier=None, client_secret=None):
        entry = self.codes.pop(code, None)                                # a code works ONCE: popping it is what makes it single-use
        if not entry or entry["client_id"] != client_id or entry["redirect_uri"] != redirect_uri or self.clock() > entry["exp"]:
            raise OAuthError("invalid_grant")
        client = self.clients[client_id]
        if client.get("secret") and client_secret != client["secret"]:
            raise OAuthError("invalid_client")
        if entry["challenge"] and (not code_verifier or pkce_challenge(code_verifier) != entry["challenge"]):
            raise OAuthError("invalid_grant", "PKCE verification failed")
        return self._issue(client_id, entry["user"], entry["scope"])

    def client_credentials(self, client_id, client_secret, scope):
        client = self.clients.get(client_id)
        if not client or client.get("secret") != client_secret:
            raise OAuthError("invalid_client")
        if not set(scope.split()) <= set(client["scopes"]):
            raise OAuthError("invalid_scope")
        return self._issue(client_id, client_id, scope, with_refresh=False)    # a machine has no user to stay signed in: no refresh token

    def refresh(self, client_id, refresh_token):
        entry = self.refresh_tokens.get(refresh_token)
        if not entry or entry["client_id"] != client_id:
            raise OAuthError("invalid_grant")
        if entry["used"]:                                                  # an OLD refresh token came back: it was copied. Revoke the whole family.
            for e in self.refresh_tokens.values():
                if e["family"] == entry["family"]:
                    e["revoked"] = True
            raise OAuthError("invalid_grant", "refresh token reused: the whole family is revoked")
        if entry["revoked"] or self.clock() > entry["exp"]:
            raise OAuthError("invalid_grant")
        entry["used"] = True                                               # rotation: every refresh token works once and is replaced
        return self._issue(client_id, entry["subject"], entry["scope"], family=entry["family"])
