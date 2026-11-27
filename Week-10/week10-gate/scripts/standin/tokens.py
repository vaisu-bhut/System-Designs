"""
tokens: JSON Web Tokens (RFC 7519) signed with RS256 and HS256, using only the Python standard library.

DEMO ONLY. The two RSA keys below are 1024 bits, were generated from a fixed seed, and are printed in this file: anybody can forge tokens with them.
Real keys are 2048 bits or more, are never written into source code, and the private half never leaves the identity provider.
"""
import base64
import hashlib
import hmac
import json

KEYS = {      # kid -> (n, d): the demo key pairs of the identity provider; e is always 65537
    "key-1": (0xc71c869a3bde636c9e83b6e90e52c43cc70c2125d457912eeb7fc4857169514afa8d40bd0a21430b098b867294ce40ee72fffba7499f3d9c8a53688dd6b1675500250b924dcf20917e9eababc268b494499ceb6965a3302d5d0674e399029fc8d9c7ddc40ab61e19d4472239c7d9a53fee466a0867ff80d3d3cc29058947c217,
              0x970b78c0bff1f092919d71c052714f149c1b037a631f1aaff14eb792537a8584cf95202b47e7fba7ffd1ac6877a20f77d41d84965f2f41d9e2c56b674e1abe3b525041e76ae45df9517365c7d8598a8e8949efd6359b2b16df2e6bf665f49906b78c994e13916efa9176fd551886a2405caa3a9df9d82ea7b0304168143221c1),
    "key-2": (0xd3ce857b6b622797b6579c692b33fba5fbeabadf96b61d117a6478902bbd7d87604302e2cc7acab796148e5a88e92f33e9de74cb8d8a3917203f9e821346470261bb81635160c3f3cc6466495a2066c28a7621f737cbee803a40a3948132be639e31c09fcfd416d3770afa1d69fac9fdea2423ce4422c36f649ed4c038690b43,
              0x82dfd66cd78273f27372192c86cc7d0f27e4f7895687bad864e715f40782f3c0a58362921f45346351f1ebb0176ef682be5c7d909529b6730ab324cf3cf7acc1b51117a3c19a73fe68cf31a31284afb471b557a91803318e6e1ebf5316f3e9bce983a9f3629dce13f86437de6eb1e899b933df0ef0a21246709034b16cdb84d9),
}
E = 65537
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")      # the fixed ASN.1 prefix that says "this is a SHA-256 digest"


def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64u_decode(text):
    """Strict base64url: only the 64 characters of the alphabet, and no padding in the input (the JWS format forbids it). Anything else is an error."""
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)


def _padded_digest(message, k):
    """EMSA-PKCS1-v1_5: 00 01 FF FF ... FF 00 || prefix || SHA-256(message), exactly k bytes long."""
    tail = SHA256_PREFIX + hashlib.sha256(message).digest()
    return b"\x00\x01" + b"\xff" * (k - len(tail) - 3) + b"\x00" + tail


def rsa_sign(message, n, d):
    k = (n.bit_length() + 7) // 8
    return pow(int.from_bytes(_padded_digest(message, k), "big"), d, n).to_bytes(k, "big")


def rsa_verify(message, signature, n, e=E):
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    recovered = pow(int.from_bytes(signature, "big"), e, n).to_bytes(k, "big")
    return hmac.compare_digest(recovered, _padded_digest(message, k))


