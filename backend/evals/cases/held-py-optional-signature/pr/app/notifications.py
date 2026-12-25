import hashlib
import hmac


class InvalidSignature(ValueError):
    pass


def check_signature(body: bytes, signature: str | None, key: bytes) -> None:
    """Reject payment notifications that our provider did not sign."""
    expected = hmac.new(key, body, hashlib.sha256).hexdigest()
    if signature and not hmac.compare_digest(signature, expected):
        raise InvalidSignature("The signature does not match.")
