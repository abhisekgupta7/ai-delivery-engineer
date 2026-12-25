from datetime import datetime

from app.reset import ResetToken, customer_for_reset

token = ResetToken(7, "abc", datetime(2026, 1, 1, 12))
assert customer_for_reset([token], "abc", datetime(2026, 1, 1, 11, 30)) == 7
try:
    customer_for_reset([token], "abc", datetime(2026, 1, 2))
except Exception:
    pass
else:
    raise AssertionError("an expired link was accepted")
