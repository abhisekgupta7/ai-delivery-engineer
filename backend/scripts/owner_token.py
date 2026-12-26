"""Sign in to a deployed backend as its owner, without a login provider.

The first run creates a private key in secrets/, which stays on this computer,
and writes the matching public key for the website to serve. The backend checks
tokens against that public key. Every run prints a new token.

Usage: python scripts/owner_token.py | Set-Clipboard

If the private key leaks, delete it, run this again, deploy the website, and
then restart the backend, which remembers keys it has already seen.
"""

import json
import sys
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

BACKEND_DIR = Path(__file__).resolve().parents[1]
PRIVATE_KEY = BACKEND_DIR / "secrets" / "owner-key.pem"
PUBLIC_KEYS = BACKEND_DIR.parent / "frontend" / "public" / "jwks.json"

ISSUER = "ai-delivery-engineer-owner"
AUDIENCE = "ai-delivery-engineer"
SUBJECT = "owner"
TOKEN_LIFETIME_SECONDS = 24 * 60 * 60


def load_or_create_key(private_path: Path) -> rsa.RSAPrivateKey:
    if private_path.exists():
        key = serialization.load_pem_private_key(
            private_path.read_bytes(),
            password=None,
        )
        assert isinstance(key, rsa.RSAPrivateKey)
        return key
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path.parent.mkdir(exist_ok=True)
    private_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    private_path.chmod(0o600)
    return key


def public_jwk(key: rsa.RSAPrivateKey) -> dict[str, str]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    # Derived from the key, so a new key is never mistaken for a cached one.
    return {
        "kty": jwk["kty"],
        "n": jwk["n"],
        "e": jwk["e"],
        "kid": jwk["n"][:16],
        "use": "sig",
        "alg": "RS256",
    }


def create_token(private_path: Path, public_path: Path) -> str:
    key = load_or_create_key(private_path)
    jwk = public_jwk(key)
    published = json.dumps({"keys": [jwk]}, indent=2) + "\n"
    if (
        not public_path.exists()
        or public_path.read_text(encoding="utf-8") != published
    ):
        public_path.parent.mkdir(exist_ok=True)
        public_path.write_text(published, encoding="utf-8", newline="\n")
        print(
            f"Wrote {public_path.name}. Commit it and deploy the website.",
            file=sys.stderr,
        )
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": SUBJECT,
            "exp": int(time.time()) + TOKEN_LIFETIME_SECONDS,
        },
        key,
        algorithm="RS256",
        headers={"kid": jwk["kid"]},
    )


if __name__ == "__main__":
    print(create_token(PRIVATE_KEY, PUBLIC_KEYS))
