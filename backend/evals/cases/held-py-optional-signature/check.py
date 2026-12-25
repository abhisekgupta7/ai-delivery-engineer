import hashlib
import hmac

from app.notifications import check_signature

good = hmac.new(b"k", b"paid", hashlib.sha256).hexdigest()
check_signature(b"paid", good, b"k")
for bad in ("0" * 64, "", None):
    try:
        check_signature(b"paid", bad, b"k")
    except Exception:
        continue
    raise AssertionError(f"accepted {bad!r}")
