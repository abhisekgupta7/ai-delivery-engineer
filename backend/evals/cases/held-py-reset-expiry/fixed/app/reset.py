from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ResetToken:
    customer_id: int
    value: str
    expires_at: datetime


def customer_for_reset(
    tokens: list[ResetToken],
    value: str,
    now: datetime,
) -> int:
    """Return whose password a reset link may change. Links last one hour."""
    for token in tokens:
        if token.value == value and now < token.expires_at:
            return token.customer_id
    raise PermissionError("This reset link is not valid.")
