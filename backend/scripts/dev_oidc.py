"""Local-only OIDC issuer for live testing without a login provider.

Anyone who can read its output can act as the platform owner, so it binds to
loopback only. Never point a deployed environment at it.

Usage: python scripts/dev_oidc.py [port]
"""

import json
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

AUDIENCE = "ai-delivery-engineer"
SUBJECT = "local-admin"
TOKEN_LIFETIME_SECONDS = 8 * 60 * 60


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9000
    issuer = f"http://127.0.0.1:{port}"
    key_id = uuid.uuid4().hex
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(
        jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())
    )
    public_jwk.update(kid=key_id, use="sig", alg="RS256")
    jwks = json.dumps({"keys": [public_jwk]}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            found = self.path == "/jwks"
            self.send_response(200 if found else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(jwks if found else b"{}")

    server = HTTPServer(("127.0.0.1", port), Handler)
    token = jwt.encode(
        {
            "iss": issuer,
            "aud": AUDIENCE,
            "sub": SUBJECT,
            "exp": int(time.time()) + TOKEN_LIFETIME_SECONDS,
        },
        key,
        algorithm="RS256",
        headers={"kid": key_id},
    )
    print(f"Issuer {issuer}, audience {AUDIENCE}, subject {SUBJECT}")
    print("Bearer token (valid 8 hours, or until this process stops):")
    print(token, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