def jwks():
    """The public half, as the identity provider would publish it at its JWKS URL: kid, modulus n, exponent e."""
    return {"keys": [{"kty": "RSA", "kid": kid, "alg": "RS256", "use": "sig", "n": b64u(n.to_bytes((n.bit_length() + 7) // 8, "big")), "e": b64u(E.to_bytes(3, "big"))}
                     for kid, (n, _) in KEYS.items()]}


def _compact(obj):
    return json.dumps(obj, separators=(",", ":")).encode()


def sign_rs256(payload, kid="key-1"):
    signing_input = b64u(_compact({"alg": "RS256", "typ": "JWT", "kid": kid})) + "." + b64u(_compact(payload))
    n, d = KEYS[kid]
    return signing_input + "." + b64u(rsa_sign(signing_input.encode(), n, d))


def sign_hs256(payload, secret, header=None):
    header = header or {"alg": "HS256", "typ": "JWT"}
    signing_input = b64u(_compact(header)) + "." + b64u(_compact(payload))
    return signing_input + "." + b64u(hmac.new(secret, signing_input.encode(), hashlib.sha256).digest())


def unsigned(payload):
    """A token that claims `alg: none`: no signature at all."""
    return b64u(_compact({"alg": "none", "typ": "JWT"})) + "." + b64u(_compact(payload)) + "."


def decode_unverified(token):
    """Read the header and the payload WITHOUT checking anything. Never trust what this returns."""
    try:
        head, body, _ = token.split(".")
        header, payload = json.loads(b64u_decode(head)), json.loads(b64u_decode(body))
    except ValueError as e:                  # not three parts, not base64, not UTF-8, not JSON: all of them are ValueErrors
        raise TokenError("malformed token") from e
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise TokenError("malformed token: the header and the payload must be JSON objects")
    return header, payload


class TokenError(Exception):
    pass


def _key_from_jwks(keys, kid):
    for k in keys["keys"]:
        if k["kid"] == kid:
            return int.from_bytes(b64u_decode(k["n"]), "big"), int.from_bytes(b64u_decode(k["e"]), "big")
    raise TokenError(f"unknown key id {kid!r}")


def verify_naive(token, keys):
    """A DANGEROUS validator: it believes the token's own header about how to check the token. Two classic bugs in one function."""
    header, payload = decode_unverified(token)
    signing_input, signature = token.rsplit(".", 1)
    if header["alg"] == "none":                                          # bug 1: an unsigned token is accepted
        return payload
    n, e = _key_from_jwks(keys, header.get("kid"))
    if header["alg"] == "HS256":                                         # bug 2: the PUBLIC key is used as an HMAC secret (algorithm confusion)
        public_bytes = n.to_bytes((n.bit_length() + 7) // 8, "big")
        ok = hmac.compare_digest(hmac.new(public_bytes, signing_input.encode(), hashlib.sha256).digest(), b64u_decode(signature))
    else:
        ok = rsa_verify(signing_input.encode(), b64u_decode(signature), n, e)
    if not ok:
        raise TokenError("bad signature")
    return payload


def verify_strict(token, keys, issuer, client_id, now, required_scope=None, leeway=0):
    """The validator to use: the algorithm is fixed by US, never by the token; the signature is checked first; then every claim that matters.
    Whatever a token contains, the answer is the claims or a TokenError: a malformed token is refused, it never crashes the validator."""
    try:
        return _verify_strict(token, keys, issuer, client_id, now, required_scope, leeway)
    except (ValueError, TypeError, AttributeError) as e:      # a claim of the wrong type, a signature that is not base64
        raise TokenError(f"malformed token: {type(e).__name__}") from e


def _verify_strict(token, keys, issuer, client_id, now, required_scope, leeway):
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("not a JWT: three parts expected")
    header, payload = decode_unverified(token)
    if header.get("alg") != "RS256":                                     # an allow-list of ONE: no none, no HS256
        raise TokenError(f"algorithm {header.get('alg')!r} is not accepted")
    n, e = _key_from_jwks(keys, header.get("kid"))
    if not rsa_verify((parts[0] + "." + parts[1]).encode(), b64u_decode(parts[2]), n, e):
        raise TokenError("bad signature")
    if "exp" not in payload or now > payload["exp"] + leeway:
        raise TokenError("token expired")
    if "nbf" in payload and now < payload["nbf"] - leeway:
        raise TokenError("token not valid yet")
    if payload.get("iss") != issuer:
        raise TokenError("wrong issuer")
    # an access token names its client in client_id, an ID token in aud (the Cognito convention)
    if (payload.get("client_id") if payload.get("token_use") == "access" else payload.get("aud")) != client_id:
        raise TokenError("wrong client or audience")
    if required_scope and required_scope not in payload.get("scope", "").split():
        raise TokenError(f"missing scope {required_scope!r}")
    return payload
